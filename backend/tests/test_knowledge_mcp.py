import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
from fastapi import HTTPException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from app.config import Settings
from app.modules.knowledge.mcp.server import ClosedMCP, ARGUMENTS
from app.modules.knowledge.mcp.client import mcp_tools
from app.modules.knowledge.agent.service import AgentService
from app.modules.knowledge.agent.tools import SafeDocument
from app.modules.knowledge.schemas import KnowledgeSearchInput
from test_knowledge_evaluation import FakeKnowledge, no_network
from test_knowledge_agent import Model

ORIGINAL_HTTPX2_SEND=httpx2.AsyncHTTPTransport.handle_async_request

SESSION='synthetic-session-not-a-real-secret'
ID='a'*32

def configuration(**kwargs):return Settings(_env_file=None,mcp_enabled=True,**kwargs)

def setup(**kwargs):
    service=FakeKnowledge()
    async def base(workspace,owner,knowledge):
        if (workspace,owner,knowledge)!=('ws','owner','kb'):raise HTTPException(404,'PRIVATE scope')
        return {'state':'active'}
    service.require_base=base
    service.documents=AsyncMock(return_value=SimpleNamespace(items=[SafeDocument(id=ID,filename='Manual.pdf',status='indexed',size=3)],total=1))
    service.repository.get_document=AsyncMock(return_value={'_id':ID,'filename':'Manual.pdf','status':'indexed','size':3,'chunk_count':2,'storage_state':'ready','private_path':'PRIVATE'})
    async def auth(token):
        if token!=SESSION:raise HTTPException(401,'PRIVATE token invalid')
        return {'_id':'owner'},{'user_id':'owner'}
    gateway=ClosedMCP(configuration(**kwargs),auth,lambda:service)
    return gateway,service

@asynccontextmanager
async def protocol(gateway,bearer=None):
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway),base_url='http://localhost',headers={'Authorization':'Bearer '+bearer} if bearer else {}) as http:
        async with streamable_http_client('http://localhost/mcp',http_client=http,terminate_on_close=False) as (read,write):
            async with ClientSession(read,write,read_timeout_seconds=3) as session:
                yield session


def test_real_protocol_initialization_list_and_call_no_models():
    async def execute():
        gateway,service=setup()
        async with gateway.http.router.lifespan_context(gateway.http):
            async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
                async with protocol(gateway,bearer) as session:
                    info=await session.initialize()
                    assert info.server_info.name=='callscribe-knowledge'
                    listed=await session.list_tools()
                    assert {item.name for item in listed.tools}==set(ARGUMENTS)
                    for item in listed.tools:
                        assert not {'workspace_id','owner_id','knowledge_id'} & item.input_schema['properties'].keys()
                    found=await session.call_tool('search_knowledge',{'query':'Question','top_k':5})
                    assert not found.is_error and found.structured_content['items'][0]['document_id']=='runtime-document'
                    docs=await session.call_tool('list_knowledge_documents',{})
                    assert docs.structured_content['total']==1
                    info=await session.call_tool('get_document_info',{'document_id':ID})
                    assert 'PRIVATE' not in json.dumps(info.structured_content)
                    assert service.calls==1
        assert not gateway.capabilities
    asyncio.run(execute())


def test_raw_mcp_denies_anonymous_cookie_and_invalid_capability():
    async def execute():
        gateway,_=setup()
        async with gateway.http.router.lifespan_context(gateway.http):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway),base_url='http://localhost') as http:
                for method in ('POST','GET','DELETE'):
                    for headers in ({},{'Cookie':'callscribe_session='+SESSION},{'Authorization':'Bearer bad'}):
                        response=await http.request(method,'/mcp',headers=headers)
                        assert response.status_code==401 and 'PRIVATE' not in response.text and SESSION not in response.text
    asyncio.run(execute())


def test_each_request_revalidates_session_and_scope():
    async def execute():
        gateway,service=setup()
        auth=gateway.authenticate
        gateway.authenticate=AsyncMock(side_effect=auth)
        async with gateway.http.router.lifespan_context(gateway.http):
            async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
                async with protocol(gateway,bearer) as session:
                    await session.initialize();await session.list_tools()
                assert gateway.authenticate.await_count>=3
                gateway.authenticate=AsyncMock(side_effect=HTTPException(401,'PRIVATE revoked'))
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway),base_url='http://localhost') as http:
                    response=await http.post('/mcp',headers={'Authorization':'Bearer '+bearer})
                    assert response.status_code==401
                assert service.calls==0
            with pytest.raises(HTTPException):
                async with gateway.issue(SESSION,'ws','foreign','kb'):pass
    asyncio.run(execute())


