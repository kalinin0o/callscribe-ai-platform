"""All SDK calls use MockTransport; never access OpenAI or real conversations."""
import asyncio
import json
import logging
from unittest.mock import AsyncMock, patch

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from app.config import Settings
from app.infrastructure.llm import LLMProviderError, MockLLMProvider, get_llm_provider
from app.infrastructure.openai_provider import OpenAIProvider
from app.modules.files.dialogue_models import Dialogue, Message
from app.worker import AnalysisWorker
from test_mock_llm import integration, mock_app, create

@pytest.fixture(autouse=True)
def block_real_http(monkeypatch):
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request",
                        AsyncMock(side_effect=AssertionError("Real HTTP is forbidden in provider tests")))


MODEL = "synthetic-returned-model"


def config(**kwargs):
    return Settings(_env_file=None, llm_provider_mock=False, openai_api_key=SecretStr("synthetic-not-a-real-key"), **kwargs)


def response(text=None, *, status="completed", usage=True, refusal=False):
    content = [{"type": "refusal", "refusal": "Synthetic refusal"}] if refusal else [{
        "type": "output_text", "text": text if text is not None else json.dumps({"category": "yes", "explanation": "В диалоге есть подтверждение."}),
        "annotations": [],
    }]
    return {"id": "resp_synthetic", "object": "response", "created_at": 1, "status": status, "model": MODEL,
        "output": [{"id": "msg_synthetic", "type": "message", "status": "completed", "role": "assistant", "content": content}],
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15,
                  "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}} if usage else None}


def dialogue():
    return Dialogue(external_id="synthetic-id", metadata={"private": "excluded"}, messages=[
        Message(role="Operator", text="Первый синтетический вопрос."),
        Message(role="Client", text="Второй синтетический ответ.", metadata={"private": "excluded"}),
    ])


async def invoke(transport, settings=None):
    async with AsyncOpenAI(api_key="synthetic-not-a-real-key", base_url="https://openai.invalid/v1",
                           max_retries=5, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(transport))) as client:
        provider = OpenAIProvider(settings if settings is not None else config(), client)
        return await provider.analyze_dialogue("Проблема решена?", dialogue())


def test_structured_request_order_model_usage_and_log_redaction(caplog):
    bodies = []
    def transport(request):
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=response())
    with caplog.at_level(logging.DEBUG):
        decision = asyncio.run(invoke(transport))
    assert decision.category == "yes" and decision.model == MODEL
    assert decision.usage.model_dump() == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}
    assert len(bodies) == 1
    body = bodies[0]
    assert body["model"] == "gpt-4.1-mini" and body["store"] is False
    assert body["text"]["format"]["type"] == "json_schema" and body["text"]["format"]["strict"] is True
    assert set(body["text"]["format"]["schema"]["properties"]) == {"category", "explanation"}
    assert "на русском" in body["instructions"]
    payload = json.loads(body["input"])
    assert payload == {"question": "Проблема решена?", "messages": [
        {"role": "Operator", "text": "Первый синтетический вопрос."}, {"role": "Client", "text": "Второй синтетический ответ."}]}
    assert "Первый синтетический" not in caplog.text and "synthetic-not-a-real-key" not in caplog.text


@pytest.mark.parametrize("status,code", [(400, "api_error"), (401, "api_error"), (429, "rate_limit"), (500, "api_error")])
def test_api_errors_never_retry_or_expose_body(status, code):
    calls = []
    def transport(request):
        calls.append(request)
        return httpx2.Response(status, json={"error": {"message": "SENSITIVE synthetic text", "type": "synthetic"}})
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(invoke(transport))
    assert caught.value.code == code and "SENSITIVE" not in str(caught.value)
    assert len(calls) == 1  # Even an injected client configured for five retries is overridden.


@pytest.mark.parametrize("failure,code", [(httpx2.ReadTimeout, "timeout"), (httpx2.ConnectError, "api_error")])
def test_transport_errors_are_safe_and_not_retried(failure, code):
    calls = []
    def transport(request):
        calls.append(request)
        raise failure("SENSITIVE", request=request)
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(invoke(transport))
    assert caught.value.code == code and "SENSITIVE" not in str(caught.value)
    assert len(calls) == 1


def test_wall_clock_timeout():
    calls = []
    async def transport(request):
        calls.append(request)
        await asyncio.Event().wait()
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(invoke(transport, config(llm_timeout_seconds=0.02)))
    assert caught.value.code == "timeout" and len(calls) == 1


@pytest.mark.parametrize("body", [response("not JSON"), response('{"category":"other","explanation":"bad"}'),
    response('{"category":"yes"}'), response('{"category":"no","explanation":" "}'),
    response(status="incomplete"), response(refusal=True)])
