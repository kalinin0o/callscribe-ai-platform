import asyncio
from datetime import timedelta
import os
from unittest.mock import AsyncMock, patch

import pytest
from app.modules.analyses.repository import AnalysisRepository
from app.modules.files.repository import FileRepository
from app.modules.workspaces.service import utc_now
from app.worker import AnalysisWorker
from excel_helpers import xlsx

pytestmark = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB integration is opt-in")
HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}
RESULT = {"handler": "local-test", "dialogues": 2, "messages": 3}


def sign_in(http, email):
    http.cookies.clear()
    data = {"email": email, "password": "Synthetic-password-42"}
    assert http.post("/auth/register", json=data, headers=HEADERS).status_code == 201
    response = http.post("/auth/login", json=data, headers=HEADERS)
    assert response.status_code == 200
    return {**HEADERS, "X-CSRF-Token": response.json()["csrf_token"]}


@pytest.fixture
def analyses_app(mongo_app):
    http, inspect = mongo_app
    headers = sign_in(http, "analysis-owner@example.com")
    workspace = http.post("/workspaces", json={"name": "Analyses"}, headers=headers).json()["id"]
    source = xlsx([["УТ клиента", "Реплика", "Роль"], ["a", "First", "Operator"],
                    ["b", "Other", "Client"], ["a", "Second", "Client"]])
    response = http.post(f"/workspaces/{workspace}/files", files={"file": ("synthetic.xlsx", source)}, headers=headers)
    assert response.status_code == 201
    return http, inspect, workspace, response.json()["id"], headers


def enqueue(http, workspace, file_id, headers):
    response = http.post(f"/workspaces/{workspace}/analyses", json={"file_id": file_id}, headers=headers)
    assert response.status_code == 202
    return response.json()["analysis_id"]


