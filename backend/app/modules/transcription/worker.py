import asyncio
import logging
from datetime import timedelta
from time import monotonic
from uuid import uuid4
from fastapi import HTTPException
from app.modules.transcription.asr import ASRError, FasterWhisperASR
from app.modules.transcription.repository import TranscriptionRepository
from app.modules.transcription.schemas import ASRResult
from app.modules.transcription.storage import AudioStorage
from app.modules.workspaces.service import utc_now

logger = logging.getLogger(__name__)

class TranscriptionWorker:
    def __init__(self, database, settings, provider=None):
        self.database, self.settings = database, settings
        self.repository = TranscriptionRepository(database)
        self.storage = AudioStorage(settings.transcription_storage_root)
        self.provider = provider
        self.worker_id = uuid4().hex
        self._cleanup_at = 0

    async def consume_one(self):
        await self.repository.recover(self.settings)
        if monotonic() >= self._cleanup_at:
            await self.cleanup()
            self._cleanup_at = monotonic()+30
        job = await self.repository.claim(self.worker_id, self.settings)
        if job is None:
            return False
        await self.execute(job)
        return True

    async def execute(self, job):
        tasks = []
        async def heartbeat():
            while True:
                await asyncio.sleep(self.settings.worker_heartbeat_seconds)
                if not await self.repository.heartbeat(job, self.settings):
                    raise ASRError("ASR lease истёк или задача отозвана")
        try:
            owner = await self.database.workspaces.find_one({"_id": job["workspace_id"], "owner_id": job["owner_id"]})
            if owner is None:
                raise ASRError("Рабочее пространство недоступно")
            remaining = (job["deadline_at"]-utc_now()).total_seconds()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(min(remaining, self.settings.asr_timeout_seconds)):
                provider = self.provider if self.provider is not None else FasterWhisperASR(self.settings.model_copy(update={"asr_model": job["model"]}))
                tasks = [asyncio.create_task(provider.transcribe(self.storage.path(job["workspace_id"], job["_id"], job["extension"]), job["language"])), asyncio.create_task(heartbeat())]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if tasks[1] in done:
                    tasks[1].result()
                result = ASRResult.model_validate(tasks[0].result())
                if len(result.segments)>self.settings.asr_max_segments or sum(len(s.text)+1 for s in result.segments)>self.settings.asr_max_text_chars:
                    raise ASRError("Превышен лимит транскрипта")
                if any(s.end>job["duration"]+1 for s in result.segments) or any(a.start>b.start for a,b in zip(result.segments,result.segments[1:])):
                    raise ASRError("ASR вернул некорректные таймкоды")
                if not await self.repository.finish(job, result=result):
                    await self.repository.finish(job, error="Истекло время распознавания")
        except asyncio.CancelledError:
            # Leave processing with a lease; recovery retries the same ASR ID after restart.
            raise
        except (TimeoutError, ASRError) as exc:
            error = "Превышено время распознавания" if isinstance(exc, TimeoutError) else str(exc)
            await self.repository.finish(job, error=error)
        except Exception as exc:
            logger.warning("Transcription failed (%s)", type(exc).__name__)
            await self.repository.finish(job, error="Ошибка распознавания аудио")
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def cleanup(self):
        from app.modules.transcription.service import TranscriptionService
        service = TranscriptionService(self.database, self.settings)
        cutoff = utc_now()-timedelta(seconds=600)
        await self.repository.collection.update_many({"status": "uploading", "created_at": {"$lt": cutoff}},
            {"$set": {"status": "deleting"}})
        async for job in self.repository.collection.find({"status": "deleting"}).limit(100):
            try:
                await service.purge(job)
            except (OSError, ValueError) as exc:
                logger.warning("Audio recovery failed (%s)", type(exc).__name__)
            except HTTPException as exc:
                logger.info("Audio cleanup postponed (HTTP %s)", exc.status_code)
        async for workspace in self.database.workspaces.find({"transcription_ids.0": {"$exists": True}}).limit(100):
            for identifier in workspace.get("transcription_ids", []):
                if workspace.get("transcription_reservations", {}).get(identifier, utc_now()) >= cutoff:
                    continue
                if await self.repository.collection.find_one({"_id": identifier}) is None:
                    await service.workspaces.release_transcription(workspace["_id"], workspace["owner_id"], identifier)
