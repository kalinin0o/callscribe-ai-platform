"""Synthetic SDK responses only. No external LLM requests."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from fastapi import HTTPException
from google.genai import errors, types
from pydantic import SecretStr

from app.config import Settings
from app.infrastructure.gemini_provider import GeminiProvider
from app.infrastructure.llm import LLMProviderError, MockLLMProvider, ProviderDecision
from app.infrastructure.llm_registry import create_provider, model_catalog, validate_selection
from app.infrastructure.openai_provider import OpenAIProvider
from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.service import AnalysisService
from app.modules.files.dialogue_models import Dialogue, Message
from app.worker import AnalysisWorker
from test_mock_llm import integration, mock_app


@pytest.fixture(autouse=True)
def no_external_http(monkeypatch):
    monkeypatch.setattr("app.infrastructure.llm_registry.discover_ollama",
        AsyncMock(return_value={"id": "ollama", "models": [], "reason": "Ollama недоступна в этом тесте"}))
    import httpx
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request",
        AsyncMock(side_effect=AssertionError("External HTTP forbidden")))
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request",
        AsyncMock(side_effect=AssertionError("External HTTP forbidden")))


def settings(**kwargs):
    return Settings(_env_file=None, openai_api_key=SecretStr("synthetic-openai"),
        gemini_api_key=SecretStr("synthetic-gemini"), **kwargs)


@pytest.mark.parametrize("provider,model,kind", [("mock", "mock-v1", MockLLMProvider),
    ("openai", "gpt-4.1", OpenAIProvider), ("gemini", "gemini-2.5-flash-lite", GeminiProvider)])
def test_explicit_factory_ignores_global_switch(provider, model, kind):
    with patch("app.infrastructure.openai_provider.AsyncOpenAI", return_value=AsyncMock()), \
         patch("app.infrastructure.gemini_provider.genai.Client", return_value=AsyncMock()):
        result = create_provider(settings(llm_provider_mock=provider != "mock"), provider, model)
    assert isinstance(result, kind)
    if provider != "mock":
        assert result.model == model


@pytest.mark.parametrize("provider,model", [("other", "mock-v1"), ("mock", "gpt-4.1"),
    ("openai", "gemini-2.5-flash"), ("gemini", "../anything"), ("openai", "unlisted")])
def test_unknown_selection(provider, model):
    with pytest.raises(LLMProviderError, match="сочетание"):
        validate_selection(settings(), provider, model)


@pytest.mark.parametrize("provider,model,key", [("openai", "gpt-4.1-mini", "openai_api_key"),
    ("gemini", "gemini-2.5-flash", "gemini_api_key")])
def test_missing_key_rejected_without_fallback(provider, model, key):
    config = settings().model_copy(update={key: None})
    with pytest.raises(LLMProviderError, match="не настроен"):
        create_provider(config, provider, model)
    option = next(item for item in model_catalog(config)["providers"] if item["id"] == provider)["models"][0]
    assert option["configured"] is False and option["reason"] and option["availability"] == "not_checked"


def test_alias_priority_warning_and_no_secret_leak(monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-standard")
    monkeypatch.setenv("GEMENI_API_KEY", "synthetic-legacy")
    config = Settings(_env_file=None)
    assert config.gemini_api_key.get_secret_value() == "synthetic-standard"
    monkeypatch.delenv("GEMINI_API_KEY")
    assert Settings(_env_file=None).gemini_api_key.get_secret_value() == "synthetic-legacy"
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert Settings(_env_file=None).gemini_api_key.get_secret_value() == "synthetic-legacy"
    assert "GEMENI_API_KEY" in caplog.text
    assert "synthetic-standard" not in caplog.text and "synthetic-legacy" not in caplog.text


def gemini_response(text='{"category":"yes","explanation":"Есть явное подтверждение."}', reason="STOP"):
    return types.GenerateContentResponse(model_version="synthetic-gemini-returned",
        candidates=[types.Candidate(finish_reason=reason,
            content=types.Content(parts=[types.Part(text=text)]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=10,
            candidates_token_count=6, thoughts_token_count=2, total_token_count=18))


def invoke_gemini(response=None, error=None, timeout=1):
    client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(
        generate_content=AsyncMock(return_value=response or gemini_response(), side_effect=error))))
    provider = GeminiProvider(settings(llm_timeout_seconds=timeout), model="gemini-2.5-flash", client=client)
    dialogue = Dialogue(external_id="synthetic-private-id", metadata={"secret": "excluded"}, messages=[
        Message(role="Operator", text="Первое предложение"), Message(role="Client", text="Второй ответ")])
    return provider, client, dialogue


def test_gemini_structured_order_usage_no_retry():
    provider, client, dialogue = invoke_gemini()
    decision = asyncio.run(provider.analyze_dialogue("Есть предложение?", dialogue))
    assert decision.category == "yes" and decision.model == "synthetic-gemini-returned"
    assert decision.usage.model_dump() == {"input_tokens": 10, "output_tokens": 8, "total_tokens": 18}
    call = client.aio.models.generate_content.call_args.kwargs
    assert call["model"] == "gemini-2.5-flash"
    assert json.loads(call["contents"])["messages"] == [
        {"role": "Operator", "text": "Первое предложение"}, {"role": "Client", "text": "Второй ответ"}]
    assert "synthetic-private-id" not in call["contents"] and "excluded" not in call["contents"]
    from app.modules.analyses.schemas import LLMDecision
    assert call["config"].response_schema is LLMDecision
    assert call["config"].http_options.retry_options.attempts == 1
    client.aio.models.generate_content.assert_awaited_once()


@pytest.mark.parametrize("body,reason", [('not json', "STOP"),
    ('{"category":"invalid","explanation":"x"}', "STOP"),
    ('{"category":"yes","explanation":" "}', "STOP"), ('{}', "MAX_TOKENS")])
def test_gemini_invalid_response(body, reason):
    provider, client, dialogue = invoke_gemini(gemini_response(body, reason))
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(provider.analyze_dialogue("Question?", dialogue))
    assert caught.value.code == "invalid_response"
    assert caught.value.usage.total_tokens == 18
    client.aio.models.generate_content.assert_awaited_once()


@pytest.mark.parametrize("error,code", [(TimeoutError("PRIVATE"), "timeout"),
    (httpx2.ReadTimeout("PRIVATE"), "timeout"),
    (errors.ClientError(429, {"error": {"message": "PRIVATE"}}), "rate_limit"),
    (errors.ServerError(503, {"error": {"message": "PRIVATE"}}), "api_error")])
def test_gemini_errors_are_safe_and_not_retried(error, code):
    provider, client, dialogue = invoke_gemini(error=error)
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(provider.analyze_dialogue("Question?", dialogue))
    assert caught.value.code == code and "PRIVATE" not in str(caught.value)
    client.aio.models.generate_content.assert_awaited_once()


def test_gemini_wall_timeout_and_close():
    provider, client, dialogue = invoke_gemini(timeout=0.01)
    async def slow(**kwargs):
        await asyncio.Event().wait()
    client.aio.models.generate_content.side_effect = slow
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(provider.analyze_dialogue("Question?", dialogue))
    assert caught.value.code == "timeout"
    owned = SimpleNamespace(aio=SimpleNamespace(aclose=AsyncMock()), close=Mock())
    with patch("app.infrastructure.gemini_provider.genai.Client", return_value=owned) as factory:
        provider = GeminiProvider(settings(), model="gemini-2.5-flash")
        assert factory.call_args.kwargs["http_options"].retry_options.attempts == 1
        asyncio.run(provider.close())
    owned.aio.aclose.assert_awaited_once()
    owned.close.assert_called_once()


def test_creation_rejects_bad_config_before_file_reservation():
    repository, workspaces, files = AsyncMock(), AsyncMock(), AsyncMock()
    service = AnalysisService(repository, workspaces, files, settings())
    with pytest.raises(HTTPException) as caught:
        asyncio.run(service.create("w", "u", "f", "Q?", "openai", "unlisted"))
    assert caught.value.status_code == 422
    files.reserve_analysis.assert_not_called()
    repository.create.assert_not_called()


@integration
@pytest.mark.parametrize("provider,model", [("mock", "mock-v1"), ("openai", "gpt-4.1"), ("gemini", "gemini-2.5-flash-lite")])
def test_api_persistence_worker_selection_results_and_fencing(mock_app, provider, model):
    http, inspect, workspace, file_id, headers = mock_app
    config = http.app.state.settings.model_copy(update={"openai_api_key": SecretStr("synthetic"),
        "gemini_api_key": SecretStr("synthetic"), "llm_provider_mock": provider != "mock"})
    http.app.state.settings = config
    catalog = http.get("/llm/models")
    assert catalog.status_code == 200 and "synthetic" not in catalog.text
    base = f"/workspaces/{workspace}/analyses"
    response = http.post(base, json={"file_id": file_id, "question": "Вопрос?", "provider": provider, "model": model}, headers=headers)
    assert response.status_code == 202
    identifier = response.json()["analysis_id"]
    document = inspect(lambda db: db.analyses.find_one({"_id": identifier}))
    assert (document["provider"], document["model"]) == (provider, model)
    async def run(db):
        repo = AnalysisRepository(db)
        winners = await asyncio.gather(repo.claim("a", 30, 120), repo.claim("b", 30, 120))
        jobs = [job for job in winners if job]
        assert len(jobs) == 1
        job = jobs[0]
        # A saved dialogue is never sent again, including an interrupted partial run.
        first = await db.dialogues.find_one({"file_id": file_id}, sort=[("position", 1)])
        await db.analysis_results.insert_one({"analysis_id": identifier, "dialogue_id": first["_id"],
            "position": first["position"], "category": "no", "explanation": "Сохранено ранее", "provider": provider, "model": model})
        fake = SimpleNamespace(handler=provider+"-llm", analyze_dialogue=AsyncMock(return_value=ProviderDecision(
            category="yes", explanation="Синтетический результат", model=model)), close=AsyncMock())
        with patch("app.modules.analyses.processor.create_provider", return_value=fake) as factory:
            await AnalysisWorker(db, config).execute(job)
            factory.assert_called_once_with(config, provider, model)
            assert fake.analyze_dialogue.await_count == 2
            assert not await AnalysisWorker(db, config).consume_one()
        fake.close.assert_awaited_once()
    inspect(run)
    done = http.get(base+"/"+identifier).json()
    assert done["status"] == "succeeded" and done["provider"] == provider and done["model"] == model
    page = http.get(base+"/"+identifier+"/results").json()
    assert page["total"] == 3 and page["summary"]["counts"] == {"yes": 2, "no": 1, "unknown": 0}
    assert all(item["provider"] == provider and item["model"] == model for item in page["items"])
    assert http.get(base+"/"+identifier+"/results?offset=1&limit=1").json()["total"] == 3
    # Both ownership and cookie authentication remain enforced.
    http.cookies.clear()
    assert http.get("/llm/models").status_code == 401
    assert http.get(base+"/"+identifier+"/results").status_code == 401


@integration
def test_legacy_job_uses_mock_even_with_global_false(mock_app):
    http, inspect, workspace, file_id, headers = mock_app
    response = http.post(f"/workspaces/{workspace}/analyses", json={"file_id": file_id, "question": "Q?"}, headers=headers)
    identifier = response.json()["analysis_id"]
    async def run(db):
        await db.analyses.update_one({"_id": identifier}, {"$unset": {"provider": "", "model": ""}})
        config = http.app.state.settings.model_copy(update={"llm_provider_mock": False, "openai_api_key": None})
        with patch("app.infrastructure.llm_registry.OpenAIProvider", side_effect=AssertionError("No OpenAI for legacy")):
            assert await AnalysisWorker(db, config).consume_one()
    inspect(run)
    result = http.get(f"/workspaces/{workspace}/analyses/{identifier}").json()
    assert result["status"] == "succeeded" and result["result"]["handler"] == "mock-llm"


@pytest.mark.parametrize("status", [200, 429, 503])
def test_real_gemini_sdk_serialization_and_single_http_attempt(status):
    from google import genai
    calls = []
    def respond(request):
        calls.append(json.loads(request.content))
        if status != 200:
            return httpx2.Response(status, json={"error": {"code": status, "message": "SENSITIVE"}})
        return httpx2.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"category":"no","explanation":"Нет предложения."}'}], "role": "model"}, "finishReason": "STOP"}],
            "modelVersion": "synthetic-version", "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 5, "totalTokenCount": 12}})
    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http:
            sdk = genai.Client(api_key="synthetic-key", http_options=types.HttpOptions(httpx_async_client=http,
                retry_options=types.HttpRetryOptions(attempts=1)))
            provider = GeminiProvider(settings(), model="gemini-2.5-flash", client=sdk)
            try:
                dialogue = Dialogue(external_id="synthetic", messages=[Message(role="Operator", text="Синтетический ответ")])
                if status == 200:
                    result = await provider.analyze_dialogue("Вопрос?", dialogue)
                    assert result.category == "no" and result.usage.total_tokens == 12
                else:
                    with pytest.raises(LLMProviderError) as caught:
                        await provider.analyze_dialogue("Вопрос?", dialogue)
                    assert caught.value.code == ("rate_limit" if status == 429 else "api_error")
                    assert "SENSITIVE" not in str(caught.value)
            finally:
                await sdk.aio.aclose()
                sdk.close()
    asyncio.run(run())
    assert len(calls) == 1
    assert calls[0]["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseSchema" in calls[0]["generationConfig"]


@integration
def test_api_validation_catalog_and_owner_isolation(mock_app):
    http, inspect, workspace, file_id, headers = mock_app
    base = f"/workspaces/{workspace}/analyses"
    config = http.app.state.settings.model_copy(update={"gemini_api_key": None, "gemeni_api_key": None, "openai_api_key": None})
    http.app.state.settings = config
    for selection in [{"provider": "gemini", "model": "gemini-2.5-flash"},
        {"provider": "openai", "model": "gpt-4.1-mini"}, {"provider": "unknown", "model": "unknown"},
        {"provider": "mock", "model": "gpt-4.1"}]:
        assert http.post(base, json={"file_id": file_id, "question": "Q?", **selection}, headers=headers).status_code == 422
    assert inspect(lambda db: db.analyses.count_documents({})) == 0
    accepted = http.post(base, json={"file_id": file_id, "question": "Q?"}, headers=headers)
    assert accepted.status_code == 202
    foreign = {"email": "synthetic-other@example.com", "password": "Synthetic-password-42"}
    http.cookies.clear()
    from test_mock_llm import HEADERS
    http.post("/auth/register", json=foreign, headers=HEADERS)
    login = http.post("/auth/login", json=foreign, headers=HEADERS).json()
    other_headers = {**HEADERS, "X-CSRF-Token": login["csrf_token"]}
    assert http.get(base).status_code == 404
    assert http.get(base+"/"+accepted.json()["analysis_id"]).status_code == 404
    assert http.post(base, json={"file_id": file_id, "question": "Q?"}, headers=other_headers).status_code == 404
