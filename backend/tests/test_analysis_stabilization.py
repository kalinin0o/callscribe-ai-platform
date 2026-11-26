"""P1 regressions on isolated MongoDB; all inference uses Mock or fake providers."""
import asyncio
from datetime import timedelta
import os
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pymongo.errors import AutoReconnect
from app.modules.analyses.service import AnalysisService
from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.processor import llm_handler
from app.modules.analyses.recovery import reconcile
from app.modules.files.repository import FileRepository
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.service import utc_now
from app.modules.analyses.schemas import LLMDecision
from app.worker import AnalysisWorker
from test_analyses_integration import analyses_app, sign_in

pytestmark = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB opt-in")


def api_parts(fixture):
    http, inspect, workspace, file_id, headers = fixture
    return http, inspect, workspace, file_id, headers, f"/workspaces/{workspace}/analyses"


def test_key_replay_conflict_new_key_and_scope(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    body = {"file_id": file, "question": "Вопрос?"}
    keyed = {**headers, "Idempotency-Key": "synthetic-key"}
    first = http.post(base, json=body, headers=keyed)
    assert first.status_code == 202
    assert http.post(base, json=body, headers=keyed).json() == first.json()
    assert http.post(base, json={**body, "question": "Другой?"}, headers=keyed).status_code == 409
    assert http.post(base, json=body, headers={**headers, "Idempotency-Key": "new-key"}).json()["analysis_id"] != first.json()["analysis_id"]
    other = sign_in(http, "p1-foreign@example.com")
    assert http.post(base, json=body, headers={**other, "Idempotency-Key": "synthetic-key"}).status_code == 404


def test_concurrent_creation_and_atomic_user_limit(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    async def run(db):
        owner = (await db.workspaces.find_one({"_id": ws}))["owner_id"]
        service = AnalysisService(AnalysisRepository(db), WorkspaceRepository(db), FileRepository(db), http.app.state.settings)
        same = await asyncio.gather(*(service.create(ws, owner, file, "Вопрос?", idempotency_key="race-key") for _ in range(8)))
        assert len({x.analysis_id for x in same}) == 1
        async def unique():
            try: return await service.create(ws, owner, file, "Вопрос?", idempotency_key=uuid4().hex)
            except HTTPException as exc: return exc.status_code
        results = await asyncio.gather(*(unique() for _ in range(8)))
        assert results.count(429) == 6  # default 3 active including the first
        assert await db.analyses.count_documents({"status": "queued"}) == 3
        source = await db.files.find_one({"_id": file})
        assert len(source["active_analysis_ids"]) == 3
    inspect(run)


@pytest.mark.parametrize("setting,value", [("analysis_max_dialogues", 1), ("analysis_max_input_bytes", 1), ("analysis_max_dialogue_bytes", 1)])
def test_preflight_limits_before_admission(analyses_app, setting, value):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    setattr(http.app.state.settings, setting, value)
    assert http.post(base, json={"file_id": file, "question": "Вопрос?"}, headers=headers).status_code == 422
    assert inspect(lambda db: db.analyses.count_documents({})) == 0
    assert not inspect(lambda db: db.files.find_one({"_id": file})).get("active_analysis_ids")


def test_preflight_context_no_cloud_calls(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    async def large(db):
        await db.utterances.update_one({"file_id": file}, {"$set": {"text": "т" * 3000}})
    inspect(large)
    http.app.state.settings.ollama_num_ctx = 4096
    with patch("app.modules.analyses.service.validate_task_selection", new=AsyncMock()):
        response = http.post(base, json={"file_id": file, "question": "Вопрос?", "provider": "ollama", "model": "qwen2.5:7b"}, headers=headers)
    assert response.status_code == 422
    assert inspect(lambda db: db.analyses.count_documents({})) == 0


@pytest.mark.parametrize("selection", [{"provider": "mock", "model": "mock-v1"}, {"provider": "openai", "model": "gpt-4.1-mini"}])
def test_partial_resume_skips_confirmed_and_requires_uncertain_consent(analyses_app, selection):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    from pydantic import SecretStr
    http.app.state.settings.openai_api_key = SecretStr("synthetic-test-key")
    identifier = http.post(base, json={"file_id": file, "question": "Вопрос?", **selection}, headers=headers).json()["analysis_id"]
    class Fake:
        handler = "mock-llm"
        prompt_version = "synthetic-prompt-v1"
        def __init__(self): self.calls = []
        async def analyze_dialogue(self, question, dialogue):
            self.calls.append(dialogue.external_id)
            if len(self.calls) == 2: raise RuntimeError("Synthetic interruption")
            return LLMDecision(category="yes", explanation="Synthetic")
    provider = Fake()
    async def fail(db):
        worker = AnalysisWorker(db, http.app.state.settings, handler=lambda db, job, report: llm_handler(db, job, report, provider))
        await worker.consume_one()
    inspect(fail)
    path = base + "/" + identifier
    partial = http.get(path + "/results").json()
    assert partial["total"] == 1 and partial["summary"]["total_dialogues"] == 1
    assert partial["items"][0]["external_id"] == "a"
    assert partial["items"][0]["prompt_version"] == "synthetic-prompt-v1"
    assert http.get(path).json()["uncertain_calls"] is True
    assert http.post(path + "/resume", json={}, headers=headers).status_code == 409
    assert http.post(path + "/resume", json={"confirm_uncertain_calls": True}, headers=headers).status_code == 202
    assert http.post(path + "/resume", json={"confirm_uncertain_calls": True}, headers=headers).status_code == 409
    provider.calls = []
    async def finish(db):
        worker = AnalysisWorker(db, http.app.state.settings, handler=lambda db, job, report: llm_handler(db, job, report, provider))
        await worker.consume_one()
    inspect(finish)
    assert provider.calls == ["b"]  # no second call for the confirmed result
    assert http.get(path).json()["status"] == "succeeded"
    assert http.get(path + "/results").json()["total"] == 2
    assert inspect(lambda db: db.analyses.count_documents({})) == 1


def test_concurrent_resume_and_owner_scoping(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    identifier = http.post(base, json={"file_id": file, "question": "Вопрос?"}, headers=headers).json()["analysis_id"]
    async def run(db):
        await db.analyses.update_one({"_id": identifier}, {"$set": {"status": "failed"}})
        repo = AnalysisRepository(db)
        await repo.release_finished_files()
        owner = (await db.workspaces.find_one({"_id": ws}))["owner_id"]
        service = AnalysisService(repo, WorkspaceRepository(db), FileRepository(db), http.app.state.settings)
        async def resume():
            try: return (await service.resume(ws, owner, identifier)).analysis_id
            except HTTPException as exc: return exc.status_code
        answers = await asyncio.gather(*(resume() for _ in range(6)))
        assert answers.count(identifier) == 1 and answers.count(409) == 5
        assert (await db.files.find_one({"_id": file}))["active_analysis_ids"] == [identifier]
    inspect(run)
    foreign = sign_in(http, "resume-foreign@example.com")
    assert http.post(base + "/" + identifier + "/resume", json={}, headers=foreign).status_code == 404


def test_lost_insert_ack_retains_reservation(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    original = AnalysisRepository.create
    async def lost(self, document):
        await original(self, document)
        raise AutoReconnect("Synthetic lost acknowledgement")
    with patch.object(AnalysisRepository, "create", lost):
        result = http.post(base, json={"file_id": file, "question": "Вопрос?"}, headers={**headers, "Idempotency-Key": "lost-ack"})
    assert result.status_code == 202
    assert inspect(lambda db: db.files.find_one({"_id": file}))["active_analysis_ids"] == [result.json()["analysis_id"]]


def test_reconciliation_import_orphans_and_interrupted_task(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    async def run(db):
        now = utc_now()
        stale = now - timedelta(hours=3)
        importing, orphan, missing = uuid4().hex, uuid4().hex, uuid4().hex
        await db.files.insert_one({"_id": importing, "workspace_id": ws, "status": "importing", "created_at": stale})
        await db.dialogues.insert_one({"_id": uuid4().hex, "file_id": importing, "position": 0})
        await db.workspaces.update_one({"_id": ws}, {"$addToSet": {"file_ids": {"$each": [importing, missing]}}, "$set": {f"file_reservations.{missing}": stale}})
        await db.files.update_one({"_id": file}, {"$addToSet": {"active_analysis_ids": orphan}, "$set": {f"orphan_seen.{orphan}": stale}})
        await reconcile(db, http.app.state.settings)
        await reconcile(db, http.app.state.settings)
        assert (await db.files.find_one({"_id": importing}))["status"] == "failed_import"
        assert await db.dialogues.count_documents({"file_id": importing}) == 0
        assert not (await db.files.find_one({"_id": file}))["active_analysis_ids"]
        assert (await db.workspaces.find_one({"_id": ws}))["file_ids"] == [file]
        assert (await db.files.find_one({"_id": file}))["status"] == "ready"
    inspect(run)
    identifier = http.post(base, json={"file_id": file, "question": "Вопрос?"}, headers=headers).json()["analysis_id"]
    async def expire(db):
        repo = AnalysisRepository(db)
        job = await repo.claim("synthetic", 30, 30)
        await db.analyses.update_one({"_id": identifier}, {"$set": {"lease_until": utc_now() - timedelta(seconds=1), "uncertain_calls": True}})
        await repo.expire_abandoned()
        await repo.release_finished_files()
        assert (await db.analyses.find_one({"_id": identifier}))["status"] == "failed"
        assert not await repo.finish(job, result={"handler": "mock-llm", "dialogues": 2, "messages": 3})
    inspect(expire)
    assert http.get(base + "/" + identifier).json()["uncertain_calls"]


def test_old_results_remain_readable_without_provenance(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    identifier = http.post(base, json={"file_id": file}, headers=headers).json()["analysis_id"]
    async def old(db):
        await db.analyses.update_one({"_id": identifier}, {"$set": {"status": "failed"}})
        await db.analysis_results.insert_one({"analysis_id": identifier, "dialogue_id": "old", "position": 0, "category": "unknown", "explanation": "Legacy"})
    inspect(old)
    page = http.get(base + "/" + identifier + "/results").json()
    assert page["items"][0]["dialogue_id"] == "old"
    assert "external_id" not in page["items"][0]


def test_result_outbox_survives_lost_write_ack_and_never_repeats_confirmed_call(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    identifier = http.post(base, json={"file_id": file, "question": "Вопрос?"}, headers=headers).json()["analysis_id"]
    async def run(db):
        repo = AnalysisRepository(db)
        job = await repo.claim("synthetic", 30, 120)
        from app.modules.analyses.schemas import DialogueResult
        dialogue = await db.dialogues.find_one({"file_id": file, "position": 0})
        answer = DialogueResult(dialogue_id=dialogue["_id"], category="yes", explanation="Synthetic", external_id="a")
        with patch.object(AnalysisRepository, "persist_pending", new=AsyncMock(side_effect=AutoReconnect("lost ack"))):
            with pytest.raises(AutoReconnect): await repo.save_dialogue_result(job, 0, answer)
        assert (await db.analyses.find_one({"_id": identifier}))["pending_result"]["data"]["category"] == "yes"
        await db.analyses.update_one({"_id": identifier}, {"$set": {"status": "failed"}})
        await reconcile(db, http.app.state.settings)
        await reconcile(db, http.app.state.settings)
        assert await db.analysis_results.count_documents({"analysis_id": identifier}) == 1
        assert "pending_result" not in (await db.analyses.find_one({"_id": identifier}))
    inspect(run)
    assert http.get(base + "/" + identifier + "/results").json()["total"] == 1


def test_failed_resume_missing_source_and_csrf(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    identifier = http.post(base, json={"file_id": file, "question": "Вопрос?"}, headers=headers).json()["analysis_id"]
    async def fail(db):
        await db.analyses.update_one({"_id": identifier}, {"$set": {"status": "failed"}})
        await AnalysisRepository(db).release_finished_files()
    inspect(fail)
    route = base + "/" + identifier + "/resume"
    assert http.post(route, json={}, headers={**headers, "X-CSRF-Token": "wrong"}).status_code == 403
    assert http.delete(f"/workspaces/{ws}/files/{file}", headers=headers).status_code == 204
    assert http.post(route, json={}, headers=headers).status_code == 404


def test_legacy_active_jobs_consume_admission_slots(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    async def legacy(db):
        owner = (await db.workspaces.find_one({"_id": ws}))["owner_id"]
        for _ in range(3):
            await db.analyses.insert_one({"_id": uuid4().hex, "workspace_id": ws, "owner_id": owner, "file_id": file,
                "status": "queued", "created_at": utc_now()})
    inspect(legacy)
    assert http.post(base, json={"file_id": file}, headers=headers).status_code == 429
    assert inspect(lambda db: db.analyses.count_documents({"active_slot": {"$exists": True}})) == 3


def test_concurrent_key_parameter_conflict_and_terminal_replay(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    async def run(db):
        owner = (await db.workspaces.find_one({"_id": ws}))["owner_id"]
        service = AnalysisService(AnalysisRepository(db), WorkspaceRepository(db), FileRepository(db), http.app.state.settings)
        async def submit(question):
            try: return (await service.create(ws, owner, file, question, idempotency_key="conflicting-key")).analysis_id
            except HTTPException as exc: return exc.status_code
        results = await asyncio.gather(submit("First?"), submit("Second?"))
        assert results.count(409) == 1
        await AnalysisWorker(db, http.app.state.settings).consume_one()
        job = await db.analyses.find_one({"idempotency_key": "conflicting-key"})
        assert job["status"] == "succeeded"
        return job["question"], job["_id"]
    question, identifier = inspect(run)
    replay = http.post(base, json={"file_id": file, "question": question}, headers={**headers, "Idempotency-Key": "conflicting-key"})
    assert replay.status_code == 202 and replay.json() == {"analysis_id": identifier, "status": "succeeded"}


def test_import_recovery_filesystem_failure_is_retryable(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    async def run(db):
        identifier = uuid4().hex
        await db.files.insert_one({"_id": identifier, "workspace_id": ws, "status": "importing", "created_at": utc_now() - timedelta(hours=3)})
        await db.workspaces.update_one({"_id": ws}, {"$addToSet": {"file_ids": identifier}})
        with patch("app.modules.analyses.recovery.run_io", new=AsyncMock(side_effect=PermissionError("Synthetic locked file"))):
            await reconcile(db, http.app.state.settings)
        assert (await db.files.find_one({"_id": identifier}))["status"] == "failed_import"
        assert identifier in (await db.workspaces.find_one({"_id": ws}))["file_ids"]
        await reconcile(db, http.app.state.settings)
        assert identifier not in (await db.workspaces.find_one({"_id": ws}))["file_ids"]
    inspect(run)


def test_delayed_resume_cannot_resume_a_newer_failed_attempt(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    identifier = http.post(base, json={"file_id": file}, headers=headers).json()["analysis_id"]
    async def run(db):
        repo = AnalysisRepository(db)
        await db.analyses.update_one({"_id": identifier}, {"$set": {"status": "failed", "reservation_released": True}})
        old = await db.analyses.find_one({"_id": identifier})
        assert await repo.requeue(old, 0)
        await db.analyses.update_one({"_id": identifier}, {"$set": {"status": "failed", "reservation_released": True, "uncertain_calls": True}})
        assert not await repo.requeue(old, 0)
        current = await db.analyses.find_one({"_id": identifier})
        assert current["status"] == "failed" and current["resume_count"] == 1 and current["uncertain_calls"]
    inspect(run)


def test_import_publish_lost_ack_preserves_ready_file(analyses_app):
    http, inspect, ws, file, headers, base = api_parts(analyses_app)
    from excel_helpers import xlsx
    original = FileRepository.publish
    async def lost(self, identifier, data):
        await original(self, identifier, data)
        raise AutoReconnect("Synthetic publish acknowledgement lost")
    with patch.object(FileRepository, "publish", lost):
        response = http.post(f"/workspaces/{ws}/files", files={"file": ("ack.xlsx", xlsx([["УТ", "Диалог"], ["a", "Synthetic"]]))}, headers=headers)
    assert response.status_code == 201
    identifier = response.json()["id"]
    assert http.get(f"/workspaces/{ws}/files/{identifier}/download").status_code == 200
    assert inspect(lambda db: db.dialogues.count_documents({"file_id": identifier})) == 1
