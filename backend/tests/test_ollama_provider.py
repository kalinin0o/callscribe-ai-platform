"""Synthetic Ollama SDK/HTTP tests; no calls to local or cloud models."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import httpx2
import pytest
from ollama import AsyncClient, ChatResponse

from app.config import Settings
from app.infrastructure.llm import LLMProviderError
from app.infrastructure.llm_registry import available_model_catalog, create_provider, validate_task_selection
from app.infrastructure.ollama_provider import OllamaProvider, discover_ollama, close_client
from app.modules.files.dialogue_models import Dialogue, Message
from app.worker import AnalysisWorker
from test_mock_llm import integration, mock_app, HEADERS

MODELS = ['qwen2.5:7b', 'llama3.1:latest', 'mistral:latest', 'mxbai-embed-large:latest', 'custom-encoder:latest']
DIALOGUE = Dialogue(external_id="private-synthetic-id", metadata={"private": "excluded"}, messages=[
    Message(role="Operator", text="Первый синтетический ответ"), Message(role="Client", text="Второй ответ")])


@pytest.fixture(autouse=True)
def prohibit_real_network(monkeypatch):
    for library in (httpx, httpx2):
        monkeypatch.setattr(library.AsyncHTTPTransport, "handle_async_request",
            AsyncMock(side_effect=AssertionError("No real model HTTP")))


def config(**kwargs):
    return Settings(_env_file=None, **kwargs)


def chat_body(text=None, **extra):
    return {"model": "qwen2.5:7b", "done": True, "done_reason": "stop",
        "prompt_eval_count": 10, "eval_count": 5,
        "message": {"role": "assistant", "content": text if text is not None else
            '{"category":"yes","explanation":"Есть явное предложение."}'}, **extra}


def transport_handler(seen):
    def handle(request):
        seen.append((request.url.path, json.loads(request.content) if request.content else None))
        if request.url.path == '/api/tags':
            return httpx.Response(200, json={"models": [{"model": name} for name in MODELS]})
        if request.url.path == '/api/show':
            name = json.loads(request.content)['model']
            return httpx.Response(200, json={"model_info": {}, "capabilities": ["embedding"] if name in MODELS[-2:] else ["completion"]})
        assert request.url.path == '/api/chat'
        return httpx.Response(200, json=chat_body())
    return handle


def test_discovery_uses_tags_and_lightweight_capabilities_not_inference():
    async def run():
        seen = []
        client = AsyncClient(host='http://ollama.invalid', transport=httpx.MockTransport(transport_handler(seen)))
        try:
            result = await discover_ollama(config(), client)
        finally:
            await close_client(client)
        assert {item['id'] for item in result['models']} == set(MODELS[:3])
        assert all(item['configured'] and not item['paid'] for item in result['models'])
        assert result['reason'] is None
        assert [path for path, _ in seen].count('/api/tags') == 1
        assert all(path in {'/api/tags', '/api/show'} for path, _ in seen)
        assert all(body.get('verbose', False) is False for path, body in seen if path == '/api/show')
    asyncio.run(run())


@pytest.mark.parametrize('capabilities', [[], ['embedding']])
def test_no_completion_models_are_disabled(capabilities):
    fake = SimpleNamespace(list=AsyncMock(return_value=SimpleNamespace(models=[SimpleNamespace(model='custom:latest')])),
        show=AsyncMock(return_value=SimpleNamespace(capabilities=capabilities)))
    result = asyncio.run(discover_ollama(config(), fake))
    assert result['models'] == [] and 'completion' in result['reason']


@pytest.mark.parametrize('error', [ConnectionError('PRIVATE'), httpx.ConnectError('PRIVATE'), httpx.ReadTimeout('PRIVATE')])
def test_discovery_failure_is_safe_and_other_providers_keep_working(error):
    fake = SimpleNamespace(list=AsyncMock(side_effect=error))
    async def run():
        with patch('app.infrastructure.ollama_provider.sdk_client', return_value=fake), \
             patch('app.infrastructure.ollama_provider.close_client', new_callable=AsyncMock):
            catalog = await available_model_catalog(config())
        assert {item['id'] for item in catalog['providers']} == {'mock', 'openai', 'gemini', 'ollama'}
        local = catalog['providers'][-1]
        assert local['models'] == [] and 'PRIVATE' not in local['reason']
        assert catalog['providers'][0]['models'][0]['configured'] is True
        fake.list.assert_awaited_once()
    asyncio.run(run())


def test_discovery_total_timeout_and_no_cloud_or_arbitrary_names():
    async def slow():
        await asyncio.Event().wait()
    fake = SimpleNamespace(list=AsyncMock(side_effect=slow))
    result = asyncio.run(discover_ollama(config(ollama_discovery_timeout_seconds=0.01), fake))
    assert result['models'] == [] and 'время' in result['reason']
    fake = SimpleNamespace(list=AsyncMock(return_value=SimpleNamespace(models=[
        SimpleNamespace(model='qwen:cloud'), SimpleNamespace(model='bad name'), SimpleNamespace(model='../bad') ])), show=AsyncMock())
    asyncio.run(discover_ollama(config(), fake))
    fake.show.assert_not_called()


@pytest.mark.parametrize('model', ['arbitrary:latest', 'mxbai-embed-large:latest', 'qwen:cloud'])
def test_creation_selection_requires_discovered_completion_model(model):
    with patch('app.infrastructure.llm_registry.discover_ollama', new_callable=AsyncMock,
        return_value={"id": "ollama", "models": [{"id": "qwen2.5:7b"}], "reason": None}):
        with pytest.raises(LLMProviderError, match='не обнаружена'):
            asyncio.run(validate_task_selection(config(), 'ollama', model))


def test_structured_output_order_usage_and_factory_without_discovery():
    async def run():
        seen = []
        client = AsyncClient(host='http://ollama.invalid', transport=httpx.MockTransport(transport_handler(seen)))
        provider = OllamaProvider(config(), model='qwen2.5:7b', client=client)
        try:
            result = await provider.analyze_dialogue('Было предложение?', DIALOGUE)
        finally:
            await close_client(client)
        assert result.category == 'yes' and result.model == 'qwen2.5:7b'
        assert result.usage.model_dump() == {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15}
        assert len(seen) == 1 and seen[0][0] == '/api/chat'
        body = seen[0][1]
        from app.modules.analyses.schemas import LLMDecision
        assert body['format'] == LLMDecision.model_json_schema()
        assert body['stream'] is False and body['options']['num_ctx'] == 8192
        payload = json.loads(body['messages'][1]['content'])
        assert [item['role'] for item in payload['messages']] == ['Operator', 'Client']
        assert 'private-synthetic-id' not in json.dumps(body) and 'excluded' not in json.dumps(body)
    asyncio.run(run())
    with patch('app.infrastructure.ollama_provider.sdk_client') as sdk, \
         patch('app.infrastructure.llm_registry.discover_ollama', side_effect=AssertionError('No worker discovery')):
        provider = create_provider(config(), 'ollama', 'qwen2.5:7b')
        assert isinstance(provider, OllamaProvider) and provider.model == 'qwen2.5:7b'
        sdk.assert_called_once()


@pytest.mark.parametrize('text,extra', [('not json', {}), ('{"category":"other","explanation":"x"}', {}),
    ('{"category":"yes","explanation":" "}', {}), ('{}', {'done_reason': 'length'})])
def test_pydantic_invalid_and_truncated_outputs(text, extra):
    fake = SimpleNamespace(chat=AsyncMock(return_value=ChatResponse(**chat_body(text, **extra))))
    provider = OllamaProvider(config(), model='qwen2.5:7b', client=fake)
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(provider.analyze_dialogue('Question?', DIALOGUE))
    assert caught.value.code == 'invalid_response' and caught.value.usage.total_tokens == 15
    fake.chat.assert_awaited_once()


@pytest.mark.parametrize('status', [400, 404, 429, 500])
def test_http_errors_are_safe_and_not_retried(status):
    async def run():
        calls = []
        def handle(request):
            calls.append(request)
            return httpx.Response(status, json={'error': 'PRIVATE sensitive data'})
        client = AsyncClient(host='http://ollama.invalid', transport=httpx.MockTransport(handle))
        try:
            provider = OllamaProvider(config(), model='qwen2.5:7b', client=client)
            with pytest.raises(LLMProviderError) as caught:
                await provider.analyze_dialogue('Question?', DIALOGUE)
            assert str(status) in str(caught.value) and 'PRIVATE' not in str(caught.value)
            assert len(calls) == 1
        finally:
            await close_client(client)
    asyncio.run(run())


@pytest.mark.parametrize('error,code', [(ConnectionError('PRIVATE'), 'connection'),
    (httpx.ConnectError('PRIVATE'), 'connection'), (httpx.ReadTimeout('PRIVATE'), 'timeout')])
def test_connection_and_timeout_no_fallback(error, code):
    fake = SimpleNamespace(chat=AsyncMock(side_effect=error))
    provider = OllamaProvider(config(), model='qwen2.5:7b', client=fake)
    with pytest.raises(LLMProviderError) as caught:
        asyncio.run(provider.analyze_dialogue('Question?', DIALOGUE))
    assert caught.value.code == code and 'PRIVATE' not in str(caught.value)
    fake.chat.assert_awaited_once()


def test_local_parallelism_wall_timeout_and_context_guard():
    async def run():
        active = peak = 0
        async def chat(**kwargs):
            nonlocal active, peak
            active += 1; peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return ChatResponse(**chat_body())
        fake = SimpleNamespace(chat=AsyncMock(side_effect=chat))
        provider = OllamaProvider(config(), model='qwen2.5:7b', client=fake)
        await asyncio.gather(provider.analyze_dialogue('Q?', DIALOGUE), provider.analyze_dialogue('Q?', DIALOGUE))
        assert peak == 1
        with pytest.raises(LLMProviderError) as caught:
            await provider.analyze_dialogue('Q?', Dialogue(external_id='synthetic', messages=[Message(role='Client', text='x'*10000)]))
        assert caught.value.code == 'context_limit' and fake.chat.await_count == 2
        async def wait(**kwargs):
            await asyncio.Event().wait()
        fake.chat.side_effect = wait
        provider.timeout = 0.01
        with pytest.raises(LLMProviderError) as caught:
            await provider.analyze_dialogue('Q?', DIALOGUE)
        assert caught.value.code == 'timeout' and fake.chat.await_count == 3
    asyncio.run(run())


@integration
def test_ollama_api_selection_mongodb_worker_results_and_isolation(mock_app):
    http, inspect, workspace, file_id, headers = mock_app
    seen = []
    def sdk(settings, timeout):
        return AsyncClient(host='http://ollama.invalid', transport=httpx.MockTransport(transport_handler(seen)))
    base = f'/workspaces/{workspace}/analyses'
    with patch('app.infrastructure.ollama_provider.sdk_client', side_effect=sdk):
        catalog = http.get('/llm/models')
        assert catalog.status_code == 200
        assert len(catalog.json()['providers'][-1]['models']) == 3
        body = {'file_id': file_id, 'question': 'Было предложение?', 'provider': 'ollama', 'model': 'qwen2.5:7b'}
        assert http.post(base, json=body, headers={**headers, 'X-CSRF-Token': 'wrong'}).status_code == 403
        accepted = http.post(base, json=body, headers=headers)
        assert accepted.status_code == 202
        identifier = accepted.json()['analysis_id']
        stored = inspect(lambda db: db.analyses.find_one({'_id': identifier}))
        assert (stored['provider'], stored['model']) == ('ollama', 'qwen2.5:7b')
        tags_before = sum(path == '/api/tags' for path, _ in seen)
        async def run(db):
            assert await AnalysisWorker(db, http.app.state.settings).consume_one()
            assert not await AnalysisWorker(db, http.app.state.settings).consume_one()
        inspect(run)
        assert sum(path == '/api/tags' for path, _ in seen) == tags_before
        assert sum(path == '/api/chat' for path, _ in seen) == 3
        done = http.get(base+'/'+identifier).json()
        assert done['status'] == 'succeeded' and done['result']['handler'] == 'ollama-llm'
        results = http.get(base+'/'+identifier+'/results').json()
        assert results['total'] == 3
        assert all(row['provider'] == 'ollama' and row['model'] == 'qwen2.5:7b' and row['usage']['total_tokens'] == 15 for row in results['items'])
        stored = inspect(lambda db: db.analyses.find_one({'_id': identifier}))
        assert stored['llm_usage']['total_tokens'] == 45
        assert http.post(base, json={**body, 'model': 'mxbai-embed-large:latest'}, headers=headers).status_code == 422
        assert http.post(base, json={**body, 'model': 'arbitrary:latest'}, headers=headers).status_code == 422
        http.cookies.clear()
        other = {'email': 'ollama-other@example.com', 'password': 'Synthetic-password-42'}
        http.post('/auth/register', json=other, headers=HEADERS)
        login = http.post('/auth/login', json=other, headers=HEADERS).json()
        assert http.get(base+'/'+identifier).status_code == 404
        assert http.get(base+'/'+identifier+'/results').status_code == 404
        assert http.post(base, json=body, headers={**HEADERS, 'X-CSRF-Token': login['csrf_token']}).status_code == 404
        http.cookies.clear()
        assert http.get('/llm/models').status_code == 401
