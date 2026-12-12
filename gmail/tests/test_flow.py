"""End-to-end tests of the Gmail plugin against mock Google + mock Open WebUI (no network).
Run: docker run --rm -v "$PWD/gmail/tests:/srv/tests:ro" gmail-api:0.1.0 sh -c "pip install -q --user pytest && python -m pytest -q tests"
"""
import base64
import email
import json
import os
import re
import tempfile
from urllib.parse import parse_qs, urlparse

os.environ.update(GOOGLE_CLIENT_ID="cid", GOOGLE_CLIENT_SECRET="csecret", PUBLIC_URL="http://localhost:3003",
                  GMAIL_SECRET_KEY="ZmFrZWtleWZha2VrZXlmYWtla2V5ZmFrZWtleTEyMzQ=",
                  DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402

SCOPE = ("openid email https://www.googleapis.com/auth/gmail.readonly "
         "https://www.googleapis.com/auth/gmail.compose")
USERS = {"tokA": {"id": "uA", "email": "a@corp", "name": "A"}, "tokB": {"id": "uB", "email": "b@corp", "name": "B"}}


def b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


MSGS = {
    "m1": {"id": "m1", "threadId": "t1", "labelIds": ["INBOX", "UNREAD"], "snippet": "Quarterly report &amp; numbers",
           "payload": {"mimeType": "multipart/alternative", "headers": [
               {"name": "From", "value": "Alice <alice@example.com>"}, {"name": "To", "value": "me@gmail.com"},
               {"name": "Subject", "value": "Q3 report"}, {"name": "Date", "value": "Mon, 7 Dec 2026 09:00:00 +0400"},
               {"name": "Message-ID", "value": "<abc@mail.example.com>"}],
               "parts": [{"mimeType": "text/plain", "body": {"data": b64("Hi, the Q3 total is 42.")}},
                         {"mimeType": "text/html", "body": {"data": b64("<p>Hi</p>")}},
                         {"mimeType": "application/pdf", "filename": "q3.pdf", "body": {"size": 1234}}]}},
    "m2": {"id": "m2", "threadId": "t2", "labelIds": ["INBOX"], "snippet": "html only",
           "payload": {"mimeType": "text/html", "headers": [{"name": "Subject", "value": "News"}],
                       "body": {"data": b64("<html><style>x{}</style><p>Hello&nbsp;<b>world</b></p></html>")}}},
}


class Google:
    def __init__(self):
        self.sent, self.drafts, self.revoked = [], [], []
        self.refresh_ok = True

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            form = parse_qs(req.content.decode())
            assert form["client_secret"] == ["csecret"]
            if form["grant_type"] == ["authorization_code"]:
                assert form["code"] == ["good-code"] and form["code_verifier"][0]
                return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "scope": SCOPE,
                                                 "expires_in": 3600})
            if not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token revoked"})
            return httpx.Response(200, json={"access_token": "at2", "expires_in": 3600})
        if url.startswith("https://oauth2.googleapis.com/revoke"):
            self.revoked.append(req.content)
            return httpx.Response(200)
        assert req.headers["authorization"].startswith("Bearer at")
        path = req.url.path.removeprefix("/gmail/v1/users/me")
        if path == "/profile":
            return httpx.Response(200, json={"emailAddress": "me@gmail.com", "messagesTotal": 2})
        if path == "/messages" and req.method == "GET":
            return httpx.Response(200, json={"messages": [{"id": "m1"}, {"id": "m2"}]})
        if path.startswith("/messages/") and req.method == "GET":
            m = MSGS.get(path.split("/")[2])
            return httpx.Response(200, json=m) if m else httpx.Response(404, json={})
        if path == "/threads/t1":
            return httpx.Response(200, json={"id": "t1", "messages": [MSGS["m1"]]})
        if path == "/drafts":
            self.drafts.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "d1"})
        if path == "/messages/send":
            self.sent.append(json.loads(req.content))
            return httpx.Response(200, json={"id": "s1"})
        return httpx.Response(404, json={})


def webui(req: httpx.Request) -> httpx.Response:
    u = USERS.get(req.headers.get("authorization", "").removeprefix("Bearer "))
    return httpx.Response(200, json=u) if u else httpx.Response(401, json={})


@pytest.fixture(scope="module")
def env():
    g = Google()
    with TestClient(main.app) as c:
        main.app.state.google.http = httpx.AsyncClient(transport=httpx.MockTransport(g))
        main.app.state.webui = httpx.AsyncClient(transport=httpx.MockTransport(webui))
        yield c, g


def H(tok="tokA"):
    return {"Authorization": f"Bearer {tok}"}


def raw_msg(raw: str) -> email.message.Message:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