def test_invalid_output_is_not_replaced_by_unknown_and_preserves_usage(body):
    calls = []
    def transport(request):
        calls.append(request)
        return httpx2.Response(200, json=body)
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(invoke(transport))
    assert caught.value.code == "invalid_response" and len(calls) == 1
    assert caught.value.model == MODEL and caught.value.usage.total_tokens == 15


def test_usage_is_optional():
    decision = asyncio.run(invoke(lambda request: httpx2.Response(200, json=response(usage=False))))
    assert decision.usage is None and decision.model == MODEL


def test_default_mock_missing_key_and_client_lifecycle():
    assert isinstance(get_llm_provider(Settings(_env_file=None)), MockLLMProvider)
    with pytest.raises(LLMProviderError) as caught:
        get_llm_provider(Settings(_env_file=None, llm_provider_mock=False, openai_api_key=None))
    assert caught.value.code == "configuration"
    client = AsyncMock()
    with patch("app.infrastructure.openai_provider.AsyncOpenAI", return_value=client) as factory:
        provider = get_llm_provider(config(llm_timeout_seconds=7))
        factory.assert_called_once_with(api_key="synthetic-not-a-real-key", timeout=7, max_retries=0)
        asyncio.run(provider.close())
    client.close.assert_awaited_once()
    assert "synthetic-not-a-real-key" not in repr(config())


@integration
def test_sdk_provider_uses_existing_worker_pipeline_and_persists_usage(mock_app):
    http, inspect, _, _, _ = mock_app
    path = create(mock_app)
    requests = []
    async def run(database):
        await database.analyses.update_one({"_id": path.rsplit("/", 1)[-1]}, {"$set": {"provider": "openai", "model": "gpt-4.1-mini"}})
        def transport(request):
            payload = json.loads(json.loads(request.content)["input"])
            requests.append(payload)
            text = payload["messages"][0]["text"]
            category = "yes" if text.startswith("Да") else "no" if text.startswith("Нет") else "unknown"
            return httpx2.Response(200, json=response(json.dumps({"category": category, "explanation": "Синтетическое объяснение."})))
        async with AsyncOpenAI(api_key="synthetic", base_url="https://openai.invalid/v1", max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(transport))) as client:
            settings = http.app.state.settings.model_copy(update={"llm_provider_mock": False})
            provider = OpenAIProvider(settings, client)
            with patch("app.modules.analyses.processor.create_provider", return_value=provider) as factory:
                assert await AnalysisWorker(database, settings).consume_one()
                factory.assert_called_once_with(settings, "openai", "gpt-4.1-mini")
    inspect(run)
    done = http.get(path).json()
    assert done["status"] == "succeeded" and done["result"]["handler"] == "openai-llm"
    assert done["result"]["summary"]["counts"] == {"yes": 1, "no": 1, "unknown": 1}
    assert len(requests) == 3 and all(item["question"] == "Вопрос решён?" for item in requests)
    items = http.get(path + "/results").json()["items"]
    assert all(item["model"] == MODEL and item["usage"]["total_tokens"] == 15 for item in items)
    stored = inspect(lambda db: db.analyses.find_one({"_id": done["analysis_id"]}))
    assert stored["llm_usage"] == {"input_tokens": 30, "output_tokens": 15, "total_tokens": 45}
    assert stored["llm_models"] == [MODEL]


@integration
@pytest.mark.parametrize("invalid", [False, True])
def test_provider_failure_marks_worker_failed_without_retry(mock_app, invalid):
    http, inspect, _, _, _ = mock_app
    path = create(mock_app)
    calls = []
    async def run(database):
        await database.analyses.update_one({"_id": path.rsplit("/", 1)[-1]}, {"$set": {"provider": "openai", "model": "gpt-4.1-mini"}})
        def transport(request):
            calls.append(request)
            return httpx2.Response(200, json=response("invalid JSON")) if invalid else httpx2.Response(429,
                json={"error": {"message": "SENSITIVE", "type": "rate_limit"}})
        async with AsyncOpenAI(api_key="synthetic", base_url="https://openai.invalid/v1", max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(transport))) as client:
            provider = OpenAIProvider(http.app.state.settings, client)
            with patch("app.modules.analyses.processor.create_provider", return_value=provider):
                assert await AnalysisWorker(database, http.app.state.settings).consume_one()
    inspect(run)
    failed = http.get(path).json()
    assert failed["status"] == "failed" and failed["result"] is None
    assert "SENSITIVE" not in failed["error"] and len(calls) == 1
    assert http.get(path + "/results").status_code == 409
    assert inspect(lambda db: db.analysis_results.count_documents({})) == 0
    if invalid:
        stored = inspect(lambda db: db.analyses.find_one({"_id": failed["analysis_id"]}))
        assert stored["llm_usage"]["total_tokens"] == 15 and stored["llm_models"] == [MODEL]
