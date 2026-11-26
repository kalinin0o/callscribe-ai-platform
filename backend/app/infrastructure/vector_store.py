"""Scoped async Qdrant operations, no automatic retries or destructive recreation."""
from uuid import NAMESPACE_URL, uuid5
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse
from app.config import Settings
from app.infrastructure.embeddings import DIMENSIONS
from app.modules.knowledge.index_errors import IndexingError


class KnowledgeVectorStore:
    def __init__(self, settings: Settings, collection: str | None = None, client=None):
        self.collection = collection or settings.qdrant_collection
        try:
            self.client = client if client is not None else AsyncQdrantClient(url=settings.qdrant_url,
                timeout=settings.qdrant_timeout_seconds, check_compatibility=False, trust_env=False)
        except Exception:
            raise IndexingError("Некорректная конфигурация подключения Qdrant") from None
        self.owns_client = client is None

    async def close(self):
        if self.owns_client:
            await self.client.close()

    async def ensure_collection(self):
        try:
            if not await self.client.collection_exists(self.collection):
                try:
                    await self.client.create_collection(self.collection,
                        vectors_config=models.VectorParams(size=DIMENSIONS, distance=models.Distance.COSINE))
                except UnexpectedResponse as exc:
                    if exc.status_code != 409:
                        raise
            info = await self.client.get_collection(self.collection)
            vector = info.config.params.vectors
            if not isinstance(vector, models.VectorParams) or vector.size != DIMENSIONS or vector.distance != models.Distance.COSINE:
                raise IndexingError("Коллекция Qdrant имеет несовместимые параметры; нужны 1024 и cosine")
            for field in ("workspace_id", "knowledge_base_id", "document_id"):
                await self.client.create_payload_index(self.collection, field, models.PayloadSchemaType.KEYWORD, wait=True)
        except IndexingError:
            raise
        except Exception:
            raise IndexingError("Qdrant недоступен или не удалось подготовить коллекцию") from None

    @staticmethod
    def scope(workspace, knowledge, document=None):
        values = {"workspace_id": workspace, "knowledge_base_id": knowledge}
        if document is not None:
            values["document_id"] = document
        return models.Filter(must=[models.FieldCondition(key=key, match=models.MatchValue(value=value)) for key, value in values.items()])

    async def delete(self, workspace, knowledge, document=None):
        try:
            if await self.client.collection_exists(self.collection):
                await self.client.delete(self.collection, points_selector=models.FilterSelector(
                    filter=self.scope(workspace, knowledge, document)), wait=True)
        except Exception:
            raise IndexingError("Не удалось удалить векторы из Qdrant; повторите операцию после восстановления сервиса") from None

    async def upsert(self, document, chunks, vectors):
        try:
            points = [models.PointStruct(id=str(uuid5(NAMESPACE_URL,
                f'{document["workspace_id"]}/{document["knowledge_base_id"]}/{document["_id"]}/{chunk["position"]}')),
                vector=vector, payload={**chunk["metadata"], "text": chunk["text"], "position": chunk["position"],
                    "embedding_model": document["index_model"], "index_job_id": document["index_job_id"]})
                for chunk, vector in zip(chunks, vectors, strict=True)]
            await self.client.upsert(self.collection, points=points, wait=True)
        except Exception:
            raise IndexingError("Ошибка записи векторов Qdrant") from None


    async def search(self, workspace, knowledge, vector, documents, limit):
        if not documents:
            return []
        # Pair document IDs with the committed generation; never search partially indexed data.
        allowed = [models.Filter(must=[
            models.FieldCondition(key="document_id", match=models.MatchValue(value=document["_id"])),
            models.FieldCondition(key="index_job_id", match=models.MatchValue(value=document["index_job_id"])),
            models.FieldCondition(key="embedding_model", match=models.MatchValue(value=document["index_model"]))])
            for document in documents]
        query_filter = self.scope(workspace, knowledge)
        query_filter.must.append(models.Filter(should=allowed))
        try:
            result = await self.client.query_points(collection_name=self.collection, query=vector,
                query_filter=query_filter, limit=limit, with_payload=True, with_vectors=False)
            return result.points
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                return []
            raise IndexingError("Qdrant недоступен или не удалось выполнить поиск") from None
        except Exception:
            raise IndexingError("Qdrant недоступен или не удалось выполнить поиск") from None
