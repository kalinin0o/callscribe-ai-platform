from app.infrastructure.observability import stage
import asyncio
import math
from collections import defaultdict
import re
from pathlib import PurePosixPath
from uuid import uuid4
from fastapi import HTTPException

from app.infrastructure.io import run_io
from app.infrastructure.embeddings import OllamaEmbeddingProvider
from app.infrastructure.vector_store import KnowledgeVectorStore
from app.modules.knowledge.index_repository import IndexRepository
from app.modules.knowledge.index_errors import IndexingError
from app.modules.knowledge.reranker import rerank
from app.modules.knowledge.schemas import KnowledgeResponse, KnowledgePage, DocumentResponse, DocumentPage, KnowledgeSearchResponse, KnowledgeSearchHit
from app.modules.knowledge.storage import TYPES, InvalidDocument, validate_document
from app.modules.workspaces.service import utc_now


def public_base(document):
    return KnowledgeResponse(id=document["_id"], deleting=document["state"] == "deleting",
        **{key: document[key] for key in KnowledgeResponse.model_fields if key not in {"id", "deleting"}})


def public_document(document):
    return DocumentResponse(id=document["_id"], index_cleanup_pending=document.get("index_stage") in {"cleanup", "cleanup_running"},
        **{key: document[key] for key in DocumentResponse.model_fields if key not in {"id", "index_cleanup_pending"} and key in document})


