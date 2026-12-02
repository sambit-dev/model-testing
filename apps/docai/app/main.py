"""DocAI: upload documents, OCR them, and ask questions answered by Qwen3.5-9B."""
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import settings
from .extract import OCR_MODES, SUPPORTED, chunk_text, extract
from .llm import LLM
from .store import DocStore
from .vectors import Embedder, VectorStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("docai")

DATA = Path(settings.DATA_DIR)
UPLOADS = DATA / "uploads"

SYSTEM_PROMPT = (
    "You are a document assistant. Answer the user's question using ONLY the numbered "
    "document excerpts provided. Cite the excerpts you used inline like [1] or [2][3]. "
    "If the excerpts do not contain the answer, say that the documents don't contain it. "
    "Answer in the same language as the question. Be concise and precise.")

store: DocStore
vectors: VectorStore
embedder = Embedder(settings.EMBED_MODEL)
llm = LLM(settings.LLM_BASE_URL, settings.LLM_API_KEY, settings.LLM_MODEL, settings.LLM_TIMEOUT)
executor = ThreadPoolExecutor(max_workers=settings.INGEST_WORKERS, thread_name_prefix="ingest")


@asynccontextmanager
async def lifespan(_: FastAPI):
    global store, vectors
    UPLOADS.mkdir(parents=True, exist_ok=True)
    store = DocStore(str(DATA / "docai.db"))
    vectors = VectorStore(settings.QDRANT_URL, settings.QDRANT_COLLECTION)
    dim = embedder.dim
    for attempt in range(1, 31):         # Qdrant may still be starting
        try:
            vectors.ensure(dim)
            break
        except Exception as e:  # noqa: BLE001
            if attempt == 30:
                raise
            log.warning("waiting for Qdrant (%s), attempt %d/30", e, attempt)
            time.sleep(4)
    for doc in store.pending():          # resume work interrupted by a restart
        log.info("re-queueing %s (%s)", doc["id"], doc["filename"])
        executor.submit(ingest, doc["id"])
    yield
    executor.shutdown(wait=False, cancel_futures=True)


app = FastAPI(title="DocAI", lifespan=lifespan)


def _file_path(doc: dict) -> Path:
    return UPLOADS / f"{doc['id']}{Path(doc['filename']).suffix.lower()}"


def ingest(doc_id: str) -> None:
    doc = store.get(doc_id)
    if not doc:
        return
    try:
        store.update(doc_id, status="extracting", progress="starting", error=None)
        pages = extract(_file_path(doc), doc["filename"], doc["ocr_mode"], llm,
                        lambda p: store.update(doc_id, progress=p))
        store.save_pages(doc_id, pages)

        store.update(doc_id, status="indexing", progress="embedding", pages=len(pages))
        chunks = []
        for p in pages:
            for text in chunk_text(p.text, settings.CHUNK_SIZE, settings.CHUNK_OVERLAP):
                chunks.append({"chunk": len(chunks), "page": p.page, "method": p.method,
                               "filename": doc["filename"], "text": text})
        vectors.delete_doc(doc_id)
        if chunks:
            vectors.upsert(doc_id, chunks, embedder.embed([c["text"] for c in chunks]))
        store.update(doc_id, status="ready" if chunks else "empty", progress="",
                     chunks=len(chunks),
                     error=None if chunks else "No text found. Try OCR mode 'Qwen vision'.")
        log.info("indexed %s: %d pages, %d chunks", doc["filename"], len(pages), len(chunks))
    except Exception as e:  # noqa: BLE001 - surface any failure to the UI
        log.exception("ingest failed for %s", doc_id)
        store.update(doc_id, status="failed", progress="", error=str(e)[:500])


# ---------- API ----------

