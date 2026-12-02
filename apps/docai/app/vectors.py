"""Chunk embeddings (fastembed, CPU) and vector search (Qdrant)."""
import threading
import uuid

from fastembed import TextEmbedding
from qdrant_client import QdrantClient, models


class Embedder:
    def __init__(self, model_name: str):
        self._name = model_name
        self._model = None
        self._lock = threading.Lock()

    def _get(self) -> TextEmbedding:
        with self._lock:
            if self._model is None:
                self._model = TextEmbedding(self._name)
            return self._model

    @property
    def dim(self) -> int:
        return len(self.embed(["dimension probe"])[0])

    def embed(self, texts: list[str]) -> list[list[float]]:
        model = self._get()
        return [v.tolist() for v in model.embed(texts, batch_size=32)]


class VectorStore:
    def __init__(self, url: str, collection: str):
        self.client = QdrantClient(url=url, timeout=30)
        self.collection = collection

    def ensure(self, dim: int) -> None:
        if self.client.collection_exists(self.collection):
            return
        self.client.create_collection(
            self.collection,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE))
        self.client.create_payload_index(
            self.collection, "doc_id", field_schema=models.PayloadSchemaType.KEYWORD)

    def upsert(self, doc_id: str, chunks: list[dict], vectors: list[list[float]]) -> None:
        points = [
            models.PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:{c['chunk']}")),
                vector=v, payload={**c, "doc_id": doc_id})
            for c, v in zip(chunks, vectors)
        ]
        for i in range(0, len(points), 128):
            self.client.upsert(self.collection, points=points[i:i + 128], wait=True)

    def delete_doc(self, doc_id: str) -> None:
        self.client.delete(self.collection, points_selector=models.FilterSelector(
            filter=_doc_filter([doc_id])), wait=True)

    def search(self, vector: list[float], k: int, doc_ids: list[str] | None = None) -> list[dict]:
        res = self.client.query_points(
            self.collection, query=vector, limit=k,
            query_filter=_doc_filter(doc_ids) if doc_ids else None, with_payload=True)
        return [{**p.payload, "score": p.score} for p in res.points]

    def ping(self) -> None:
        self.client.get_collections()


def _doc_filter(doc_ids: list[str]) -> models.Filter:
    return models.Filter(must=[models.FieldCondition(
        key="doc_id", match=models.MatchAny(any=doc_ids))])
