"""RAG service for the chatbot: documents -> chunks -> Qwen3-Embedding vectors in Qdrant -> search.

  POST   /documents          upload files (pdf, docx, txt, md, csv, html); embedded and indexed
  POST   /documents/text     index raw text (title + text)
  GET    /documents          list indexed documents
  DELETE /documents/{id}     remove a document and its chunks
  POST   /search             top-k chunks for a question  (Open WebUI tool "search_documents")
  POST   /answer             retrieve + answer with Qwen3.5-9B, with numbered citations
  GET    /                   small upload / search page

Embeddings and chat go through LiteLLM with this service's own virtual key (traced in Langfuse,
tag app:rag-service). Every endpoint except /healthz and / needs "Authorization: Bearer <RAG_API_KEY>".
"""
import hashlib
import logging
import os
import re
import secrets
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from openai import OpenAI
from pydantic import BaseModel, Field
from qdrant_client import QdrantClient, models

from .extract import SUPPORTED, extract

log = logging.getLogger("rag")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

LITELLM_BASE_URL = os.environ.get("LITELLM_BASE_URL", "http://litellm.llm.svc.cluster.local:4000/v1")
LITELLM_API_KEY = os.environ["LITELLM_API_KEY"]
RAG_API_KEY = os.environ["RAG_API_KEY"]
EMBED_MODEL = os.environ.get("EMBED_MODEL", "qwen3-embedding-0.6b")
EMBED_DIM = int(os.environ.get("EMBED_DIM", "1024"))
CHAT_MODEL = os.environ.get("CHAT_MODEL", "qwen3.5-9b")
QDRANT_URL = os.environ.get("QDRANT_URL", "http://rag-qdrant.llm.svc.cluster.local:6333")
COLLECTION = os.environ.get("QDRANT_COLLECTION", "rag_chunks")
CHUNK_SIZE = int(os.environ.get("CHUNK_SIZE", "1000"))        # characters
CHUNK_OVERLAP = int(os.environ.get("CHUNK_OVERLAP", "150"))
TOP_K = int(os.environ.get("TOP_K", "5"))
MIN_SCORE = float(os.environ.get("MIN_SCORE", "0.30"))        # cosine; below this a chunk is noise
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
# Qwen3-Embedding is instruction-aware: queries get a task instruction, documents don't.
QUERY_INSTRUCT = os.environ.get(
    "QUERY_INSTRUCT",
    "Given a user question, retrieve passages from internal documents that answer it")

llm = OpenAI(base_url=LITELLM_BASE_URL, api_key=LITELLM_API_KEY, timeout=600, max_retries=2)
qdrant = QdrantClient(url=QDRANT_URL, timeout=30)

app = FastAPI(
    title="Document search",
    version="1.0.0",
    description="Search the organisation's uploaded internal documents (policies, guides, manuals, "
                "reports). Returns the most relevant passages with their file name and page.",
)


def require_key(request: Request) -> None:
    auth = request.headers.get("authorization", "")
    if not secrets.compare_digest(auth.removeprefix("Bearer ").strip(), RAG_API_KEY):
        raise HTTPException(401, "invalid or missing bearer token")


# ---------- Qdrant ----------
def ensure_collection() -> None:
    if not qdrant.collection_exists(COLLECTION):
        qdrant.create_collection(COLLECTION, vectors_config=models.VectorParams(
            size=EMBED_DIM, distance=models.Distance.COSINE))
        for field in ("document_id", "sha256"):
            qdrant.create_payload_index(COLLECTION, field, models.PayloadSchemaType.KEYWORD)
        qdrant.create_payload_index(COLLECTION, "chunk_index", models.PayloadSchemaType.INTEGER)
        log.info("created collection %s (%d-dim, cosine)", COLLECTION, EMBED_DIM)


@app.on_event("startup")
def startup() -> None:
    for attempt in range(30):                         # Qdrant may still be starting
        try:
            ensure_collection()
            return
        except Exception as e:                        # noqa: BLE001
            log.warning("Qdrant not ready (%s), retry %d", e, attempt + 1)
            time.sleep(2)
    raise RuntimeError("Qdrant unreachable")


def doc_filter(document_ids: list[str] | None = None, **eq) -> models.Filter | None:
    must = [models.FieldCondition(key=k, match=models.MatchValue(value=v)) for k, v in eq.items()]
    if document_ids:
        must.append(models.FieldCondition(key="document_id", match=models.MatchAny(any=document_ids)))
    return models.Filter(must=must) if must else None