class KnowledgeService:
    def __init__(self, repository, workspaces, storage, settings):
        self.repository, self.workspaces, self.storage, self.settings = repository, workspaces, storage, settings

    async def require_owner(self, workspace, owner):
        if await self.workspaces.get_owned(workspace, owner) is None:
            raise HTTPException(404, "Ресурс не найден")

    async def require_base(self, workspace, owner, knowledge):
        await self.require_owner(workspace, owner)
        document = await self.repository.get(workspace, knowledge)
        if document is None:
            raise HTTPException(404, "Ресурс не найден")
        return document

    async def create(self, workspace, owner, data):
        await self.require_owner(workspace, owner)
        knowledge, now = uuid4().hex, utc_now()
        if not await self.workspaces.reserve_knowledge(workspace, owner, knowledge):
            raise HTTPException(404, "Ресурс не найден")
        document = {"_id": knowledge, "workspace_id": workspace, **data.model_dump(), "created_at": now,
            "updated_at": now, "state": "active", "active_operations": []}
        try:
            await self.repository.create(document)
        except BaseException:
            # An ambiguous insert failure may have persisted the record; remove only this new ID.
            async def cleanup():
                await self.repository.remove_created(workspace, knowledge)
                await self.workspaces.release_knowledge(workspace, owner, knowledge)
            await asyncio.shield(cleanup())
            raise
        return public_base(document)

    async def list(self, workspace, owner, offset, limit):
        await self.require_owner(workspace, owner)
        items, total = await self.repository.list(workspace, offset, limit)
        return KnowledgePage(items=[public_base(item) for item in items], total=total, offset=offset, limit=limit)

    async def get(self, workspace, owner, knowledge):
        return public_base(await self.require_base(workspace, owner, knowledge))

    async def update(self, workspace, owner, knowledge, data):
        await self.require_base(workspace, owner, knowledge)
        document = await self.repository.update(workspace, knowledge, {**data.model_dump(exclude_unset=True), "updated_at": utc_now()})
        if document is None:
            raise HTTPException(409, "База знаний удаляется")
        return public_base(document)

    async def _purge_document(self, workspace, knowledge, document, extension):
        await run_io(self.storage.remove, workspace, knowledge, document, extension)
        await self.repository.remove_document(workspace, knowledge, document)

    async def delete(self, workspace, owner, knowledge):
        await self.require_base(workspace, owner, knowledge)
        if not await self.repository.mark_deleting(workspace, knowledge):
            raise HTTPException(409, "Выполняется операция с документом; повторите удаление после её завершения")
        collections = set()
        async for document in self.repository.all_documents(workspace, knowledge):
            if document.get("index_collection"):
                collections.update(document.get("index_collections", [document["index_collection"]]))
        for collection in collections:
            await self._delete_vectors(workspace, knowledge, collection)
        async for document in self.repository.all_documents(workspace, knowledge):
            await self._purge_document(workspace, knowledge, document["_id"], document["extension"])
        await run_io(self.storage.remove_directory, workspace, knowledge)
        await self.repository.remove(workspace, knowledge)
        await self.workspaces.release_knowledge(workspace, owner, knowledge)

    async def documents(self, workspace, owner, knowledge, offset, limit):
        await self.require_base(workspace, owner, knowledge)
        items, total = await self.repository.list_documents(workspace, knowledge, offset, limit)
        return DocumentPage(items=[public_document(item) for item in items], total=total, offset=offset, limit=limit)

    async def upload(self, workspace, owner, knowledge, upload):
        await self.require_base(workspace, owner, knowledge)
        filename = re.sub(r"[\x00-\x1f\x7f]", "_", PurePosixPath((upload.filename or "").replace("\\", "/")).name)[:255]
        extension = PurePosixPath(filename).suffix.lower()
        if extension not in TYPES:
            raise HTTPException(422, "Поддерживаются PDF, DOCX, TXT и MD")
        document, operation = uuid4().hex, uuid4().hex
        if not await self.repository.reserve(workspace, knowledge, operation):
            raise HTTPException(409, "База знаний удаляется")
        try:
            await self.repository.begin_document({"_id": document, "workspace_id": workspace, "knowledge_base_id": knowledge,
                "filename": filename, "extension": extension, "content_type": TYPES[extension], "size": 0,
                "status": "uploaded", "storage_state": "uploading", "created_at": utc_now()})
            size = 0
            with self.storage.open_new(workspace, knowledge, document, extension) as target:
                while chunk := await upload.read(64 * 1024):
                    size += len(chunk)
                    if size > self.settings.max_upload_bytes:
                        raise HTTPException(413, "Превышен допустимый размер документа")
                    await run_io(target.write, chunk)
            if not size:
                raise HTTPException(422, "Документ пуст")
            await run_io(validate_document, self.storage.path(workspace, knowledge, document, extension), extension,
                self.settings.max_knowledge_unpacked_bytes)
            return public_document(await self.repository.publish_document(workspace, knowledge, document, size))
        except BaseException as exc:
            await asyncio.shield(self._purge_document(workspace, knowledge, document, extension))
            if isinstance(exc, InvalidDocument):
                raise HTTPException(422, str(exc)) from None
            raise
        finally:
            await asyncio.shield(self.repository.release(workspace, knowledge, operation))

    async def delete_document(self, workspace, owner, knowledge, document):
        await self.require_base(workspace, owner, knowledge)
        operation = uuid4().hex
        if not await self.repository.reserve(workspace, knowledge, operation):
            raise HTTPException(409, "База знаний удаляется")
        try:
            item = await self.repository.get_document(workspace, knowledge, document)
            if item is None:
                raise HTTPException(404, "Ресурс не найден")
            if not await self.repository.mark_document_deleting(workspace, knowledge, document):
                raise HTTPException(409, "Документ индексируется или ожидает очистки векторов")
            if item.get("index_collection"):
                for collection in item.get("index_collections", [item["index_collection"]]):
                    await self._delete_vectors(workspace, knowledge, collection, document)
            await self._purge_document(workspace, knowledge, document, item["extension"])
        finally:
            await asyncio.shield(self.repository.release(workspace, knowledge, operation))


    async def _delete_vectors(self, workspace, knowledge, collection, document=None):
        vectors = KnowledgeVectorStore(self.settings, collection)
        try:
            await vectors.delete(workspace, knowledge, document)
        except IndexingError as exc:
            raise HTTPException(503, str(exc)) from None
        finally:
            await vectors.close()

    async def index_status(self, workspace, owner, knowledge, document):
        await self.require_base(workspace, owner, knowledge)
        item = await self.repository.get_document(workspace, knowledge, document)
        if item is None:
            raise HTTPException(404, "Ресурс не найден")
        return public_document(item)

    async def start_indexing(self, workspace, owner, knowledge, document):
        await self.index_status(workspace, owner, knowledge, document)
        operation = "index:" + uuid4().hex
        if not await self.repository.reserve(workspace, knowledge, operation):
            raise HTTPException(409, "База знаний удаляется")
        scheduled = None
        try:
            scheduled = await IndexRepository(self.repository.database).schedule(workspace, knowledge, document, self.settings, operation)
            if scheduled is None:
                raise HTTPException(409, "Индексация уже запущена или ожидается завершение очистки")
            return public_document(scheduled)
        finally:
            if scheduled is None:
                # Preserve a reservation if an ambiguous Mongo acknowledgement hid a queued job.
                async def release_if_unscheduled():
                    current = await self.repository.get_document(workspace, knowledge, document)
                    if current is None or current.get("index_operation") != operation:
                        await self.repository.release(workspace, knowledge, operation)
                await asyncio.shield(release_if_unscheduled())


    async def search(self, workspace, owner, knowledge, data):
        base = await self.require_base(workspace, owner, knowledge)
        if base["state"] != "active":
            raise HTTPException(409, "База знаний удаляется")
        eligible = await self.repository.searchable_documents(workspace, knowledge)
        if not eligible:
            return KnowledgeSearchResponse(query=data.query, top_k=data.top_k, items=[])
        groups = defaultdict(list)
        snapshot = {}
        for document in eligible:
            groups[document["index_collection"]].append(document)
            snapshot[(document["index_collection"], document["_id"], document["index_job_id"])] = document
        embedding = None
        candidates = []
        rerank_metadata = {}
        try:
            embedding = OllamaEmbeddingProvider(self.settings)
            # Retrieval prefix recommended by the mxbai model card, for queries only.
            with stage("embedding", model=self.settings.embedding_model):
                vector = (await embedding.embed(["Represent this sentence for searching relevant passages: " + data.query]))[0]
            for collection, documents in groups.items():
                vectors = KnowledgeVectorStore(self.settings, collection)
                try:
                    # Bound filter size. Top-k per partition is sufficient for global top-k.
                    for offset in range(0, len(documents), 128):
                        with stage("qdrant", documents=len(documents[offset:offset + 128])) as observation:
                            points = await vectors.search(workspace, knowledge, vector, documents[offset:offset + 128], self.settings.knowledge_search_candidates)
                            observation.update(candidates=len(points), documents=len({(point.payload or {}).get("document_id") for point in points}))
                        for point in points:
                            payload = point.payload or {}
                            key = (collection, payload.get("document_id"), payload.get("index_job_id"))
                            document = snapshot.get(key)
                            if (document is None or payload.get("workspace_id") != workspace
                                    or payload.get("knowledge_base_id") != knowledge
                                    or payload.get("embedding_model") != document["index_model"]):
                                continue
                            text, score = payload.get("text"), point.score
                            if not isinstance(text, str) or not text.strip() or not math.isfinite(score):
                                continue
                            page = payload.get("page_number")
                            if not isinstance(page, int) or isinstance(page, bool) or page < 1:
                                page = None
                            rerank_metadata[str(point.id)] = {field: payload[field] for field in ("equipment_models", "parameter", "unit", "section") if field in payload}
                            candidates.append((key, KnowledgeSearchHit(document_id=document["_id"], filename=document["filename"],
                                page_number=page, text=text, score=score, chunk_id=str(point.id))))
                finally:
                    await vectors.close()
        except IndexingError as exc:
            raise HTTPException(503, str(exc)) from None
        finally:
            if embedding is not None:
                await embedding.close()
        # Revalidate after external I/O: deletion/reindexing may have happened in the meantime.
        base = await self.require_base(workspace, owner, knowledge)
        if base["state"] != "active":
            raise HTTPException(409, "База знаний удаляется")
        current = await self.repository.searchable_documents(workspace, knowledge, list({hit.document_id for _, hit in candidates}))
        active = {(item["index_collection"], item["_id"], item["index_job_id"]): item for item in current}
        hits, seen = [], set()
        for key, hit in sorted(candidates, key=lambda item: (-item[1].score, item[1].chunk_id)):
            if key not in active or hit.chunk_id in seen:
                continue
            seen.add(hit.chunk_id)
            hit.filename = active[key]["filename"]
            hits.append(hit)
        pool = hits[:self.settings.knowledge_search_candidates]
        with stage("reranking", candidates=len(pool)) as observation:
            ordered = rerank(data.query, pool, rerank_metadata)
            observation.update(chunks=min(len(ordered), data.top_k), documents=len({hit.document_id for hit in ordered[:data.top_k]}))
        return KnowledgeSearchResponse(query=data.query, top_k=data.top_k, items=ordered[:data.top_k])
