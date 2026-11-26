import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.config import Settings
from app.infrastructure import observability as obs
from app.infrastructure.llm import LLMProviderError
from app.modules.knowledge.rag import RAGService
from app.modules.knowledge.schemas import KnowledgeSearchInput, RAGDecision
from test_knowledge_evaluation import FakeKnowledge, no_network
from test_knowledge_search import search_app, add_document, add_point
from test_knowledge import knowledge_app, integration

class Span:
    def __init__(self,client,trace_id,name):
        self.client=client;self.trace_id=trace_id;self.name=name;self.id=uuid4().hex[:16];self.values={};self.ended=False
    def start_observation(self,**kwargs):return self.client.create(self.trace_id,kwargs)
    def update(self,**kwargs):
        self.values.update(kwargs)
        if self.client.failure=='update':raise RuntimeError('PRIVATE SDK FAILURE')
    def end(self):
        self.ended=True
        if self.client.failure=='end':raise RuntimeError('PRIVATE SDK FAILURE')

class Client:
    def __init__(self,failure=None):self.spans=[];self.failure=failure
    def create(self,trace_id,kwargs):
        if self.failure=='child' and kwargs['name']!='knowledge.rag.request':raise RuntimeError('PRIVATE SDK FAILURE')
        span=Span(self,trace_id,kwargs['name']);span.values.update(kwargs);self.spans.append(span);return span
    def start_observation(self,**kwargs):
        if self.failure=='start':raise RuntimeError('PRIVATE SDK FAILURE')
        return self.create(kwargs['trace_context']['trace_id'],kwargs)

class Chain:
    calls=0
    async def answer(self,query,sources,limited=False):
        self.calls+=1
        return RAGDecision(answer='650–3200 кВт',source_ids=[sources[0].source_id],insufficient_context=False)
    async def close(self):pass


def config(enabled=False):
    return Settings(_env_file=None,langfuse_enabled=enabled,langfuse_public_key='PRIVATE PUBLIC KEY',langfuse_secret_key='PRIVATE SECRET KEY')


def run_rag(settings,monkeypatch,chain=None):
    chain=chain or Chain()
    service=FakeKnowledge()
    return asyncio.run(RAGService(service,settings,chain_factory=lambda settings:chain).ask('ws','owner','kb',KnowledgeSearchInput(query='PRIVATE email@example.invalid token',top_k=5))),chain


def test_disabled_never_initializes_sdk_and_rag_unchanged(monkeypatch):
    factory=Mock(side_effect=AssertionError('SDK must not initialize'))
    monkeypatch.setattr(obs,'_client',factory)
    result,chain=run_rag(config(False),monkeypatch)
    assert not result.insufficient_context and chain.calls==1
    factory.assert_not_called()

@pytest.mark.parametrize('failure',[None,'start','child','update','end','factory'])
def test_optional_monitoring_failures_never_change_rag_result(monkeypatch,failure):
    client=Client(failure)
    def factory(settings):
        if failure=='factory':raise RuntimeError('PRIVATE SDK FAILURE')
        return client
    monkeypatch.setattr(obs,'get_client',factory)
    result,chain=run_rag(config(True),monkeypatch)
    assert result.answer=='650–3200 кВт' and chain.calls==1 and obs.ROOT.get() is None
    if failure is None:
        assert {span.name for span in client.spans}=={'knowledge.rag.'+name for name in ['request','question','context','generation','answer']}
        assert len({span.trace_id for span in client.spans})==1
        assert all(span.ended for span in client.spans)
        serialized=json.dumps([span.values for span in client.spans])
        for private in ['PRIVATE','email@example.invalid','runtime-document','chunk-1','650','manual.pdf','owner']:
            assert private not in serialized
        assert all('duration_ms' in span.values['metadata'] for span in client.spans)


def test_error_types_and_no_exception_message_or_documents_exported(monkeypatch):
    client=Client();monkeypatch.setattr(obs,'get_client',lambda settings:client)
    class FailedChain(Chain):
        async def answer(self,*args,**kwargs):raise LLMProviderError('timeout','PRIVATE API KEY and full document')
    with pytest.raises(Exception):run_rag(config(True),monkeypatch,FailedChain())
    generation=next(span for span in client.spans if span.name.endswith('.generation'))
    assert generation.values['metadata']['error_type']=='timeout'
    assert 'PRIVATE' not in json.dumps([span.values for span in client.spans])


def test_parallel_requests_have_distinct_trace_ids_and_context_cleanup(monkeypatch):
    client=Client();monkeypatch.setattr(obs,'get_client',lambda settings:client)
    async def request():
        with obs.request_trace(config(True)):
            await asyncio.sleep(0)
            with obs.stage('question',query_chars=10):await asyncio.sleep(0)
    async def run():await asyncio.gather(request(),request())
    asyncio.run(run())
    roots=[span for span in client.spans if span.name.endswith('.request')]
    assert len(roots)==2 and roots[0].trace_id!=roots[1].trace_id
    assert sorted(span.trace_id for span in roots)==sorted(span.trace_id for span in client.spans if span.name.endswith('.question'))
    assert obs.ROOT.get() is None