# ---------- chunking and embedding ----------
def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Pack paragraphs (then sentences, then hard cuts) into ~size-char chunks with overlap."""
    text = re.sub(r"[ \t]+", " ", text).strip()
    if not text:
        return []
    pieces: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if len(para) <= size:
            pieces.append(para)
            continue
        for sent in re.split(r"(?<=[.!?؟。])\s+", para):
            while len(sent) > size:
                pieces.append(sent[:size])
                sent = sent[size - overlap:]
            pieces.append(sent)
    chunks, cur = [], ""
    for p in filter(None, pieces):
        if cur and len(cur) + len(p) + 2 > size:
            chunks.append(cur)
            cur = cur[-overlap:].split(" ", 1)[-1] if overlap else ""   # overlap on a word boundary
            cur = f"{cur}\n\n{p}" if cur else p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def embed(texts: list[str], *, query: bool = False) -> list[list[float]]:
    if query:
        texts = [f"Instruct: {QUERY_INSTRUCT}\nQuery: {t}" for t in texts]
    out: list[list[float]] = []
    for i in range(0, len(texts), 32):
        resp = llm.embeddings.create(model=EMBED_MODEL, input=texts[i:i + 32])
        out += [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
    return out


def index_document(filename: str, pages: list[tuple[int, str]], sha: str, source_type: str) -> dict:
    existing = qdrant.scroll(COLLECTION, scroll_filter=doc_filter(sha256=sha, chunk_index=0), limit=1)[0]
    if existing:
        p = existing[0].payload
        return {**_doc_info(p), "status": "already indexed"}

    document_id = uuid.uuid4().hex
    chunks: list[tuple[int, str]] = [(page, c) for page, text in pages for c in chunk_text(text)]
    if not chunks:
        raise HTTPException(422, f"no text could be extracted from {filename}")
    t0 = time.perf_counter()
    vectors = embed([f"{filename}\n{c}" for _, c in chunks])   # file name gives the chunk context
    now = int(time.time())
    points = [models.PointStruct(
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{document_id}:{i}")),
        vector=v,
        payload={"document_id": document_id, "filename": filename, "page": page, "chunk_index": i,
                 "text": c, "sha256": sha, "source_type": source_type, "chunks": len(chunks),
                 "pages": len(pages), "uploaded_at": now})
        for i, ((page, c), v) in enumerate(zip(chunks, vectors))]
    qdrant.upsert(COLLECTION, points=points, wait=True)
    secs = time.perf_counter() - t0
    log.info("indexed %s: %d pages, %d chunks in %.1fs", filename, len(pages), len(chunks), secs)
    return {**_doc_info(points[0].payload), "status": "indexed", "embed_seconds": round(secs, 2)}


def _doc_info(p: dict) -> dict:
    return {k: p[k] for k in ("document_id", "filename", "pages", "chunks", "source_type", "uploaded_at")}


# ---------- API ----------
class TextDoc(BaseModel):
    title: str = Field(..., description="Document name, e.g. 'leave-policy.md'")
    text: str


class SearchRequest(BaseModel):
    query: str = Field(..., description="The user's question or search terms, in any language")
    top_k: int = Field(TOP_K, ge=1, le=20, description="Number of passages to return")
    document_ids: list[str] | None = Field(None, description="Restrict to these documents (optional)")


class Passage(BaseModel):
    source: str
    page: int
    score: float
    text: str
    document_id: str
    chunk_index: int


class SearchResponse(BaseModel):
    query: str
    results: list[Passage]
    note: str


class AnswerRequest(BaseModel):
    question: str
    top_k: int = Field(TOP_K, ge=1, le=20)
    document_ids: list[str] | None = None


@app.get("/healthz", include_in_schema=False)
def healthz():
    qdrant.get_collection(COLLECTION)
    return {"ok": True}


@app.get("/", include_in_schema=False)
def ui():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.post("/documents", dependencies=[Depends(require_key)], operation_id="upload_documents")
async def upload(files: list[UploadFile] = File(...)):
    out = []
    for f in files:
        data = await f.read()
        if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
            raise HTTPException(413, f"{f.filename}: larger than {MAX_UPLOAD_MB} MB")
        ext = Path(f.filename or "").suffix.lower()
        if ext not in SUPPORTED:
            raise HTTPException(415, f"{f.filename}: unsupported type (use {', '.join(sorted(SUPPORTED))})")
        pages = extract(data, ext)
        out.append(index_document(f.filename, pages, hashlib.sha256(data).hexdigest(), ext.lstrip(".")))
    return {"documents": out}


@app.post("/documents/text", dependencies=[Depends(require_key)], operation_id="add_text_document")
def add_text(doc: TextDoc):
    sha = hashlib.sha256(f"{doc.title}\n{doc.text}".encode()).hexdigest()
    return index_document(doc.title, [(1, doc.text)], sha, "text")


@app.get("/documents", dependencies=[Depends(require_key)], operation_id="list_documents",
         summary="List the documents in the knowledge base")
def list_documents():
    docs, offset = [], None
    while True:
        pts, offset = qdrant.scroll(COLLECTION, scroll_filter=doc_filter(chunk_index=0), limit=256,
                                    offset=offset, with_vectors=False)
        docs += [_doc_info(p.payload) for p in pts]
        if offset is None:
            break
    return {"documents": sorted(docs, key=lambda d: d["uploaded_at"], reverse=True)}


@app.delete("/documents/{document_id}", dependencies=[Depends(require_key)], operation_id="delete_document")
def delete_document(document_id: str):
    flt = doc_filter(document_id=document_id)
    n = qdrant.count(COLLECTION, count_filter=flt, exact=True).count
    if not n:
        raise HTTPException(404, "document not found")
    qdrant.delete(COLLECTION, points_selector=models.FilterSelector(filter=flt), wait=True)
    return {"deleted": document_id, "chunks": n}


def retrieve(query: str, top_k: int, document_ids: list[str] | None) -> list[Passage]:
    vec = embed([query], query=True)[0]
    hits = qdrant.query_points(COLLECTION, query=vec, limit=top_k, with_payload=True,
                               query_filter=doc_filter(document_ids), score_threshold=MIN_SCORE).points
    return [Passage(source=h.payload["filename"], page=h.payload["page"], score=round(h.score, 4),
                    text=h.payload["text"], document_id=h.payload["document_id"],
                    chunk_index=h.payload["chunk_index"]) for h in hits]


@app.post("/search", response_model=SearchResponse, dependencies=[Depends(require_key)],
          operation_id="search_documents",
          summary="Search the internal document knowledge base",
          description="Semantic search over the organisation's uploaded internal documents (policies, "
                      "procedures, guides, manuals, reports). Use it whenever the user asks about "
                      "internal rules, processes, products or anything that may be written in those "
                      "documents, before answering from general knowledge. Works across English and "
                      "Arabic. Answer only from the returned passages and cite them as "
                      "[source, page]. If nothing relevant is returned, say the documents don't cover it.")
def search(req: SearchRequest):
    results = retrieve(req.query, req.top_k, req.document_ids)
    note = ("Cite passages as [source, page]. Use only these passages for document facts."
            if results else "No relevant passages found in the knowledge base.")
    return SearchResponse(query=req.query, results=results, note=note)


ANSWER_SYSTEM = (
    "You answer questions using only the numbered context passages from internal documents. "
    "Cite every fact with its passage number like [1] or [2][3]. If the passages do not contain the "
    "answer, say that the documents do not cover it; do not guess. Answer in the language of the question.")


@app.post("/answer", dependencies=[Depends(require_key)], operation_id="answer_question")
def answer(req: AnswerRequest):
    t0 = time.perf_counter()
    passages = retrieve(req.question, req.top_k, req.document_ids)
    t_ret = time.perf_counter() - t0
    context = "\n\n".join(f"[{i}] ({p.source}, page {p.page})\n{p.text}" for i, p in enumerate(passages, 1))
    resp = llm.chat.completions.create(
        model=CHAT_MODEL, temperature=0.2, max_tokens=800,
        messages=[{"role": "system", "content": ANSWER_SYSTEM},
                  {"role": "user", "content": f"Context:\n{context or '(no passages found)'}\n\nQuestion: {req.question}"}],
        extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    text = re.sub(r"<think>.*?</think>", "", resp.choices[0].message.content or "", flags=re.S).strip()
    return {"answer": text, "sources": [p.model_dump() for p in passages],
            "timing": {"retrieve_s": round(t_ret, 3), "total_s": round(time.perf_counter() - t0, 3)}}