@app.post("/api/documents", status_code=201)
async def upload(files: list[UploadFile] = File(...), ocr_mode: str = Form("auto")):
    if ocr_mode not in OCR_MODES:
        raise HTTPException(400, f"ocr_mode must be one of {sorted(OCR_MODES)}")
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    created = []
    for f in files:
        name = Path(f.filename or "upload").name
        ext = Path(name).suffix.lower()
        if ext not in SUPPORTED:
            raise HTTPException(415, f"{name}: unsupported type. Allowed: {', '.join(sorted(SUPPORTED))}")
        doc_id = uuid.uuid4().hex
        dest = UPLOADS / f"{doc_id}{ext}"
        size = 0
        with dest.open("wb") as out:
            while chunk := await f.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, f"{name}: larger than {settings.MAX_UPLOAD_MB} MB")
                out.write(chunk)
        store.create(doc_id, filename=name, content_type=f.content_type, size=size, ocr_mode=ocr_mode)
        executor.submit(ingest, doc_id)
        created.append(store.get(doc_id))
    return created


@app.get("/api/documents")
def list_documents():
    return store.all()


def _get_or_404(doc_id: str) -> dict:
    doc = store.get(doc_id)
    if not doc:
        raise HTTPException(404, "document not found")
    return doc


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: str):
    return _get_or_404(doc_id)


@app.get("/api/documents/{doc_id}/text")
def get_text(doc_id: str):
    _get_or_404(doc_id)
    return store.get_pages(doc_id)


@app.get("/api/documents/{doc_id}/file")
def get_file(doc_id: str):
    doc = _get_or_404(doc_id)
    return FileResponse(_file_path(doc), filename=doc["filename"],
                        content_disposition_type="inline")


@app.post("/api/documents/{doc_id}/reprocess")
def reprocess(doc_id: str, ocr_mode: str = Form("auto")):
    _get_or_404(doc_id)
    if ocr_mode not in OCR_MODES:
        raise HTTPException(400, "invalid ocr_mode")
    store.update(doc_id, ocr_mode=ocr_mode, status="queued", progress="", error=None)
    executor.submit(ingest, doc_id)
    return store.get(doc_id)


@app.delete("/api/documents/{doc_id}", status_code=204)
def delete_document(doc_id: str):
    doc = _get_or_404(doc_id)
    vectors.delete_doc(doc_id)
    _file_path(doc).unlink(missing_ok=True)
    store.delete(doc_id)


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=8000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    doc_ids: list[str] | None = None
    history: list[Turn] = Field(default_factory=list, max_length=8)


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/ask")
def ask(req: AskRequest):
    def gen():
        try:
            hits = vectors.search(embedder.embed([req.question])[0], settings.TOP_K,
                                  req.doc_ids or None)
            sources = [{"n": i, "doc_id": h["doc_id"], "filename": h["filename"],
                        "page": h["page"], "score": round(h["score"], 3), "text": h["text"]}
                       for i, h in enumerate(hits, start=1)]
            yield _sse("sources", sources)
            if not hits:
                yield _sse("token", {"t": "No indexed documents to search yet. Upload a document first."})
                yield _sse("done", {})
                return
            context = "\n\n".join(
                f"[{s['n']}] ({s['filename']}, page {s['page']})\n{s['text']}" for s in sources)
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            messages += [t.model_dump() for t in req.history[-6:]]
            messages.append({"role": "user", "content":
                             f"Document excerpts:\n\n{context}\n\nQuestion: {req.question}"})
            for token in llm.stream(messages, settings.ANSWER_MAX_TOKENS):
                yield _sse("token", {"t": token})
            yield _sse("done", {})
        except Exception as e:  # noqa: BLE001
            log.exception("ask failed")
            yield _sse("error", {"message": str(e)[:500]})

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/readyz")
def readyz():
    try:
        vectors.ping()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"qdrant unavailable: {e}") from e
    return {"ok": True}


@app.get("/api/status")
def status():
    out = {"qdrant": "ok", "llm": "ok", "model": settings.LLM_MODEL}
    try:
        vectors.ping()
    except Exception as e:  # noqa: BLE001
        out["qdrant"] = f"error: {e}"
    try:
        llm.ping()
    except Exception as e:  # noqa: BLE001
        out["llm"] = f"error: {e}"
    return out


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="ui")