def test_scope_parameters_invalid_tools_and_result_limits_are_safe():
    async def execute():
        gateway,service=setup(mcp_max_result_bytes=4096)
        async with gateway.http.router.lifespan_context(gateway.http):
            async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
                async with protocol(gateway,bearer) as session:
                    await session.initialize()
                    result=await session.call_tool('search_knowledge',{'query':'Q','owner_id':'PRIVATE foreign'})
                    assert result.is_error and 'PRIVATE' not in str(result)
                    assert service.calls==0
                    service.hits[0].text='PRIVATE source '*1000
                    result=await session.call_tool('search_knowledge',{'query':'Q'})
                    assert result.is_error and result.structured_content['error']['code']=='result_too_large'
                    assert 'PRIVATE' not in str(result)
                    result=await session.call_tool('run_shell',{'command':'PRIVATE'})
                    assert result.is_error and 'PRIVATE' not in str(result)
    asyncio.run(execute())


def test_mcp_client_drives_existing_langgraph_no_direct_search_fallback():
    async def execute():
        gateway,service=setup()
        async with gateway.http.router.lifespan_context(gateway.http):
            async with mcp_tools(gateway,SESSION,service,'ws','owner','kb',gateway.settings) as tools:
                model=Model()
                agent=AgentService(service,gateway.settings,model_factory=lambda settings:model,tools_factory=lambda *args:tools)
                result=await agent.ask('ws','owner','kb',KnowledgeSearchInput(query='Question'))
                assert result.status=='succeeded' and result.retrieval_attempts==1 and service.calls==1
                assert tools.calls==1 and tools.search_calls==1 and model.calls.count('answer')==1
        assert not gateway.capabilities
    asyncio.run(execute())


def test_capability_cannot_change_owner_or_base_and_rejects_bad_origin():
    async def execute():
        gateway,_=setup()
        for workspace,owner,knowledge,status in [('ws','foreign','kb',403),('foreign','owner','kb',404),('ws','owner','foreign',404)]:
            with pytest.raises(HTTPException) as caught:
                async with gateway.issue(SESSION,workspace,owner,knowledge):pass
            assert caught.value.status_code==status
        async with gateway.http.router.lifespan_context(gateway.http):
            async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway),base_url='http://localhost') as http:
                    response=await http.post('/mcp',headers={'Authorization':'Bearer '+bearer,'Origin':'https://evil.invalid'})
                    assert response.status_code==403
                    cap.expires=0
                    response=await http.post('/mcp',headers={'Authorization':'Bearer '+bearer})
                    assert response.status_code==401
    asyncio.run(execute())


def test_mcp_errors_no_direct_fallback_and_langfuse_private(monkeypatch):
    from test_langfuse_observability import Client
    from app.infrastructure import observability as obs
    client=Client();monkeypatch.setattr(obs,'get_client',lambda settings:client)
    async def execute():
        gateway,service=setup()
        async with gateway.http.router.lifespan_context(gateway.http):
            async with mcp_tools(gateway,SESSION,service,'ws','owner','kb',gateway.settings) as tools:
                with obs.request_trace(gateway.settings,kind='agent'):
                    result=await tools.invoke('list_knowledge_documents',{})
                    assert result.total==1
                gateway.authenticate=AsyncMock(side_effect=HTTPException(401,'PRIVATE revoked'))
                with pytest.raises(HTTPException) as caught:await tools.invoke('search_knowledge',{'query':'PRIVATE Question'})
                assert caught.value.status_code==401 and service.calls==0
        assert not gateway.capabilities
    asyncio.run(execute())
    names={span.name for span in client.spans}
    assert 'knowledge.mcp.client' in names and 'knowledge.mcp.server' in names
    serialized=json.dumps([span.values for span in client.spans])
    assert SESSION not in serialized and 'PRIVATE' not in serialized and 'Manual.pdf' not in serialized