def test_sdk_factory_uses_official_v5_api_and_no_network_for_configuration(monkeypatch):
    import langfuse
    options=[]
    monkeypatch.setattr(langfuse,'Langfuse',lambda **kwargs:options.append(kwargs) or Client())
    obs._client.cache_clear()
    try:
        assert obs.get_client(config(True)) is not None
        assert options[0]['tracing_enabled'] and not options[0]['debug']
        assert options[0]['timeout']==2 and options[0]['mask_otel_spans'] is obs.mask_spans
        assert options[0]['should_export_span'](SimpleNamespace(name='knowledge.rag.request'))
        assert not options[0]['should_export_span'](SimpleNamespace(name='http.secret'))
        assert obs.get_client(Settings(_env_file=None,langfuse_enabled=True)) is None
    finally:obs._client.cache_clear()


def test_export_mask_strips_inputs_auth_user_baggage_and_unapproved_metadata():
    attrs={'langfuse.observation.input':'PRIVATE query','langfuse.observation.output':'PRIVATE document',
        'http.request.header.authorization':'PRIVATE token','langfuse.user.id':'PRIVATE email',
        'langfuse.observation.metadata.filename':'PRIVATE filename','langfuse.observation.metadata.chunks':'3',
        'langfuse.observation.metadata.model':'"qwen2.5:7b"','langfuse.observation.model.name':'qwen2.5:7b'}
    patch=obs.mask_spans(params=SimpleNamespace(spans={'id':SimpleNamespace(attributes=attrs)})).span_patches['id']
    kept={key:value for key,value in attrs.items() if key not in patch.delete_attributes}
    assert len(kept)==3 and 'PRIVATE' not in json.dumps(kept)


def test_real_official_sdk_exports_linked_spans_with_mock_exporter(monkeypatch):
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.sdk.resources import Resource
    exporter=InMemorySpanExporter()
    provider=TracerProvider(resource=Resource({'service.name':'callscribe-knowledge'}))
    client=Langfuse(public_key='pk-test-'+uuid4().hex,secret_key='sk-test',base_url='http://langfuse.invalid',
        tracer_provider=provider,span_exporter=exporter,mask_otel_spans=obs.mask_spans,
        environment='callscribe',release='knowledge-observability-v1')
    monkeypatch.setattr(obs,'get_client',lambda settings:client)
    try:
        run_rag(config(True),monkeypatch)
        client.flush()
        spans=exporter.get_finished_spans()
        assert len(spans)==5
        assert all('langfuse.observation.metadata.duration_ms' in span.attributes for span in spans)
        generation=next(span for span in spans if span.name.endswith('.generation'))
        assert generation.attributes['langfuse.observation.model.name']=='qwen2.5:7b'
        root=next(span for span in spans if span.name.endswith('.request'))
        assert all(span.context.trace_id==root.context.trace_id for span in spans)
        assert all(span.parent.span_id==root.context.span_id for span in spans if span!=root)
        assert 'PRIVATE' not in str([dict(span.attributes) for span in spans])
    finally:client.shutdown()


@integration
def test_http_rag_all_stages_share_trace_with_fake_ollama_qdrant(search_app,monkeypatch):
    app,path,_,qdrant,embedding=search_app;http,_,_,headers=app
    http.app.state.settings.langfuse_enabled=True
    document=add_document(search_app,'PRIVATE manual.pdf')
    add_point(search_app,document,0.8,'PRIVATE full document text')
    client=Client();monkeypatch.setattr(obs,'get_client',lambda settings:client)
    chain=Chain();monkeypatch.setattr('app.modules.knowledge.rag.OllamaRAGChain',lambda settings:chain)
    response=http.post(path+'/ask',json={'query':'PRIVATE question'},headers=headers)
    assert response.status_code==200 and chain.calls==1
    assert len(qdrant.calls)==1;embedding.embed.assert_awaited_once()
    assert {span.name for span in client.spans}==obs.NAMES
    assert len({span.trace_id for span in client.spans})==1
    serialized=json.dumps([span.values for span in client.spans])
    assert 'PRIVATE' not in serialized and 'csrf' not in serialized and 'cookie' not in serialized


def test_metadata_rejects_malformed_values_without_breaking_request(monkeypatch):
    client=Client();monkeypatch.setattr(obs,'get_client',lambda settings:client)
    with obs.request_trace(config(True)):
        with obs.stage('generation',model=['PRIVATE'],chunks=10**1000) as observation:
            observation.update(status=['PRIVATE'],query_chars=float('nan'),api_key='PRIVATE')
    assert all(span.ended for span in client.spans)
    assert 'PRIVATE' not in json.dumps([span.values for span in client.spans])