def test_api_queued_to_success_history_and_file_reservation(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    identifier = enqueue(http, workspace, file_id, headers)
    base = f"/workspaces/{workspace}/analyses"
    queued = http.get(base + "/" + identifier).json()
    assert queued["status"] == "queued" and queued["progress"] == 0
    assert queued["started_at"] is None and queued["finished_at"] is None and queued["error"] is None
    assert not {"owner_id", "claim_token", "worker_id", "lease_until", "_id"}.intersection(queued)
    assert http.get(base).json()["total"] == 1
    assert http.delete(f"/workspaces/{workspace}/files/{file_id}", headers=headers).status_code == 409
    async def run(db):
        worker = AnalysisWorker(db, http.app.state.settings)
        assert await worker.consume_one() is True
        assert await worker.consume_one() is False
    inspect(run)
    done = http.get(base + "/" + identifier).json()
    assert done["status"] == "succeeded" and done["progress"] == 100
    assert done["created_at"] <= done["started_at"] <= done["finished_at"]
    assert done["result"] == RESULT and done["error"] is None
    assert http.delete(f"/workspaces/{workspace}/files/{file_id}", headers=headers).status_code == 204
    assert http.get(base + "/" + identifier).json() == done


def test_access_isolation_and_missing_resources(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    identifier = enqueue(http, workspace, file_id, headers)
    base = f"/workspaces/{workspace}/analyses"
    second = http.post("/workspaces", json={"name": "Second"}, headers=headers).json()["id"]
    assert http.post(f"/workspaces/{second}/analyses", json={"file_id": file_id}, headers=headers).status_code == 404
    assert http.get(f"/workspaces/{second}/analyses/{identifier}").status_code == 404
    assert http.get(base + "/missing").status_code == 404
    assert http.post(base, json={"file_id": "missing"}, headers=headers).status_code == 404
    foreign = sign_in(http, "analysis-other@example.com")
    assert http.get(base).status_code == 404
    assert http.get(base + "/" + identifier).status_code == 404
    assert http.post(base, json={"file_id": file_id}, headers=foreign).status_code == 404
    http.cookies.clear()
    assert http.get(base).status_code == 401
    assert http.get(base + "/" + identifier).status_code == 401
    assert http.post(base, json={"file_id": file_id}, headers=HEADERS).status_code == 401
    assert inspect(lambda db: db.analyses.count_documents({})) == 1


@pytest.mark.parametrize("changes", [{"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": ""},
    {"X-CSRF-Protection": ""}, {"Origin": "https://attacker.example"}])
def test_csrf_protects_analysis_creation(analyses_app, changes):
    http, inspect, workspace, file_id, headers = analyses_app
    response = http.post(f"/workspaces/{workspace}/analyses", json={"file_id": file_id}, headers={**headers, **changes})
    assert response.status_code == 403
    assert inspect(lambda db: db.analyses.count_documents({})) == 0


def test_atomic_claim_two_workers_and_fenced_progress(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    identifier = enqueue(http, workspace, file_id, headers)
    async def race(db):
        first, second = AnalysisRepository(db), AnalysisRepository(db)
        results = await asyncio.gather(first.claim("first", 30, 120), second.claim("second", 30, 120))
        winners = [item for item in results if item is not None]
        assert len(winners) == 1 and winners[0]["_id"] == identifier
        job = winners[0]
        assert job["status"] == "running" and job["started_at"] is not None
        assert await first.progress(job, 40)
        assert not await first.progress(job, 20)
        assert not await first.progress({**job, "claim_token": "wrong"}, 50)
        with pytest.raises(ValueError):
            await first.progress(job, 100)
        assert await first.heartbeat(job, 30)
        assert not await first.finish({**job, "claim_token": "wrong"}, result=RESULT)
        assert await first.finish(job, result=RESULT)
        assert not await second.finish(job, error="late error")
        await first.release_finished_files()
    inspect(race)
    done = http.get(f"/workspaces/{workspace}/analyses/{identifier}").json()
    assert done["status"] == "succeeded" and done["progress"] == 100


def test_parallel_analyses_independent_success_and_error(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    first = enqueue(http, workspace, file_id, headers)
    second = enqueue(http, workspace, file_id, headers)
    async def run(db):
        async def handler(database, job, report):
            await report(25)
            if job["_id"] == first:
                raise RuntimeError("Synthetic private text")
            await report(75)
            return RESULT
        workers = [AnalysisWorker(db, http.app.state.settings, handler) for _ in range(2)]
        assert await asyncio.gather(*(worker.consume_one() for worker in workers)) == [True, True]
    inspect(run)
    base = f"/workspaces/{workspace}/analyses/"
    failed, succeeded = http.get(base + first).json(), http.get(base + second).json()
    assert failed["status"] == "failed" and failed["progress"] == 25 and failed["finished_at"]
    assert "private" not in failed["error"]
    assert succeeded["status"] == "succeeded" and succeeded["progress"] == 100 and succeeded["result"] == RESULT
    stored = inspect(lambda db: db.files.find_one({"_id": file_id}))
    assert stored["active_analysis_ids"] == []


def test_restart_expires_old_lease_and_processes_queued_task(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    abandoned = enqueue(http, workspace, file_id, headers)
    async def restart(db):
        old = AnalysisRepository(db)
        job = await old.claim("old-worker", 30, 120)
        await old.progress(job, 30)
        await db.analyses.update_one({"_id": abandoned}, {"$set": {"lease_until": utc_now() - timedelta(seconds=1)}})
        new_worker = AnalysisWorker(db, http.app.state.settings)
        assert await new_worker.consume_one() is False
        assert not await old.heartbeat(job, 30)
        assert not await old.finish(job, result=RESULT)
    inspect(restart)
    base = f"/workspaces/{workspace}/analyses/"
    failed = http.get(base + abandoned).json()
    assert failed["status"] == "failed" and failed["progress"] == 30 and failed["finished_at"]
    queued = enqueue(http, workspace, file_id, headers)
    async def process(db):
        assert await AnalysisWorker(db, http.app.state.settings).consume_one()
    inspect(process)
    assert http.get(base + queued).json()["status"] == "succeeded"


def test_database_timeout_and_cleanup_recovery(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    identifier = enqueue(http, workspace, file_id, headers)
    async def run(db):
        config = http.app.state.settings.model_copy(update={"analysis_timeout_seconds": 0.05, "worker_heartbeat_seconds": 0.01})
        async def handler(database, job, report):
            await report(10)
            await asyncio.Event().wait()
        instance = AnalysisWorker(db, config, handler)
        job = await instance.repository.claim(instance.worker_id, 30, 0.05)
        await instance.execute(job)
        # Simulate restart between terminal status and release of the file reservation.
        await AnalysisWorker(db, config).repository.release_finished_files()
    inspect(run)
    done = http.get(f"/workspaces/{workspace}/analyses/{identifier}").json()
    assert done["status"] == "failed" and done["progress"] == 10
    assert done["error"] == "Превышено время выполнения анализа"
    assert http.delete(f"/workspaces/{workspace}/files/{file_id}", headers=headers).status_code == 204


def test_failed_creation_releases_file_reservation(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    with patch.object(AnalysisRepository, "create", new=AsyncMock(side_effect=RuntimeError("Synthetic insert failure"))):
        with pytest.raises(RuntimeError):
            http.post(f"/workspaces/{workspace}/analyses", json={"file_id": file_id}, headers=headers)
    assert inspect(lambda db: db.analyses.count_documents({})) == 0
    assert inspect(lambda db: db.files.find_one({"_id": file_id}))["active_analysis_ids"] == []


def test_delete_and_reservation_cannot_both_win(analyses_app):
    http, inspect, workspace, file_id, headers = analyses_app
    async def race(db):
        repo = FileRepository(db)
        reserved, deleted = await asyncio.gather(repo.reserve_analysis(workspace, file_id, "synthetic-reservation"), repo.mark_deleting(file_id))
        assert (reserved is not None) != deleted
    inspect(race)


def test_expired_deadline_and_stale_token_cannot_write_success(analyses_app):
    http,inspect,workspace,file_id,headers=analyses_app
    identifier=enqueue(http,workspace,file_id,headers)
    async def run(db):
        repo=AnalysisRepository(db)
        job=await repo.claim('owner',30,120)
        await db.analyses.update_one({'_id':identifier},{'$set':{'deadline_at':utc_now()-timedelta(seconds=1)}})
        assert not await repo.finish(job,result=RESULT)
        assert not await repo.finish_expired({**job,'claim_token':'different-worker'})
        assert (await db.analyses.find_one({'_id':identifier}))['status']=='running'
        assert await repo.finish_expired(job)
        assert not await repo.finish_expired(job)
        assert not await repo.finish(job,result=RESULT)
        await repo.release_finished_files()
    inspect(run)
    done=http.get(f'/workspaces/{workspace}/analyses/{identifier}').json()
    assert done['status']=='failed' and done['progress']<100 and done['result'] is None
    assert done['error']=='Превышено время выполнения анализа'
    assert http.delete(f'/workspaces/{workspace}/files/{file_id}',headers=headers).status_code==204


def test_worker_settles_deadline_race_after_handler_completion(analyses_app):
    http,inspect,workspace,file_id,headers=analyses_app
    identifier=enqueue(http,workspace,file_id,headers)
    calls=[]
    async def handler(db,job,report):
        calls.append(job['_id'])
        await report(10)
        await db.analyses.update_one({'_id':job['_id']},{'$set':{'deadline_at':utc_now()-timedelta(seconds=1)}})
        return RESULT
    async def run(db):
        instance=AnalysisWorker(db,http.app.state.settings,handler)
        assert await instance.consume_one()
        assert not await instance.consume_one()
    inspect(run)
    done=http.get(f'/workspaces/{workspace}/analyses/{identifier}').json()
    assert calls==[identifier] and done['status']=='failed' and done['result'] is None and done['progress']==10
    assert done['error']=='Превышено время выполнения анализа'
    assert http.delete(f'/workspaces/{workspace}/files/{file_id}',headers=headers).status_code==204


def test_expired_lease_cannot_use_deadline_failure_write(analyses_app):
    http,inspect,workspace,file_id,headers=analyses_app
    identifier=enqueue(http,workspace,file_id,headers)
    async def run(db):
        repo=AnalysisRepository(db);job=await repo.claim('old',30,120)
        past=utc_now()-timedelta(seconds=1)
        await db.analyses.update_one({'_id':identifier},{'$set':{'deadline_at':past,'lease_until':past}})
        assert not await repo.finish_expired(job)
        assert not await repo.finish(job,result=RESULT)
        await repo.expire_abandoned();await repo.release_finished_files()
        assert (await db.analyses.find_one({'_id':identifier}))['status']=='failed'
    inspect(run)
    assert http.delete(f'/workspaces/{workspace}/files/{file_id}',headers=headers).status_code==204


def test_finish_checks_mongo_clock_even_if_worker_clock_is_behind(analyses_app):
    http,inspect,workspace,file_id,headers=analyses_app
    identifier=enqueue(http,workspace,file_id,headers)
    async def run(db):
        repo=AnalysisRepository(db);job=await repo.claim('owner',30,120)
        await db.analyses.update_one({'_id':identifier},{'$set':{'deadline_at':utc_now()-timedelta(seconds=1)}})
        with patch('app.modules.analyses.repository.utc_now',return_value=utc_now()-timedelta(days=1)):
            assert not await repo.finish(job,result=RESULT)
            assert await repo.finish_expired(job)
        saved=await db.analyses.find_one({'_id':identifier})
        assert saved['status']=='failed' and saved['finished_at']>=saved['started_at']
        await repo.release_finished_files()
    inspect(run)
