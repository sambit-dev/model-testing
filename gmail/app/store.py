"""SQLite store (on the pod's PVC): Gmail connections per Open WebUI user, pending OAuth logins and
pending sends. Refresh tokens are encrypted with Fernet (GMAIL_SECRET_KEY)."""
import json
import sqlite3
import threading
import time

from cryptography.fernet import Fernet, InvalidToken

SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
  user_id TEXT PRIMARY KEY, webui_email TEXT, google_email TEXT NOT NULL,
  refresh_token TEXT NOT NULL, scopes TEXT, connected_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pending_auth (
  nonce TEXT PRIMARY KEY, user_id TEXT NOT NULL, webui_email TEXT, verifier TEXT NOT NULL,
  created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pending_sends (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, csrf TEXT NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL, created_at INTEGER NOT NULL, result TEXT);
"""


class Store:
    def __init__(self, path: str, key: str):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.fernet = Fernet(key)
        with self.lock, self.db:
            self.db.executescript(SCHEMA)

    # ---- signed short-lived tokens (connect links) ----
    def sign(self, data: dict) -> str:
        return self.fernet.encrypt(json.dumps(data).encode()).decode()

    def unsign(self, token: str, ttl: int) -> dict | None:
        try:
            return json.loads(self.fernet.decrypt(token.encode(), ttl=ttl))
        except (InvalidToken, ValueError):
            return None

    # ---- connections ----
    def save_connection(self, user_id, webui_email, google_email, refresh_token, scopes):
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO connections VALUES (?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                "webui_email=excluded.webui_email, google_email=excluded.google_email, "
                "refresh_token=excluded.refresh_token, scopes=excluded.scopes, connected_at=excluded.connected_at",
                (user_id, webui_email, google_email, self.fernet.encrypt(refresh_token.encode()).decode(),
                 scopes, int(time.time())))

    def connection(self, user_id) -> dict | None:
        row = self.db.execute("SELECT * FROM connections WHERE user_id=?", (user_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["refresh_token"] = self.fernet.decrypt(d["refresh_token"].encode()).decode()
        return d

    def delete_connection(self, user_id):
        with self.lock, self.db:
            self.db.execute("DELETE FROM connections WHERE user_id=?", (user_id,))

    # ---- OAuth logins in progress ----
    def put_auth(self, nonce, user_id, webui_email, verifier):
        with self.lock, self.db:
            self.db.execute("DELETE FROM pending_auth WHERE created_at < ?", (int(time.time()) - 900,))
            self.db.execute("INSERT INTO pending_auth VALUES (?,?,?,?,?)",
                            (nonce, user_id, webui_email, verifier, int(time.time())))

    def pop_auth(self, nonce) -> dict | None:
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM pending_auth WHERE nonce=? AND created_at >= ?",
                                  (nonce, int(time.time()) - 900)).fetchone()
            self.db.execute("DELETE FROM pending_auth WHERE nonce=?", (nonce,))
        return dict(row) if row else None

    # ---- sends awaiting the user's confirmation ----
    def put_send(self, send_id, user_id, csrf, payload: dict):
        with self.lock, self.db:
            self.db.execute("INSERT INTO pending_sends VALUES (?,?,?,?,?,?,NULL)",
                            (send_id, user_id, csrf, json.dumps(payload), "pending", int(time.time())))

    def get_send(self, send_id) -> dict | None:
        row = self.db.execute("SELECT * FROM pending_sends WHERE id=?", (send_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["payload"] = json.loads(d["payload"])
        return d

    def claim_send(self, send_id, max_age: int) -> bool:
        """Atomically move a pending, unexpired send to 'sending' (one click sends once)."""
        with self.lock, self.db:
            cur = self.db.execute("UPDATE pending_sends SET status='sending' WHERE id=? AND status='pending' "
                                  "AND created_at >= ?", (send_id, int(time.time()) - max_age))
        return cur.rowcount == 1

    def finish_send(self, send_id, status, result: str = ""):
        with self.lock, self.db:
            self.db.execute("UPDATE pending_sends SET status=?, result=? WHERE id=?", (status, result, send_id))
