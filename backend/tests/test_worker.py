import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.config import Settings
from app.modules.analyses.repository import AnalysisRepository
from app.worker import AnalysisWorker

RESULT = {"handler": "local-test", "dialogues": 2, "messages": 3}


def worker(handler, timeout=1):
    config = Settings(_env_file=None, worker_lease_seconds=1, worker_heartbeat_seconds=0.01, analysis_timeout_seconds=timeout)
    instance = AnalysisWorker(SimpleNamespace(analyses=None, files=None, analysis_results=None), config, handler)
    instance.repository = AsyncMock(spec=AnalysisRepository)
    instance.repository.progress.return_value = True
    instance.repository.heartbeat.return_value = True
    instance.repository.finish.return_value = True
    instance.repository.finish_expired.return_value = False
    job = {"_id": "synthetic", "progress": 0, "claim_token": "claim", "deadline_at": datetime.now(UTC) + timedelta(seconds=1)}
    return instance, job


def test_worker_success_progress_and_completion():
    async def handler(db, job, report):
        await report(10); await report(80)
        return RESULT
    instance, job = worker(handler)
    asyncio.run(instance.execute(job))
    assert [call.args[1] for call in instance.repository.progress.await_args_list] == [10, 80]
    instance.repository.finish.assert_awaited_once_with(job, result=RESULT)


def test_worker_sanitizes_handler_errors():
    async def handler(db, job, report):
        await report(30)
        raise RuntimeError("Sensitive synthetic dialogue text must never be exposed")
    instance, job = worker(handler)
    asyncio.run(instance.execute(job))
    instance.repository.finish.assert_awaited_once_with(job, error="Ошибка выполнения тестового обработчика")


def test_worker_timeout_cancels_handler():
    cancelled = []
    async def handler(db, job, report):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
    instance, job = worker(handler, timeout=0.05)
    asyncio.run(instance.execute(job))
    instance.repository.finish.assert_awaited_once_with(job, error="Превышено время выполнения анализа")
    assert cancelled == [True]
    assert instance.repository.heartbeat.await_count > 0


@pytest.mark.parametrize("bad", [-1, 100, True, 1.5, "20", 5])
def test_invalid_or_backwards_progress_fails_task(bad):
    async def handler(db, job, report):
        await report(10)
        await report(bad)
        return RESULT
    instance, job = worker(handler)
    asyncio.run(instance.execute(job))
    assert instance.repository.progress.await_count == 1
    instance.repository.finish.assert_awaited_once_with(job, error="Ошибка выполнения тестового обработчика")


def test_lost_lease_cancels_handler_without_terminal_write():
    cancelled = []
    async def handler(db, job, report):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
    instance, job = worker(handler)
    instance.repository.heartbeat.return_value = False
    asyncio.run(instance.execute(job))
    assert cancelled == [True]
    instance.repository.finish.assert_not_awaited()


def test_shutdown_records_failure_and_cancels_handler():
    async def scenario():
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def handler(db, job, report):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        instance, job = worker(handler)
        task = asyncio.create_task(instance.execute(job))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()
        instance.repository.finish.assert_awaited_once_with(job, error="Worker остановлен до завершения анализа")
    asyncio.run(scenario())


def test_deadline_rejected_heartbeat_settles_timeout_and_cancels_handler():
    cancelled=[]
    async def handler(db,job,report):
        try:await asyncio.Event().wait()
        finally:cancelled.append(True)
    instance,job=worker(handler)
    instance.repository.heartbeat.return_value=False
    instance.repository.finish_expired.return_value=True
    asyncio.run(instance.execute(job))
    instance.repository.finish_expired.assert_awaited_once_with(job)
    instance.repository.finish.assert_not_awaited()
    assert cancelled==[True]


def test_absolute_deadline_expired_before_handler_does_not_start_work():
    handler=AsyncMock(return_value=RESULT)
    instance,job=worker(handler)
    job['deadline_at']=datetime.now(UTC)-timedelta(seconds=1)
    asyncio.run(instance.execute(job))
    handler.assert_not_awaited()
    instance.repository.finish.assert_awaited_once_with(job,error='Превышено время выполнения анализа')


def test_rejected_success_attempts_only_fenced_expiry_not_handler_retry():
    handler=AsyncMock(return_value=RESULT)
    instance,job=worker(handler)
    instance.repository.finish.return_value=False
    asyncio.run(instance.execute(job))
    handler.assert_awaited_once()
    instance.repository.finish_expired.assert_awaited_once_with(job)
