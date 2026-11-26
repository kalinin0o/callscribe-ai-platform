import asyncio
import logging

logger = logging.getLogger(__name__)
from uuid import uuid4
from app.infrastructure.vector_store import KnowledgeVectorStore
from app.modules.knowledge.index_errors import IndexingError, IndexLeaseLost
from app.modules.knowledge.index_processor import index_document
from app.modules.knowledge.index_repository import IndexRepository


class KnowledgeIndexWorker:
    def __init__(self, database, settings, handler=None):
        self.database, self.settings = database, settings
        self.repository = IndexRepository(database)
        self.worker_id = uuid4().hex
        self.handler = handler or index_document

    async def maintain(self):
        # Retain reservations until delayed, confirmed cleanup; never reclaim inference.
        await self.repository.expire(self.settings.qdrant_timeout_seconds * 2)
        job = await self.repository.claim_cleanup(self.settings.qdrant_timeout_seconds * 4 + 10)
        if job:
            try:
                for collection in job.get("index_collections", [job["index_collection"]]):
                    vectors = KnowledgeVectorStore(self.settings, collection)
                    try:
                        await vectors.delete(job["workspace_id"], job["knowledge_base_id"], job["_id"])
                    finally:
                        await vectors.close()
                await self.repository.finish_cleanup(job)
            except IndexingError:
                logger.warning("Vector cleanup pending for document %s", job["_id"])
        await self.repository.release_finished()

    async def consume_one(self):
        await self.maintain()
        job = await self.repository.claim(self.worker_id, self.settings.worker_lease_seconds, self.settings.knowledge_index_timeout_seconds)
        if job is None:
            return False
        await self.execute(job)
        await self.repository.release_finished()
        return True

    async def execute(self, job):
        async def report(value):
            if not await self.repository.progress(job, value):
                raise IndexLeaseLost()
        async def heartbeat():
            while True:
                await asyncio.sleep(self.settings.worker_heartbeat_seconds)
                if not await self.repository.heartbeat(job, self.settings.worker_lease_seconds):
                    raise IndexLeaseLost()
        tasks, error, lost, cancelled = [], None, False, False
        try:
            async with asyncio.timeout(self.settings.knowledge_index_timeout_seconds):
                tasks = [asyncio.create_task(self.handler(self.database, job, self.settings, report)), asyncio.create_task(heartbeat())]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if tasks[1] in done:
                    tasks[1].result()
                    raise IndexLeaseLost()
                if not await self.repository.finish(job, tasks[0].result()):
                    raise IndexLeaseLost()
        except IndexLeaseLost:
            lost = True
        except IndexingError as exc:
            error = str(exc)
        except TimeoutError:
            error = "Превышено время индексации документа"
        except asyncio.CancelledError:
            cancelled, error = True, "Worker остановлен во время индексации; требуется ручной повтор"
        except Exception:
            error = "Ошибка индексации документа; подробности содержимого не журналируются"
        finally:
            # Stop handlers and await in-flight I/O before publishing a terminal failure.
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        if error and not lost:
            await asyncio.shield(self.repository.fail(job, error, self.settings.qdrant_timeout_seconds * 2))
        if cancelled:
            raise asyncio.CancelledError()
