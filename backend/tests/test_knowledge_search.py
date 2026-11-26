from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import httpx2
import pytest
from qdrant_client import models

from app.infrastructure.embeddings import OllamaEmbeddingProvider
from app.infrastructure.vector_store import KnowledgeVectorStore
from test_knowledge import knowledge_app, create, upload, login, HEADERS, integration


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    for library in (httpx, httpx2):
        monkeypatch.setattr(library.AsyncHTTPTransport, 'handle_async_request',
            AsyncMock(side_effect=AssertionError('No real Ollama/Qdrant requests')))


def matches(condition, payload):
    if isinstance(condition, models.FieldCondition):
        return payload.get(condition.key) == condition.match.value
    return (all(matches(item,payload) for item in condition.must or [])
        and (not condition.should or any(matches(item,payload) for item in condition.should)))


class SearchQdrant:
    def __init__(self):
        self.points=[];self.calls=[];self.error=None;self.on_query=None;self.ignore_filter=False
    async def query_points(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:raise self.error
        candidates=[point for collection,point in self.points if collection==kwargs['collection_name']
            and (self.ignore_filter or matches(kwargs['query_filter'],point.payload))]
        if self.on_query:await self.on_query()
        return SimpleNamespace(points=sorted(candidates,key=lambda point:point.score,reverse=True)[:kwargs['limit']])


@pytest.fixture
def search_app(knowledge_app,monkeypatch):
    http,inspect,workspace,headers=knowledge_app
    qdrant=SearchQdrant()
    sdk=SimpleNamespace(embed=AsyncMock(return_value=SimpleNamespace(embeddings=[[0.1]*1024])))
    monkeypatch.setattr('app.modules.knowledge.service.OllamaEmbeddingProvider',
        lambda settings:OllamaEmbeddingProvider(settings,client=sdk))
    monkeypatch.setattr('app.modules.knowledge.service.KnowledgeVectorStore',
        lambda settings,collection:KnowledgeVectorStore(settings,collection,client=qdrant))
    path,kb=create(knowledge_app)
    return knowledge_app,path,kb,qdrant,sdk


def add_document(context,filename='manual.pdf',collection='knowledge_documents_v1'):
    app,path,_,_,_=context
    response=upload(app,path,'manual.txt',b'Synthetic text')
    assert response.status_code==201
    document=response.json()
    attrs={'status':'indexed','storage_state':'ready','index_stage':'completed','index_model':'mxbai-embed-large',
        'index_collection':collection,'index_job_id':uuid4().hex,'filename':filename,'chunk_count':3}
    app[1](lambda db:db.knowledge_documents.update_one({'_id':document['id']},{'$set':attrs}))
    return {**document,**attrs}


def add_point(context,document,score,text='MX-200 technical data',**overrides):
    _,_,_,qdrant,_=context
    payload={'workspace_id':document['workspace_id'],'knowledge_base_id':document['knowledge_base_id'],
        'document_id':document['id'],'index_job_id':document['index_job_id'],'embedding_model':document['index_model'],
        'filename':'untrusted stale name','page_number':2,'text':text,**overrides}
    point=SimpleNamespace(id=str(uuid4()),score=score,payload=payload)
    qdrant.points.append((document['index_collection'],point))
    return point


@integration
def test_search_ranking_sources_scope_and_single_embedding(search_app):
    app,path,kb,qdrant,sdk=search_app;http,_,workspace,headers=app
    first=add_document(search_app,'Manual MX-200.pdf')
    second=add_document(search_app,'Service notes.md','other_collection')
    low=add_point(search_app,first,0.4)
    high=add_point(search_app,first,0.9,'MX-200 Highest relevance')
    middle=add_point(search_app,second,0.7,page_number=None)
    # A high-scoring stale generation must not crowd actual hits out of top-k.
    add_point(search_app,first,0.99,'Stale generation',index_job_id='old-attempt')
    result=http.post(path+'/search',json={'query':'  MX-200 settings?  ','top_k':2},headers=headers)
    assert result.status_code==200
    data=result.json()
    assert data['query']=='MX-200 settings?' and data['top_k']==2
    assert [hit['chunk_id'] for hit in data['items']]==[high.id,middle.id]
    assert [hit['score'] for hit in data['items']]==[0.9,0.7]
    assert data['items'][0]['filename']=='Manual MX-200.pdf' and data['items'][0]['page_number']==2
    assert data['items'][1]['page_number'] is None
    assert set(data['items'][0])=={'document_id','filename','page_number','text','score','chunk_id'}
    sdk.embed.assert_awaited_once()
    assert sdk.embed.call_args.kwargs['model']=='mxbai-embed-large'
    assert sdk.embed.call_args.kwargs['truncate'] is False
    assert sdk.embed.call_args.kwargs['input']==['Represent this sentence for searching relevant passages: MX-200 settings?']
    assert len(qdrant.calls)==2
    for call in qdrant.calls:
        assert call['with_vectors'] is False and call['with_payload'] is True
        fields={condition.key:condition.match.value for condition in call['query_filter'].must if isinstance(condition,models.FieldCondition)}
        assert fields=={'workspace_id':workspace,'knowledge_base_id':kb['id']}


@integration
@pytest.mark.parametrize('body',[{'query':''},{'query':'   '},{'query':'x'*1001},{'query':None},{'query':123},
    {'query':'Q','top_k':0},{'query':'Q','top_k':21},{'query':'Q','top_k':-1},{'query':'Q','top_k':True},
    {'query':'Q','top_k':1.5},{'query':'Q','top_k':'5'},{'query':'Q','workspace_id':'injected'}])
def test_search_validation_before_external_calls(search_app,body):
    app,path,_,qdrant,sdk=search_app
    assert app[0].post(path+'/search',json=body,headers=app[3]).status_code==422
    sdk.embed.assert_not_called();assert not qdrant.calls


@integration
def test_empty_index_and_empty_vector_results_default_and_max_top_k(search_app):
    app,path,_,qdrant,sdk=search_app;http,_,_,headers=app
    assert http.post(path+'/search',json={'query':'Question'},headers=headers).json()=={'query':'Question','top_k':5,'items':[]}
    sdk.embed.assert_not_called();assert not qdrant.calls
    add_document(search_app)
    assert http.post(path+'/search',json={'query':'Question','top_k':20},headers=headers).json()['items']==[]
    assert qdrant.calls[0]['limit']==50


@integration
def test_scope_and_payload_defense_against_foreign_or_stale_chunks(search_app):
    app,path,_,qdrant,_=search_app;http,_,_,headers=app
    source=add_document(search_app)
    valid=add_point(search_app,source,0.6)
    add_point(search_app,source,0.99,'FOREIGN',workspace_id='foreign')
    add_point(search_app,source,0.98,'FOREIGN BASE',knowledge_base_id='foreign')
    add_point(search_app,source,0.97,'DELETED',document_id='deleted')
    add_point(search_app,source,0.96,'STALE',index_job_id='previous-generation')
    add_point(search_app,source,0.95,'WRONG MODEL',embedding_model='other-model')
    qdrant.ignore_filter=True  # Defense in depth even if vector backend ignores predicates.
    result=http.post(path+'/search',json={'query':'Q','top_k':20},headers=headers)
    assert result.status_code==200 and [hit['chunk_id'] for hit in result.json()['items']]==[valid.id]


@integration
def test_access_and_csrf_before_embeddings(search_app):
    app,path,_,qdrant,sdk=search_app;http,_,workspace,headers=app
    add_document(search_app)
    assert http.post(path+'/search',json={'query':'Q'},headers={**headers,'X-CSRF-Token':'wrong'}).status_code==403
    other_workspace=http.post('/workspaces',json={'name':'Other'},headers=headers).json()['id']
    assert http.post(path.replace(workspace,other_workspace)+'/search',json={'query':'Q'},headers=headers).status_code==404
    assert http.post(f'/workspaces/{workspace}/knowledge-bases/missing/search',json={'query':'Q'},headers=headers).status_code==404
    foreign=login(http,'search-other@example.com')
    assert http.post(path+'/search',json={'query':'Q'},headers=foreign).status_code==404
    http.cookies.clear()
    assert http.post(path+'/search',json={'query':'Q'},headers=HEADERS).status_code==401
    sdk.embed.assert_not_called();assert not qdrant.calls


@integration
@pytest.mark.parametrize('state',['uploaded','processing','failed','deleting','missing','new-generation'])
def test_documents_changed_during_search_are_not_returned(search_app,state):
    app,path,_,qdrant,_=search_app;http,_,_,headers=app
    source=add_document(search_app);add_point(search_app,source,0.8)
    async def change():
        documents=http.app.state.database.knowledge_documents
        if state=='missing':await documents.delete_one({'_id':source['id']})
        else:
            update={'index_job_id':'new'} if state=='new-generation' else {'storage_state':'deleting'} if state=='deleting' else {'status':state}
            await documents.update_one({'_id':source['id']},{'$set':update})
    qdrant.on_query=change
    assert http.post(path+'/search',json={'query':'Q'},headers=headers).json()['items']==[]


@integration
@pytest.mark.parametrize('service',['ollama','qdrant'])
def test_unavailable_services_return_safe_errors_without_retries(search_app,service):
    app,path,_,qdrant,sdk=search_app;http,_,_,headers=app
    add_document(search_app)
    if service=='ollama':sdk.embed.side_effect=ConnectionError('PRIVATE sensitive request')
    else:qdrant.error=httpx.ConnectError('PRIVATE sensitive request')
    result=http.post(path+'/search',json={'query':'Q'},headers=headers)
    assert result.status_code==503 and 'PRIVATE' not in result.text
    sdk.embed.assert_awaited_once()
    assert len(qdrant.calls)==(1 if service=='qdrant' else 0)


@integration
def test_large_index_partitions_filters_without_reembedding(search_app):
    app,path,kb,qdrant,sdk=search_app;http,inspect,workspace,headers=app
    documents=[]
    for number in range(129):
        documents.append({'_id':uuid4().hex,'workspace_id':workspace,'knowledge_base_id':kb['id'],
            'filename':f'Manual {number}.txt','status':'indexed','storage_state':'ready','index_stage':'completed',
            'index_job_id':uuid4().hex,'index_model':'mxbai-embed-large','index_collection':'knowledge_documents_v1'})
    inspect(lambda db:db.knowledge_documents.insert_many(documents))
    for number,document in enumerate(documents):
        add_point(search_app,{**document,'id':document['_id']},0.99 if number==128 else 0.5)
    result=http.post(path+'/search',json={'query':'Q','top_k':1},headers=headers)
    assert result.status_code==200 and result.json()['items'][0]['document_id']==documents[-1]['_id']
    assert len(qdrant.calls)==2;sdk.embed.assert_awaited_once()


@integration
def test_search_timeout_is_structured_and_does_not_retry(search_app):
    import asyncio
    app,path,_,qdrant,sdk=search_app;http,_,_,headers=app
    add_document(search_app)
    http.app.state.settings.knowledge_search_timeout_seconds=0.5
    async def slow(**kwargs):await asyncio.Event().wait()
    sdk.embed.side_effect=slow
    response=http.post(path+'/search',json={'query':'Q'},headers=headers)
    assert response.status_code==504 and 'время' in response.json()['detail']
    sdk.embed.assert_awaited_once();assert not qdrant.calls
