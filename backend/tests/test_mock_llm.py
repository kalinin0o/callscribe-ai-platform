import asyncio
from collections import Counter
from uuid import uuid4
import os

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pymongo import AsyncMongoClient

from app.config import Settings
from app.infrastructure.llm import MockLLMProvider
from app.main import create_app
from app.modules.analyses.aggregation import summarize
from app.modules.analyses.processor import mock_llm_handler
from app.modules.analyses.schemas import DialogueResult, LLMDecision
from app.modules.files.dialogue_models import Dialogue, Message
from app.modules.workspaces.service import utc_now
from app.worker import AnalysisWorker
from excel_helpers import xlsx


@pytest.mark.parametrize("text,category", [("Да, вопрос решён.", "yes"), ("YES", "yes"),
    ("Нет, не решён.", "no"), ("NO", "no"), ("Неизвестно", "unknown"), ("Да и нет", "unknown"), ("Интернет работает", "unknown")])
def test_mock_provider_returns_valid_structured_decision(text, category):
    decision = asyncio.run(MockLLMProvider().analyze_dialogue("Вопрос решён?", Dialogue(
        external_id="synthetic", messages=[Message(role="Client", text=text)])))
    assert decision.category == category and 1 <= len(decision.explanation) <= 500


def test_python_summary_and_empty_input():
    summary = summarize(Counter({"yes": 2, "no": 1, "unknown": 1}))
    assert summary.total_dialogues == 4
    assert summary.counts == {"yes": 2, "no": 1, "unknown": 1}
    assert summary.percentages == {"yes": 50.0, "no": 25.0, "unknown": 25.0}
    empty = summarize({})
    assert empty.total_dialogues == 0 and set(empty.percentages.values()) == {0.0}


@pytest.mark.parametrize("data", [{"category": "other", "explanation": "text"},
    {"category": "yes", "explanation": ""}, {"category": "no", "explanation": "x" * 501}])
def test_invalid_structured_outputs_are_rejected(data):
    with pytest.raises(ValidationError):
        LLMDecision.model_validate(data)


integration = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB integration is opt-in")
HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}


@pytest.fixture
def mock_app(tmp_path):
    # Do not drop databases/collections: clean only documents in this isolated test namespace.
    name = "callscribe_mock_test_" + uuid4().hex
    config = Settings(mongodb_database=name, storage_root=tmp_path / "storage")
    async def action(function):
        async with AsyncMongoClient(config.mongodb_uri.get_secret_value(), tz_aware=True) as client:
            return await function(client[name])
    try:
        with TestClient(create_app(config)) as http:
            account = {"email": "mock-owner@example.com", "password": "Synthetic-password-42"}
            assert http.post("/auth/register", json=account, headers=HEADERS).status_code == 201
            login = http.post("/auth/login", json=account, headers=HEADERS).json()
            headers = {**HEADERS, "X-CSRF-Token": login["csrf_token"]}
            workspace = http.post("/workspaces", json={"name": "Mock pipeline"}, headers=headers).json()["id"]
            source = xlsx([["УТ", "Диалог"], ["a", "Да, вопрос решён."], ["b", "Нет, не решён."], ["c", "Неизвестно"]])
            uploaded = http.post(f"/workspaces/{workspace}/files", files={"file": ("synthetic.xlsx", source)}, headers=headers)
            assert uploaded.status_code == 201
            yield http, lambda function: asyncio.run(action(function)), workspace, uploaded.json()["id"], headers
    finally:
        async def cleanup(database):
            assert database.name == name and name.startswith("callscribe_mock_test_")
            for collection in ("users", "sessions", "workspaces", "files", "dialogues", "utterances", "analyses", "analysis_results"):
                await database[collection].delete_many({})
        asyncio.run(action(cleanup))


def create(mock_app, question="Вопрос решён?"):
    http, _, workspace, file_id, headers = mock_app
    body = {"file_id": file_id}
    if question is not None:
        body["question"] = question
    response = http.post(f"/workspaces/{workspace}/analyses", json=body, headers=headers)
    assert response.status_code == 202
    return f'/workspaces/{workspace}/analyses/{response.json()["analysis_id"]}'