def connect(c, tok="tokA"):
    link = c.post("/status", headers=H(tok)).json()["connect_url"]
    r = c.get(link.removeprefix("http://localhost:3003"), follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == ["http://localhost:3003/oauth/callback"] and q["code_challenge_method"] == ["S256"]
    assert "https://www.googleapis.com/auth/gmail.compose" in q["scope"][0] and q["access_type"] == ["offline"]
    r = c.get("/oauth/callback", params={"state": q["state"][0], "code": "good-code"})
    assert r.status_code == 200 and "me@gmail.com" in r.text
    return q["state"][0]


def test_requires_session(env):
    c, _ = env
    assert c.post("/status").status_code == 401
    assert c.post("/status", headers=H("forged")).status_code == 401


def test_openapi_exposes_only_tools(env):
    c, _ = env
    ops = {op["operationId"] for p in c.get("/openapi.json").json()["paths"].values() for op in p.values()}
    assert ops == {"gmail_status", "gmail_search", "gmail_read_message", "gmail_read_thread",
                   "gmail_create_draft", "gmail_send_email", "gmail_disconnect"}


def test_not_connected_returns_link(env):
    c, _ = env
    d = c.post("/search", json={"query": "x"}, headers=H("tokB")).json()
    assert d["connected"] is False and d["connect_url"].startswith("http://localhost:3003/connect?t=")


def test_tampered_or_replayed_links(env):
    c, _ = env
    assert c.get("/connect", params={"t": "garbage"}).status_code == 400
    state = connect(c)
    assert c.get("/oauth/callback", params={"state": state, "code": "good-code"}).status_code == 400   # one-time


def test_read_flow(env):
    c, _ = env
    assert c.post("/status", headers=H()).json() == {"connected": True, "gmail_address": "me@gmail.com",
                                                     "messages_total": 2}
    s = c.post("/search", json={"query": "is:unread"}, headers=H()).json()
    assert s["count"] == 2 and s["messages"][0]["subject"] == "Q3 report" and s["messages"][0]["unread"]
    assert s["messages"][0]["snippet"] == "Quarterly report & numbers" and "untrusted" in s["note"]
    m = c.post("/messages/read", json={"message_id": "m1"}, headers=H()).json()
    assert m["body"] == "Hi, the Q3 total is 42." and m["attachments"][0]["filename"] == "q3.pdf"
    assert c.post("/messages/read", json={"message_id": "m2"}, headers=H()).json()["body"] == "Hello world"
    assert c.post("/messages/read", json={"message_id": "nope"}, headers=H()).json() == {
        "error": "message or thread not found"}
    assert c.post("/threads/read", json={"thread_id": "t1"}, headers=H()).json()["messages"][0]["message_id"] == "m1"


def test_users_are_isolated(env):
    c, _ = env
    assert c.post("/status", headers=H("tokB")).json()["connected"] is False


def test_reply_draft_keeps_thread(env):
    c, g = env
    d = c.post("/drafts", headers=H(), json={"to": "alice@example.com", "body": "Thanks!",
                                            "reply_to_message_id": "m1"}).json()
    assert d["draft_id"] == "d1" and d["subject"] == "Re: Q3 report"
    msg = g.drafts[-1]["message"]
    assert msg["threadId"] == "t1"
    mime = raw_msg(msg["raw"])
    assert mime["In-Reply-To"] == "<abc@mail.example.com>" and mime["To"] == "alice@example.com"
    assert not g.sent


def test_invalid_recipient(env):
    c, g = env
    n = len(g.drafts)
    assert "invalid email" in c.post("/drafts", headers=H(), json={"to": "not-an-address", "body": "x"}).json()["error"]
    assert len(g.drafts) == n


def test_send_requires_human_confirmation(env):
    c, g = env
    d = c.post("/send", headers=H(), json={"to": "bob@example.com", "subject": "Hi", "body": "Hello Bob"}).json()
    assert "not sent" in d["status"] and not g.sent
    path = d["confirm_url"].removeprefix("http://localhost:3003")
    page = c.get(path)
    assert page.status_code == 200 and "bob@example.com" in page.text and "Hello Bob" in page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    assert c.post(path, data={"csrf": "wrong", "action": "send"}).status_code == 404 and not g.sent
    r = c.post(path, data={"csrf": csrf, "action": "send"})
    assert r.status_code == 200 and "Sent" in r.text and len(g.sent) == 1
    assert raw_msg(g.sent[0]["raw"])["To"] == "bob@example.com"
    assert c.post(path, data={"csrf": csrf, "action": "send"}).status_code == 409 and len(g.sent) == 1
    assert "already sent" in c.get(path).text


def test_cancel(env):
    c, g = env
    n = len(g.sent)
    path = c.post("/send", headers=H(), json={"to": "x@example.com", "body": "no"}).json()["confirm_url"]
    path = path.removeprefix("http://localhost:3003")
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)
    assert "Not sent" in c.post(path, data={"csrf": csrf, "action": "cancel"}).text
    assert c.post(path, data={"csrf": csrf, "action": "send"}).status_code == 409 and len(g.sent) == n


def test_html_is_escaped_on_confirm_page(env):
    c, _ = env
    path = c.post("/send", headers=H(), json={"to": "x@example.com", "subject": "<script>alert(1)</script>",
                                              "body": "<img src=x onerror=alert(1)>"}).json()["confirm_url"]
    text = c.get(path.removeprefix("http://localhost:3003")).text
    assert "<script>alert" not in text and "<img src=x" not in text


def test_revoked_token_disconnects(env):
    c, g = env
    main.app.state.google._tokens.clear()
    g.refresh_ok = False
    d = c.post("/status", headers=H()).json()
    assert d["connected"] is False and "revoked" in d["message"]
    g.refresh_ok = True
    connect(c)
    assert c.post("/status", headers=H()).json()["connected"] is True


def test_disconnect(env):
    c, g = env
    assert "Disconnected me@gmail.com" in c.post("/disconnect", headers=H()).json()["message"]
    assert g.revoked and c.post("/status", headers=H()).json()["connected"] is False
