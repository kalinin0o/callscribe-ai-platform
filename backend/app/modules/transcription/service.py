import asyncio
import hashlib
import re
from pathlib import PurePosixPath
from types import SimpleNamespace
from uuid import uuid4
from fastapi import HTTPException
from pymongo import UpdateOne
from pymongo.errors import DuplicateKeyError, PyMongoError
from app.infrastructure.io import run_io
from app.modules.transcription.audio import AudioError, probe_audio
from app.modules.transcription.repository import TranscriptionRepository
from app.modules.transcription.schemas import TranscriptionResponse, TranscriptionPage, TranscriptResponse, Language
from app.modules.transcription.storage import AudioStorage
from app.modules.files.repository import FileRepository
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.service import utc_now
from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.service import AnalysisService

TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
LANGUAGES = {"ru", "en", "de", "fr", "es", "it", "pt", "uk", "auto"}

def public(job):
    if job["status"] not in ("queued", "processing", "completed", "failed"):
        raise HTTPException(409, "Загрузка или удаление ещё не завершены")
    return TranscriptionResponse(id=job["_id"], **{key:job[key] for key in TranscriptionResponse.model_fields if key!="id" and key in job})

class TranscriptionService:
    def __init__(self, database, settings):
        self.database, self.settings = database, settings
        self.repository = TranscriptionRepository(database)
        self.workspaces = WorkspaceRepository(database)
        self.files = FileRepository(database)
        self.storage = AudioStorage(settings.transcription_storage_root)

    async def require_owner(self, workspace, owner):
        if await self.workspaces.get_owned(workspace, owner) is None:
            raise HTTPException(404, "Ресурс не найден")

    async def require(self, workspace, owner, identifier):
        await self.require_owner(workspace, owner)
        job = await self.repository.get(workspace, owner, identifier)
        if job is None:
            raise HTTPException(404, "Ресурс не найден")
        return job

    async def read_upload(self, upload, target=None):
        size, digest = 0, hashlib.sha256()
        while chunk := await upload.read(65536):
            size += len(chunk)
            if size>self.settings.max_audio_upload_bytes:
                raise HTTPException(413, "Превышен допустимый размер аудио")
            digest.update(chunk)
            if target is not None:
                await run_io(target.write, chunk)
        if size==0:
            raise HTTPException(422, "Аудиофайл пуст")
        return size, digest.hexdigest()

    async def upload(self, workspace, owner, upload, key, language=None):
        await self.require_owner(workspace, owner)
        language = language if language is not None else self.settings.asr_language
        if language not in LANGUAGES:
            raise HTTPException(422, "Неподдерживаемый язык транскрибации")
        name = re.sub(r"[\x00-\x1f\x7f]", "_", PurePosixPath((upload.filename or "").replace("\\", "/")).name)[:255]
        extension = PurePosixPath(name).suffix.lower()
        if extension not in TYPES:
            raise HTTPException(422, "Поддерживаются только WAV, MP3 и M4A")
        existing = await self.repository.by_key(owner, key)
        if existing:
            size, digest = await self.read_upload(upload)
            if existing["status"]=="uploading":
                raise HTTPException(409, "Загрузка с этим ключом ещё выполняется; повторите позже")
            if existing["workspace_id"]!=workspace or existing.get("sha256")!=digest or existing.get("requested_language",existing["language"])!=language or existing["filename"]!=name:
                raise HTTPException(409, "Idempotency-Key уже использован с другим аудио или параметрами")
            return public(existing)
        identifier = uuid4().hex
        if not await self.workspaces.reserve_transcription(workspace, owner, identifier):
            raise HTTPException(404, "Ресурс не найден")
        job = {"_id":identifier, "workspace_id":workspace, "owner_id":owner, "filename":name,
            "extension":extension, "content_type":TYPES[extension], "status":"uploading", "created_at":utc_now(),
            "language":language, "requested_language":language, "model":self.settings.asr_model, "idempotency_key":key, "attempts":0,
            "finished_at":None, "error":None, "segment_count":0, "retry_generation":0}
        try:
            await self.repository.collection.insert_one(job)
            async with asyncio.timeout(180):
                with self.storage.open_new(workspace, identifier, extension) as target:
                    size, digest = await self.read_upload(upload, target)
                info = await probe_audio(self.storage.path(workspace, identifier, extension), extension, self.settings.max_audio_duration_seconds)
            for slot in range(self.settings.asr_max_active_per_user):
                try:
                    changed = await self.repository.collection.update_one({"_id":identifier, "status":"uploading"},
                        {"$set":{**info,"size":size,"sha256":digest,"status":"queued","active_slot":slot}})
                    if not changed.matched_count:
                        raise HTTPException(409, "Загрузка отозвана recovery")
                    return public(await self.repository.get(workspace, owner, identifier))
                except DuplicateKeyError:
                    continue
            raise HTTPException(429, "Превышен лимит активных транскрипций")
        except BaseException as exc:
            saved = await self.repository.get(workspace, owner, identifier)
            if saved and saved["status"] in ("queued", "processing", "completed", "failed"):
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return public(saved)
            await asyncio.shield(self.purge(job))
            if isinstance(exc, DuplicateKeyError):
                raise HTTPException(409, "Параллельная загрузка с тем же ключом; повторите запрос") from None
            if isinstance(exc, (AudioError, TimeoutError)):
                raise HTTPException(422, str(exc) if isinstance(exc, AudioError) else "Истекло время загрузки аудио") from None
            raise

    async def list(self, workspace, owner, offset, limit):
        await self.require_owner(workspace, owner)
        rows, total = await self.repository.list(workspace, owner, offset, limit)
        return TranscriptionPage(items=[public(job) for job in rows],total=total,offset=offset,limit=limit)

    async def transcript(self, workspace, owner, identifier, offset, limit):
        job = await self.require(workspace, owner, identifier)
        if job["status"]!="completed":
            raise HTTPException(409, "Транскрипт ещё не готов")
        return TranscriptResponse(transcription_id=identifier,text=job["text"],segments=job["segments"][offset:offset+limit],
            total_segments=len(job["segments"]),offset=offset,limit=limit,model=job["model"],language=job["language"])

    async def retry(self, workspace, owner, identifier):
        job = await self.require(workspace, owner, identifier)
        if job["status"]!="failed":
            raise HTTPException(409, "Повторить можно только неудачную транскрипцию")
        for slot in range(self.settings.asr_max_active_per_user):
            try:
                changed = await self.repository.collection.update_one({"_id":identifier,"status":"failed","attempts":job["attempts"],"retry_generation":job.get("retry_generation",0)},
                    {"$set":{"status":"queued","attempts":0,"active_slot":slot,"error":None,"finished_at":None},"$inc":{"retry_generation":1}})
                if not changed.matched_count:
                    raise HTTPException(409, "Задание уже возобновлено")
                return public(await self.repository.get(workspace,owner,identifier))
            except DuplicateKeyError:
                continue
        raise HTTPException(429, "Превышен лимит активных транскрипций")

    async def purge(self, job):
        source = await self.files.get(job["workspace_id"],job["_id"],("ready","importing","deleting"))
        if source is not None:
            if source.get("source_transcription_id")!=job["_id"]:
                raise ValueError("Unexpected transcript source")
            if not await self.files.mark_deleting(job["_id"]):
                raise HTTPException(409,"Транскрипт используется активным анализом")
            await self.files.remove_children(job["_id"])
            await self.files.remove_metadata(job["_id"])
        await self.workspaces.release_file(job["workspace_id"],job["owner_id"],job["_id"])
        await run_io(self.storage.remove, job["workspace_id"], job["_id"], job["extension"])
        await self.repository.collection.delete_one({"_id":job["_id"]})
        await self.workspaces.release_transcription(job["workspace_id"],job["owner_id"],job["_id"])

    async def delete(self, workspace, owner, identifier):
        job = await self.require(workspace,owner,identifier)
        if job["status"]=="deleting":
            await self.purge(job)
            return
        query={"_id":identifier,"status":{"$in":["queued","completed","failed"]},"$or":[
            {"export_until":{"$exists":False}},{"export_until":{"$lte":utc_now()}}]}
        changed=await self.repository.collection.update_one(query,{"$set":{"status":"deleting"}})
        if not changed.matched_count:
            raise HTTPException(409,"Дождитесь завершения распознавания или передачи в анализ")
        try:
            await self.purge(job)
        except HTTPException:
            await self.repository.collection.update_one({"_id":identifier,"status":"deleting"},{"$set":{"status":job["status"]}})
            raise

    async def materialize(self, job):
        identifier=job["_id"];workspace=job["workspace_id"];owner=job["owner_id"]
        existing = await self.files.get(workspace,identifier)
        if existing:
            if existing.get("source_transcription_id") != identifier:
                raise HTTPException(409,"Конфликт источника транскрипта")
            return
        if not await self.workspaces.reserve_file(workspace,owner,identifier):
            raise HTTPException(404,"Ресурс не найден")
        await self.database.files.update_one({"_id":identifier},{"$setOnInsert":{
            "workspace_id":workspace,"status":"importing","created_at":utc_now(),"name":job["filename"]+" · транскрипт",
            "source_kind":"transcription","source_transcription_id":identifier}},upsert=True)
        await self.database.dialogues.update_one({"_id":identifier},{"$setOnInsert":{
            "file_id":identifier,"position":0,"external_id":identifier,"utterance_count":len(job["segments"]),
            "metadata":{"source_transcription_id":identifier,"asr_model":job["model"],"language":job["language"]}}},upsert=True)
        operations=[UpdateOne({"_id":f"{identifier}:{position}"},{"$setOnInsert":{
            "file_id":identifier,"dialogue_id":identifier,"position":position,"role":None,"text":segment["text"],
            "metadata":{"start":segment["start"],"end":segment["end"]}}},upsert=True) for position,segment in enumerate(job["segments"])]
        for start in range(0,len(operations),500):
            await self.database.utterances.bulk_write(operations[start:start+500],ordered=True)
        await self.files.publish(identifier,{"format":"transcript","size_bytes":job["size"],"row_count":len(operations),
            "dialogue_count":1,"utterance_count":len(operations)})

    async def analyze(self, workspace, owner, identifier, data, key):
        job=await self.require(workspace,owner,identifier)
        if job["status"]!="completed":
            raise HTTPException(409,"Для анализа нужен готовый транскрипт")
        token=await self.repository.lock_export(job)
        if token is None:
            raise HTTPException(409,"Транскрипт уже передаётся в анализ; повторите с тем же ключом")
        try:
            async with asyncio.timeout(60):
                await self.materialize(job)
                current=await self.repository.collection.find_one({"_id":identifier,"status":"completed","export_token":token,"export_until":{"$gt":utc_now()}})
                if current is None:
                    raise HTTPException(409,"Передача транскрипта отозвана")
                analysis=AnalysisService(AnalysisRepository(self.database),self.workspaces,self.files,self.settings)
                accepted=await analysis.create(workspace,owner,identifier,data.question,data.provider,data.model,
                    idempotency_key=f"audio:{identifier}:{key}")
                await self.database.analyses.update_one({"_id":accepted.analysis_id,"workspace_id":workspace,"owner_id":owner},
                    {"$set":{"transcription_id":identifier}})
                await self.repository.collection.update_one({"_id":identifier,"export_token":token},{"$set":{"last_analysis_id":accepted.analysis_id}})
                return accepted
        finally:
            await self.repository.unlock_export(job,token)
