import argparse
import asyncio
import logging
import signal
from uuid import uuid4
from functools import partial
from time import monotonic
from app.modules.analyses.recovery import reconcile

from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from app.config import Settings
from app.infrastructure.llm import LLMProviderError
from app.modules.analyses.processor import local_test_handler
from app.modules.analyses.repository import AnalysisRepository, TIMEOUT_ERROR
from app.modules.workspaces.service import utc_now
from app.modules.analyses.schemas import AnalysisResult

logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    pass


class AnalysisWorker:
    def __init__(self, database, settings: Settings, handler=None):
        self.database, self.settings = database, settings
        self.handler = handler if handler is not None else partial(local_test_handler, settings=settings)
        self.repository = AnalysisRepository(database)
        self.worker_id = uuid4().hex
        self._recovery_at = 0.0

    async def consume_one(self):
        if monotonic() >= self._recovery_at:
            await reconcile(self.database, self.settings)
            self._recovery_at = monotonic() + 30
        await self.repository.expire_abandoned()
        await self.repository.release_finished_files()
        job = await self.repository.claim(self.worker_id, self.settings.worker_lease_seconds,
                                           self.settings.analysis_timeout_seconds)
        if job is None:
            return False
        await self.execute(job)
        await self.repository.release_finished_files()
        return True

    async def execute(self, job):
        last_progress = job["progress"]

        async def report(value):
            nonlocal last_progress
            if isinstance(value, bool) or not isinstance(value, int) or not last_progress <= value <= 99:
                raise ValueError("Invalid progress")
            if not await self.repository.progress(job, value):
                raise LeaseLost()
            last_progress = value

        async def heartbeat():
            while True:
                await asyncio.sleep(self.settings.worker_heartbeat_seconds)
                if not await self.repository.heartbeat(job, self.settings.worker_lease_seconds):
                    raise LeaseLost()

        tasks = []
        try:
            # Claim deadline is authoritative; DB/network time before execute is not a new budget.
            remaining = min(self.settings.analysis_timeout_seconds, (job["deadline_at"] - utc_now()).total_seconds())
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                tasks = [asyncio.create_task(self.handler(self.database, job, report)), asyncio.create_task(heartbeat())]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if tasks[1] in done:
                    tasks[1].result()
                    raise LeaseLost()
                result = AnalysisResult.model_validate(tasks[0].result()).model_dump(exclude_unset=True)
                if not await self.repository.finish(job, result=result):
                    # Deadline can win between handler completion and the atomic success write.
                    await self.repository.finish_expired(job)
        except LeaseLost:
            # A rejected heartbeat/progress may mean deadline expiry, not a different owner.
            # Repository CAS distinguishes these cases and preserves lease/token fencing.
            if not await self.repository.finish_expired(job):
                logger.warning("Lease lost for analysis %s", job["_id"])
        except LLMProviderError as exc:
            await self.repository.finish(job, error=str(exc))
        except TimeoutError:
            await self.repository.finish(job, error=TIMEOUT_ERROR)
        except asyncio.CancelledError:
            await asyncio.shield(self.repository.finish(job, error="Worker остановлен до завершения анализа"))
            raise
        except Exception as exc:
            # Never expose handler exception text or dialogue contents through the API/logs.
            logger.error("Analysis %s failed (%s)", job["_id"], type(exc).__name__)
            await self.repository.finish(job, error="Ошибка выполнения тестового обработчика")
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self, stop: asyncio.Event):
        while not stop.is_set():
            try:
                if await self.consume_one():
                    continue
            except PyMongoError:
                logger.warning("Worker database unavailable; will retry")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.settings.worker_poll_seconds)
            except TimeoutError:
                pass


async def run_workers(stop, analytics, knowledge, *additional):
    # One bounded consumer per module in the same process; indexing never stalls analytics.
    async def consume(worker):
        while not stop.is_set():
            try:
                if await worker.consume_one():
                    await asyncio.sleep(0)
                    continue
            except PyMongoError:
                logger.warning("Worker database unavailable; will retry polling")
            try:
                await asyncio.wait_for(stop.wait(), analytics.settings.worker_poll_seconds)
            except TimeoutError:
                pass
    tasks = [asyncio.create_task(consume(worker)) for worker in (analytics, knowledge, *additional)]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def main(healthcheck=False):
    settings = Settings()
    client = AsyncMongoClient(settings.mongodb_uri.get_secret_value(), tz_aware=True,
                              serverSelectionTimeoutMS=settings.mongodb_timeout_ms,
                              connectTimeoutMS=settings.mongodb_timeout_ms, timeoutMS=settings.mongodb_timeout_ms)
    try:
        database = client[settings.mongodb_database]
        await database.command("ping")
        if healthcheck:
            return
        # Keep --healthcheck independent from heavy document-reader imports.
        from app.modules.knowledge.index_worker import KnowledgeIndexWorker
        worker = AnalysisWorker(database, settings)
        await worker.repository.ensure_indexes()
        knowledge = KnowledgeIndexWorker(database, settings)
        await knowledge.repository.ensure_indexes()
        from app.modules.transcription.worker import TranscriptionWorker
        transcription = TranscriptionWorker(database, settings)
        await transcription.repository.ensure_indexes()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        runner = asyncio.create_task(run_workers(stop, worker, knowledge, transcription))

        def shutdown(*_):
            loop.call_soon_threadsafe(stop.set)
            loop.call_soon_threadsafe(runner.cancel)

        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, shutdown)
        try:
            await runner
        except asyncio.CancelledError:
            pass
        finally:
            await worker.repository.release_finished_files()
    finally:
        await client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main(parser.parse_args().healthcheck))
