import os


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


class Settings:
    # LLM (vLLM OpenAI-compatible endpoint serving Qwen3.5-9B)
    LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://vllm-qwen35-9b.llm.svc.cluster.local:8000/v1")
    LLM_API_KEY = os.getenv("LLM_API_KEY", "")
    LLM_MODEL = os.getenv("LLM_MODEL", "qwen3.5-9b")
    LLM_TIMEOUT = _int("LLM_TIMEOUT", 300)
    ANSWER_MAX_TOKENS = _int("ANSWER_MAX_TOKENS", 1024)

    # Vector store
    QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant.docai.svc.cluster.local:6333")
    QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "docai_chunks")

    # Embeddings (baked into the image)
    EMBED_MODEL = os.getenv("EMBED_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")

    # Ingestion
    DATA_DIR = os.getenv("DATA_DIR", "/data")
    OCR_LANGS = os.getenv("OCR_LANGS", "eng+ara")
    OCR_DPI = _int("OCR_DPI", 200)
    MIN_TEXT_CHARS = _int("MIN_TEXT_CHARS", 40)   # below this a PDF page is treated as scanned
    CHUNK_SIZE = _int("CHUNK_SIZE", 1000)
    CHUNK_OVERLAP = _int("CHUNK_OVERLAP", 150)
    TOP_K = _int("TOP_K", 6)
    MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 50)
    INGEST_WORKERS = _int("INGEST_WORKERS", 2)


settings = Settings()
