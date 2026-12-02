"""Document metadata and extracted page text (SQLite on the data volume)."""
import sqlite3
import threading
import time

_FIELDS = ("filename", "content_type", "size", "ocr_mode", "status", "progress",
           "error", "pages", "chunks")


class DocStore:
    def __init__(self, path: str):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, filename TEXT, content_type TEXT, size INTEGER,
                    ocr_mode TEXT, status TEXT, progress TEXT, error TEXT,
                    pages INTEGER DEFAULT 0, chunks INTEGER DEFAULT 0,
                    created_at REAL, updated_at REAL);
                CREATE TABLE IF NOT EXISTS pages (
                    doc_id TEXT, page INTEGER, method TEXT, text TEXT,
                    PRIMARY KEY (doc_id, page));
            """)
            self._db.commit()

    def create(self, doc_id: str, **fields) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO documents (id, filename, content_type, size, ocr_mode, status,"
                " progress, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (doc_id, fields["filename"], fields.get("content_type"), fields["size"],
                 fields["ocr_mode"], "queued", "", now, now))
            self._db.commit()

    def update(self, doc_id: str, **fields) -> None:
        cols = [k for k in fields if k in _FIELDS]
        if not cols:
            return
        sets = ", ".join(f"{c}=?" for c in cols)
        with self._lock:
            self._db.execute(f"UPDATE documents SET {sets}, updated_at=? WHERE id=?",
                             [fields[c] for c in cols] + [time.time(), doc_id])
            self._db.commit()

    def get(self, doc_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        return dict(row) if row else None

    def all(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM documents ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def pending(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM documents WHERE status NOT IN ('ready','empty','failed')").fetchall()
        return [dict(r) for r in rows]

    def save_pages(self, doc_id: str, pages) -> None:
        with self._lock:
            self._db.execute("DELETE FROM pages WHERE doc_id=?", (doc_id,))
            self._db.executemany(
                "INSERT INTO pages (doc_id, page, method, text) VALUES (?,?,?,?)",
                [(doc_id, p.page, p.method, p.text) for p in pages])
            self._db.commit()

    def get_pages(self, doc_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT page, method, text FROM pages WHERE doc_id=? ORDER BY page",
                (doc_id,)).fetchall()
        return [dict(r) for r in rows]

    def delete(self, doc_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM pages WHERE doc_id=?", (doc_id,))
            self._db.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            self._db.commit()