def test_real_tcp_protocol_exchange(monkeypatch):
    """Actual SDK -> TCP -> uvicorn -> SDK; only synthetic services, no models."""
    import socket
    import uvicorn
    async def network(self,request):
        assert request.url.host=='127.0.0.1'
        return await ORIGINAL_HTTPX2_SEND(self,request)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport,'handle_async_request',network)
    async def execute():
        gateway,service=setup()
        sock=socket.socket();sock.bind(('127.0.0.1',0));sock.setblocking(False)
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(gateway,host='127.0.0.1',port=port,log_level='critical',access_log=False))
        task=asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():await task
                    await asyncio.sleep(0.01)
            async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
                async with httpx2.AsyncClient(headers={'Authorization':'Bearer '+bearer},trust_env=False) as http:
                    async with streamable_http_client(f'http://127.0.0.1:{port}/mcp',http_client=http,terminate_on_close=False) as (read,write):
                        async with ClientSession(read,write,read_timeout_seconds=3) as session:
                            info=await session.initialize();listed=await session.list_tools()
                            result=await session.call_tool('list_knowledge_documents',{})
                            assert info.server_info.name=='callscribe-knowledge' and len(listed.tools)==3
                            assert not result.is_error and result.structured_content['total']==1
        finally:
            server.should_exit=True
            await asyncio.wait_for(task,5)
            sock.close()
    asyncio.run(execute())


from test_knowledge_search import search_app, add_document, add_point
from test_knowledge import knowledge_app, integration, HEADERS
from test_knowledge_agent import Model

@pytest.fixture
def mcp_env(monkeypatch):
    monkeypatch.setenv('MCP_ENABLED','true')
    monkeypatch.setenv('AGENT_TOOL_TRANSPORT','mcp')

@pytest.fixture
def mcp_http_app(mcp_env,search_app):return search_app

@integration
def test_mounted_server_and_authenticated_agent_mcp_mode(mcp_http_app,monkeypatch):
    app,path,_,qdrant,embedding=mcp_http_app;http,_,_,headers=app
    gateway=http.app.state.mcp_gateway
    document=add_document(mcp_http_app,'Manual.pdf');add_point(mcp_http_app,document,0.8,'Synthetic technical text')
    monkeypatch.setattr('app.modules.knowledge.agent.service.AgentModel',lambda settings:Model())
    response=http.post(path+'/agent/ask',json={'query':'Question'},headers=headers)
    assert response.status_code==200 and response.json()['status']=='succeeded'
    assert len(qdrant.calls)==1 and not gateway.capabilities
    assert http.post('/internal/mcp',json={},headers={}).status_code==401
    assert http.post('/internal/mcp',json={},headers=headers).status_code==401
    # Existing CSRF is still required on the browser-facing agent endpoint.
    assert http.post(path+'/agent/ask',json={'query':'Question'},headers={**headers,'X-CSRF-Token':'bad'}).status_code==403
    # Direct is an explicit operator choice, never an automatic auth fallback.
    http.app.state.settings.agent_tool_transport='direct'
    assert http.post(path+'/agent/ask',json={'query':'Question'},headers=headers).json()['status']=='succeeded'
    assert len(qdrant.calls)==2
    http.app.state.settings.agent_tool_transport='mcp'
    http.app.state.settings.mcp_enabled=False
    assert http.post(path+'/agent/ask',json={'query':'Question'},headers=headers).status_code==503
    assert len(qdrant.calls)==2


def test_server_tool_failure_and_unavailability_never_run_direct_fallback():
    async def execute():
        gateway,service=setup()
        service.error=HTTPException(503,'PRIVATE server error')
        async with gateway.http.router.lifespan_context(gateway.http):
            async with mcp_tools(gateway,SESSION,service,'ws','owner','kb',gateway.settings) as tools:
                with pytest.raises(HTTPException) as caught:await tools.invoke('search_knowledge',{'query':'Q'})
                assert caught.value.status_code==503 and 'PRIVATE' not in str(caught.value)
                assert service.calls==1
                gateway.authenticate=AsyncMock(side_effect=RuntimeError('PRIVATE database error'))
                with pytest.raises(HTTPException) as caught:await tools.invoke('search_knowledge',{'query':'Q'})
                assert caught.value.status_code==503 and service.calls==1
        assert not gateway.capabilities
    asyncio.run(execute())


def test_request_limits_keep_credentials_out_of_capability_repr():
    async def execute():
        gateway,_=setup()
        async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
            assert SESSION not in repr(cap) and bearer not in repr(cap)
    asyncio.run(execute())


def test_authenticated_mcp_responses_are_not_shared_cacheable():
    async def execute():
        gateway,_=setup()
        async with gateway.http.router.lifespan_context(gateway.http):
            async with gateway.issue(SESSION,'ws','owner','kb') as (bearer,cap):
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway),base_url='http://localhost') as http:
                    response=await http.post('/mcp',headers={'Authorization':'Bearer '+bearer,'Accept':'application/json, text/event-stream'},
                        json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25','capabilities':{},'clientInfo':{'name':'test','version':'1'}}})
                    assert response.status_code==200 and response.headers['Cache-Control']=='no-store'
                    assert 'Authorization' in response.headers['Vary']
    asyncio.run(execute())
