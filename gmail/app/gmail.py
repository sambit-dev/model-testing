"""Google OAuth 2.0 (authorization code + PKCE) and a small Gmail REST client on httpx."""
import asyncio
import base64
import hashlib
import html
import re
import secrets
import time
from email.message import EmailMessage
from email.utils import getaddresses
from urllib.parse import urlencode

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPES = ["openid", "email",
          "https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/gmail.compose"]   # compose = create drafts + send


class NotConnected(Exception):
    """No Gmail connection for this user, or Google revoked it."""


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def auth_url(client_id: str, redirect_uri: str, state: str, challenge: str, login_hint: str = "") -> str:
    q = {"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
         "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
         "include_granted_scopes": "true", "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    if login_hint:
        q["login_hint"] = login_hint
    return f"{AUTH_URL}?{urlencode(q)}"


def b64url_decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h[1-6])>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"[ \t\xa0]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def headers_of(payload: dict) -> dict:
    return {h["name"].lower(): h["value"] for h in payload.get("headers", [])}


def body_of(payload: dict) -> tuple[str, list[dict]]:
    """Plain-text body (text/plain preferred, else text/html converted) and attachment list."""
    plain, htm, attachments = [], [], []

    def walk(part):
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        if part.get("filename"):
            attachments.append({"filename": part["filename"], "mime_type": mime, "size": body.get("size", 0)})
        elif mime == "text/plain" and body.get("data"):
            plain.append(b64url_decode(body["data"]).decode("utf-8", "replace"))
        elif mime == "text/html" and body.get("data"):
            htm.append(b64url_decode(body["data"]).decode("utf-8", "replace"))
        for p in part.get("parts", []) or []:
            walk(p)
    walk(payload)
    text = "\n".join(plain).strip() or html_to_text("\n".join(htm))
    return text, attachments