@integration
def test_end_to_end_question_results_summary_and_authorization(mock_app):
    http, inspect, workspace, file_id, headers = mock_app
    path = create(mock_app, "  Вопрос решён?  ")
    assert http.get(path).json()["question"] == "Вопрос решён?"
    assert http.get(path + "/results").status_code == 409
    async def run(database):
        assert await AnalysisWorker(database, http.app.state.settings).consume_one()
    inspect(run)
    done = http.get(path).json()
    assert done["status"] == "succeeded" and done["progress"] == 100
    assert done["result"]["handler"] == "mock-llm"
    assert done["result"]["summary"] == {"total_dialogues": 3, "counts": {"yes": 1, "no": 1, "unknown": 1},
        "percentages": {"yes": 33.33, "no": 33.33, "unknown": 33.33}}
    page = http.get(path + "/results").json()
    assert page["total"] == 3 and page["summary"] == done["result"]["summary"]
    assert [row["category"] for row in page["items"]] == ["yes", "no", "unknown"]
    assert all(set(row) == {"dialogue_id", "external_id", "prompt_version", "category", "explanation", "provider", "model"} for row in page["items"])
    assert len({row["dialogue_id"] for row in page["items"]}) == 3
    stored = inspect(lambda db: db.analysis_results.count_documents({"analysis_id": done["analysis_id"]}))
    assert stored == 3
    assert http.get(path + "/results?offset=1&limit=1").json()["items"][0]["category"] == "no"
    assert http.get(path + "/results?limit=101").status_code == 422
    assert http.get(f"/workspaces/{workspace}/analyses").json()["items"][0]["question"] == "Вопрос решён?"
    assert http.delete(f"/workspaces/{workspace}/files/{file_id}", headers=headers).status_code == 204
    assert http.get(path + "/results").json() == page
    foreign = {"email": "mock-other@example.com", "password": "Synthetic-password-42"}
    http.cookies.clear()
    http.post("/auth/register", json=foreign, headers=HEADERS)
    http.post("/auth/login", json=foreign, headers=HEADERS)
    assert http.get(path + "/results").status_code == 404
    http.cookies.clear()
    assert http.get(path + "/results").status_code == 401


@integration
def test_question_validation_csrf_and_legacy_history(mock_app):
    http, inspect, workspace, file_id, headers = mock_app
    base = f"/workspaces/{workspace}/analyses"
    for question in ("", "   ", "x" * 2001, 123):
        assert http.post(base, json={"file_id": file_id, "question": question}, headers=headers).status_code == 422
    assert http.post(base, json={"file_id": file_id, "question": "Question?"}, headers={**headers, "X-CSRF-Token": "wrong"}).status_code == 403
    path = create(mock_app, question=None)
    async def run(database):
        assert await AnalysisWorker(database, http.app.state.settings).consume_one()
    inspect(run)
    old = http.get(path).json()
    assert "question" not in old
    assert old["result"] == {"handler": "local-test", "dialogues": 3, "messages": 3}
    assert http.get(path + "/results").json()["items"] == []
    assert http.get(path + "/results").json()["summary"] is None


@integration
def test_provider_receives_question_and_normalized_dialogues(mock_app):
    http, inspect, _, _, _ = mock_app
    path = create(mock_app)
    calls = []
    class Provider:
        async def analyze_dialogue(self, question, dialogue):
            calls.append((question, dialogue))
            return LLMDecision(category="unknown", explanation="Synthetic decision")
    async def handler(database, job, report):
        return await mock_llm_handler(database, job, report, Provider())
    async def run(database):
        assert await AnalysisWorker(database, http.app.state.settings, handler).consume_one()
    inspect(run)
    assert len(calls) == 3 and all(question == "Вопрос решён?" for question, _ in calls)
    assert [dialogue.external_id for _, dialogue in calls] == ["a", "b", "c"]
    assert calls[0][1].messages[0].text == "Да, вопрос решён."
    assert http.get(path).json()["result"]["summary"]["counts"] == {"yes": 0, "no": 0, "unknown": 3}


@integration
def test_partial_results_are_exposed_after_provider_failure(mock_app):
    http, inspect, _, _, _ = mock_app
    path = create(mock_app)
    class Provider:
        async def analyze_dialogue(self, question, dialogue):
            if dialogue.external_id == "b":
                raise RuntimeError("Sensitive synthetic content")
            return LLMDecision(category="yes", explanation="Synthetic decision")
    async def handler(database, job, report):
        return await mock_llm_handler(database, job, report, Provider())
    async def run(database):
        assert await AnalysisWorker(database, http.app.state.settings, handler).consume_one()
    inspect(run)
    failed = http.get(path).json()
    assert failed["status"] == "failed" and failed["result"] is None
    assert "Sensitive" not in failed["error"]
    assert inspect(lambda db: db.analysis_results.count_documents({})) == 1
    assert http.get(path + "/results").status_code == 200


@integration
def test_result_upsert_is_unique_and_expired_attempt_cannot_write(mock_app):
    http, inspect, _, _, _ = mock_app
    path = create(mock_app)
    async def run(database):
        worker = AnalysisWorker(database, http.app.state.settings)
        repo = worker.repository
        job = await repo.claim("synthetic-worker", 30, 120)
        dialogue = await database.dialogues.find_one({"file_id": job["file_id"]})
        result = DialogueResult(dialogue_id=dialogue["_id"], category="yes", explanation="First")
        await repo.save_dialogue_result(job, dialogue["position"], result)
        await repo.save_dialogue_result(job, dialogue["position"], result.model_copy(update={"category": "no"}))
        assert await database.analysis_results.count_documents({}) == 1
        assert (await database.analysis_results.find_one({}))["category"] == "yes"
        await database.analyses.update_one({"_id": job["_id"]}, {"$set": {"lease_until": utc_now()}})
        with pytest.raises(ValueError):
            await repo.save_dialogue_result(job, dialogue["position"], result)
        await repo.expire_abandoned()
        await repo.release_finished_files()
    inspect(run)
    assert http.get(path).json()["status"] == "failed"
    assert http.get(path + "/results").status_code == 200
