import asyncio
import hashlib
import json
from pymongo.errors import DuplicateKeyError, PyMongoError
from app.modules.analyses.preflight import check_file
from app.modules.analyses.aggregation import summarize
from collections import Counter
from uuid import uuid4
from fastapi import HTTPException
from app.config import Settings
from app.infrastructure.llm import LLMProviderError
from app.infrastructure.llm_registry import validate_task_selection
from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.schemas import AnalysisAccepted, AnalysisPage, AnalysisResponse, DialogueResult, DialogueResultPage
from app.modules.files.repository import FileRepository
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.service import utc_now


def public_analysis(document):
    document = {**document, "uncertain_calls": document.get("uncertain_calls", False) or (document.get("status") == "failed" and not document.get("call_tracking") and document.get("provider", "mock") != "mock")}
    return AnalysisResponse(analysis_id=document["_id"], **{
        key: document[key] for key in AnalysisResponse.model_fields if key != "analysis_id" and key in document
    })


class AnalysisService:
    def __init__(self, repository: AnalysisRepository, workspaces: WorkspaceRepository, files: FileRepository, settings: Settings | None = None):
        self.settings = settings if settings is not None else Settings()
        self.repository, self.workspaces, self.files = repository, workspaces, files

    async def require_owner(self, workspace_id, owner_id):
        if await self.workspaces.get_owned(workspace_id, owner_id) is None:
            raise HTTPException(404, "Ресурс не найден")

    async def create(self, workspace_id, owner_id, file_id, question=None, provider="mock", model="mock-v1", idempotency_key=None):
        await self.require_owner(workspace_id, owner_id)
        fingerprint = hashlib.sha256(json.dumps([workspace_id, file_id, question, provider, model], ensure_ascii=False).encode()).hexdigest()
        if idempotency_key:
            existing = await self.repository.by_key(owner_id, idempotency_key)
            if existing:
                if existing.get("request_fingerprint") != fingerprint:
                    raise HTTPException(409, "Idempotency-Key уже использован с другими параметрами")
                return AnalysisAccepted(analysis_id=existing["_id"], status=existing["status"])
        try:
            await validate_task_selection(self.settings, provider, model)
        except LLMProviderError as exc:
            raise HTTPException(422, str(exc)) from None
        if provider != "mock" and not question:
            raise HTTPException(422, "Для LLM-анализа необходим вопрос")
        await self.repository.assign_legacy_slots(owner_id)
        source = await self.files.get(workspace_id, file_id)
        if source is None:
            raise HTTPException(404, "Ресурс не найден")
        preflight = await check_file(self.repository.collection.database, source, question, provider, model, self.settings)
        analysis_id = uuid4().hex
        file = await self.files.reserve_analysis(workspace_id, file_id, analysis_id)
        if file is None:
            raise HTTPException(404, "Ресурс не найден")
        try:
            document = {
                "_id": analysis_id, "workspace_id": workspace_id, "owner_id": owner_id,
                "provider": provider, "model": model, "call_tracking": True,
                "file_id": file_id, "file_name": file["name"], "status": "queued", "progress": 0,
                "created_at": utc_now(), "started_at": None, "finished_at": None,
                "error": None, "result": None, "reservation_released": False, "preflight": preflight,
                **({"idempotency_key": idempotency_key, "request_fingerprint": fingerprint} if idempotency_key else {}),
                **({"question": question} if question is not None else {}),
            }
            for slot in range(self.settings.analysis_max_active_per_user):
                document["active_slot"] = slot
                try:
                    await self.repository.create(document)
                    break
                except DuplicateKeyError:
                    if idempotency_key:
                        existing = await self.repository.by_key(owner_id, idempotency_key)
                        if existing:
                            if existing.get("request_fingerprint") != fingerprint:
                                raise HTTPException(409, "Idempotency-Key уже использован с другими параметрами")
                            await self.files.release_analysis(workspace_id, file_id, analysis_id)
                            return AnalysisAccepted(analysis_id=existing["_id"], status=existing["status"])
            else:
                raise HTTPException(429, "Превышен лимит активных анализов пользователя")
        except BaseException as exc:
            # An acknowledgement may be lost after insertion: retain its reservation.
            try:
                persisted = await self.repository.get_owned(workspace_id, owner_id, analysis_id)
            except PyMongoError:
                raise
            if persisted is not None and not isinstance(exc, asyncio.CancelledError):
                return AnalysisAccepted(analysis_id=analysis_id, status=persisted["status"])
            if persisted is None:
                await asyncio.shield(self.files.release_analysis(workspace_id, file_id, analysis_id))
            raise
        return AnalysisAccepted(analysis_id=analysis_id)

    async def list(self, workspace_id, owner_id, offset, limit):
        await self.require_owner(workspace_id, owner_id)
        items, total = await self.repository.list_owned(workspace_id, owner_id, offset, limit)
        return AnalysisPage(items=[public_analysis(item) for item in items], total=total, offset=offset, limit=limit)

    async def get(self, workspace_id, owner_id, analysis_id):
        await self.require_owner(workspace_id, owner_id)
        document = await self.repository.get_owned(workspace_id, owner_id, analysis_id)
        if document is None:
            raise HTTPException(404, "Ресурс не найден")
        return public_analysis(document)


    async def results(self, workspace_id, owner_id, analysis_id, offset, limit):
        analysis = await self.get(workspace_id, owner_id, analysis_id)
        if analysis.status == "queued":
            raise HTTPException(409, "Анализ ещё не начал обработку")
        rows, total = await self.repository.list_results(analysis_id, offset, limit)
        if analysis.status != "succeeded":
            counts = Counter()
            async for row in self.repository.results.find({"analysis_id": analysis_id}, {"category": 1}):
                counts[row["category"]] += 1
            summary = summarize(counts)
        else:
            summary = analysis.result.summary if analysis.result else None
        return DialogueResultPage(items=[DialogueResult(**{key: row[key] for key in DialogueResult.model_fields if key in row}) for row in rows],
            total=total, offset=offset, limit=limit, summary=summary)


    async def resume(self, workspace_id, owner_id, analysis_id, confirm_uncertain_calls=False):
        await self.require_owner(workspace_id, owner_id)
        job = await self.repository.get_owned(workspace_id, owner_id, analysis_id)
        if job is None:
            raise HTTPException(404, "Ресурс не найден")
        await self.repository.persist_pending(job)
        if job["status"] != "failed":
            raise HTTPException(409, "Продолжить можно только остановленный анализ")
        if not job.get("reservation_released", False):
            raise HTTPException(409, "Очистка задачи ещё не завершена; повторите позже")
        if (job.get("uncertain_calls") or (not job.get("call_tracking") and job.get("provider", "mock") != "mock")) and not confirm_uncertain_calls:
            raise HTTPException(409, "Предыдущий вызов мог быть оплачен без сохранения ответа. Подтвердите возможный повтор")
        try:
            await validate_task_selection(self.settings, job.get("provider", "mock"), job.get("model", "mock-v1"))
        except LLMProviderError as exc:
            raise HTTPException(422, str(exc)) from None
        await self.repository.assign_legacy_slots(owner_id)
        source = await self.files.reserve_analysis(workspace_id, job["file_id"], analysis_id)
        if source is None:
            raise HTTPException(404, "Исходный файл недоступен")
        try:
            await check_file(self.repository.collection.database, source, job.get("question"), job.get("provider", "mock"), job.get("model", "mock-v1"), self.settings)
            for slot in range(self.settings.analysis_max_active_per_user):
                try:
                    if await self.repository.requeue(job, slot):
                        return AnalysisAccepted(analysis_id=analysis_id)
                    raise HTTPException(409, "Анализ уже продолжен другим запросом")
                except DuplicateKeyError:
                    continue
            raise HTTPException(429, "Превышен лимит активных анализов пользователя")
        finally:
            current = await self.repository.get_owned(workspace_id, owner_id, analysis_id)
            if current and current["status"] == "failed":
                await self.files.release_analysis(workspace_id, job["file_id"], analysis_id)