def valid_addresses(value: str) -> list[str]:
    addrs = [a for _, a in getaddresses([value or ""]) if a]
    bad = [a for a in addrs if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", a)]
    if bad:
        raise ValueError(f"invalid email address: {', '.join(bad)}")
    return addrs


class Google:
    def __init__(self, client_id: str, client_secret: str, http: httpx.AsyncClient,
                 api_base: str = "https://gmail.googleapis.com/gmail/v1/users/me"):
        self.client_id, self.client_secret, self.http, self.api = client_id, client_secret, http, api_base
        self._tokens: dict[str, tuple[str, float]] = {}   # user_id -> (access_token, expires_at)

    # ---- OAuth ----
    async def exchange_code(self, code: str, verifier: str, redirect_uri: str) -> dict:
        r = await self.http.post(TOKEN_URL, data={
            "code": code, "client_id": self.client_id, "client_secret": self.client_secret,
            "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier})
        r.raise_for_status()
        return r.json()

    async def access_token(self, user_id: str, refresh_token: str) -> str:
        tok = self._tokens.get(user_id)
        if tok and tok[1] > time.time() + 60:
            return tok[0]
        r = await self.http.post(TOKEN_URL, data={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": refresh_token, "grant_type": "refresh_token"})
        if r.status_code in (400, 401):            # invalid_grant: revoked, expired or password changed
            self._tokens.pop(user_id, None)
            raise NotConnected(r.json().get("error_description") or r.json().get("error", "token refresh failed"))
        r.raise_for_status()
        d = r.json()
        self._tokens[user_id] = (d["access_token"], time.time() + int(d.get("expires_in", 3600)))
        return d["access_token"]

    async def revoke(self, user_id: str, refresh_token: str) -> None:
        self._tokens.pop(user_id, None)
        try:
            await self.http.post(REVOKE_URL, data={"token": refresh_token})
        except httpx.HTTPError:
            pass

    # ---- Gmail API ----
    async def _call(self, method: str, path: str, token: str, **kw) -> dict:
        r = await self.http.request(method, f"{self.api}{path}", headers={"Authorization": f"Bearer {token}"}, **kw)
        if r.status_code == 401:
            raise NotConnected("Google rejected the access token")
        r.raise_for_status()
        return r.json() if r.content else {}

    async def profile(self, token: str) -> dict:
        return await self._call("GET", "/profile", token)

    async def search(self, token: str, query: str, max_results: int) -> list[dict]:
        ids = (await self._call("GET", "/messages", token,
                                params={"q": query, "maxResults": max_results})).get("messages", [])
        sem = asyncio.Semaphore(8)

        async def meta(mid):
            async with sem:
                m = await self._call("GET", f"/messages/{mid}", token, params=[
                    ("format", "metadata"), *[("metadataHeaders", h) for h in ("From", "To", "Subject", "Date")]])
            h = headers_of(m.get("payload", {}))
            labels = m.get("labelIds", [])
            return {"message_id": m["id"], "thread_id": m["threadId"], "from": h.get("from", ""),
                    "to": h.get("to", ""), "subject": h.get("subject", ""), "date": h.get("date", ""),
                    "snippet": html.unescape(m.get("snippet", "")), "unread": "UNREAD" in labels,
                    "labels": [lb for lb in labels if not lb.startswith("CATEGORY_")]}
        return await asyncio.gather(*(meta(i["id"]) for i in ids))

    def _message(self, m: dict, max_chars: int) -> dict:
        h = headers_of(m.get("payload", {}))
        text, attachments = body_of(m.get("payload", {}))
        return {"message_id": m["id"], "thread_id": m["threadId"], "from": h.get("from", ""),
                "to": h.get("to", ""), "cc": h.get("cc", ""), "subject": h.get("subject", ""),
                "date": h.get("date", ""), "body": text[:max_chars], "truncated": len(text) > max_chars,
                "attachments": attachments, "labels": m.get("labelIds", [])}

    async def read_message(self, token: str, message_id: str, max_chars: int) -> dict:
        return self._message(await self._call("GET", f"/messages/{message_id}", token,
                                              params={"format": "full"}), max_chars)

    async def read_thread(self, token: str, thread_id: str, max_chars: int) -> dict:
        t = await self._call("GET", f"/threads/{thread_id}", token, params={"format": "full"})
        msgs = t.get("messages", [])
        per = max(1500, max_chars // max(1, len(msgs)))
        return {"thread_id": thread_id, "messages": [self._message(m, per) for m in msgs]}

    async def build_mime(self, token: str, to: str, subject: str, body: str, cc: str = "",
                         reply_to_message_id: str = "") -> tuple[str, str | None, dict]:
        """Returns (raw base64url MIME, threadId, summary). Replies keep the thread and headers."""
        msg = EmailMessage()
        to_addrs, cc_addrs = valid_addresses(to), valid_addresses(cc)
        if not to_addrs:
            raise ValueError("at least one recipient is required")
        if len(to_addrs) + len(cc_addrs) > 20:
            raise ValueError("at most 20 recipients")
        thread_id = None
        if reply_to_message_id:
            orig = await self._call("GET", f"/messages/{reply_to_message_id}", token, params=[
                ("format", "metadata"), ("metadataHeaders", "Message-ID"), ("metadataHeaders", "References"),
                ("metadataHeaders", "Subject")])
            oh = headers_of(orig.get("payload", {}))
            thread_id = orig["threadId"]
            if oh.get("message-id"):
                msg["In-Reply-To"] = oh["message-id"]
                msg["References"] = f"{oh.get('references', '')} {oh['message-id']}".strip()
            if not subject:
                subject = oh.get("subject", "")
            if subject and not subject.lower().startswith("re:"):
                subject = f"Re: {subject}"
        msg["To"] = ", ".join(to_addrs)
        if cc_addrs:
            msg["Cc"] = ", ".join(cc_addrs)
        msg["Subject"] = subject
        msg.set_content(body)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        return raw, thread_id, {"to": msg["To"], "cc": msg.get("Cc", ""), "subject": subject, "body": body,
                                "in_reply_to": reply_to_message_id or None}

    async def create_draft(self, token: str, raw: str, thread_id: str | None) -> dict:
        message = {"raw": raw, **({"threadId": thread_id} if thread_id else {})}
        return await self._call("POST", "/drafts", token, json={"message": message})

    async def send(self, token: str, raw: str, thread_id: str | None) -> dict:
        return await self._call("POST", "/messages/send", token,
                                json={"raw": raw, **({"threadId": thread_id} if thread_id else {})})
