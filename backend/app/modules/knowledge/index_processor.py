from app.infrastructure.io import run_io
from app.infrastructure.embeddings import OllamaEmbeddingProvider
from app.infrastructure.vector_store import KnowledgeVectorStore
from app.modules.knowledge.extraction import extract_chunks
from app.modules.knowledge.index_errors import IndexingError, IndexLeaseLost
from app.modules.knowledge.index_repository import IndexRepository
from app.modules.knowledge.storage import KnowledgeStorage


async def index_document(database, job, settings, report, embedding=None, vectors=None):
    repository = IndexRepository(database)
    base = await database.knowledge_bases.find_one({"_id": job["knowledge_base_id"], "workspace_id": job["workspace_id"], "state": "active"})
    workspace = await database.workspaces.find_one({"_id": job["workspace_id"]})
    if base is None or workspace is None:
        raise IndexingError("Источник индексации недоступен")
    storage = KnowledgeStorage(settings.knowledge_storage_root)
    chunks = await run_io(extract_chunks, storage.path(job["workspace_id"], job["knowledge_base_id"], job["_id"], job["extension"]),
        job, job["index_chunk_size"], job["index_chunk_overlap"], settings.knowledge_max_text_chars, settings.knowledge_max_chunks)
    owns_embedding, owns_vectors = embedding is None, vectors is None
    embedding = embedding if embedding is not None else OllamaEmbeddingProvider(settings, job["index_model"])
    try:
        vectors = vectors if vectors is not None else KnowledgeVectorStore(settings, job["index_collection"])
        await report(1)
        await vectors.ensure_collection()
        if not await repository.active(job):
            raise IndexLeaseLost()
        await vectors.delete(job["workspace_id"], job["knowledge_base_id"], job["_id"])
        for collection in job.get("index_collections", []):
            if collection != job["index_collection"]:
                previous = KnowledgeVectorStore(settings, collection)
                try:
                    await previous.delete(job["workspace_id"], job["knowledge_base_id"], job["_id"])
                finally:
                    await previous.close()

        batch = settings.knowledge_embedding_batch_size
        for offset in range(0, len(chunks), batch):
            await report(max(1, offset * 99 // len(chunks)))
            portion = chunks[offset:offset + batch]
            embedded = await embedding.embed([chunk["text"] for chunk in portion])
            if not await repository.active(job):
                raise IndexLeaseLost()
            await vectors.upsert(job, portion, embedded)
        await report(99)
        return len(chunks)
    finally:
        try:
            if owns_embedding:
                await embedding.close()
        finally:
            if owns_vectors and vectors is not None:
                await vectors.close()
