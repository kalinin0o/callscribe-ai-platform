"""Real MCP SDK client. Fixed in-process HTTP target, no LLM-selected URLs."""
from contextlib import asynccontextmanager
import asyncio
import json
import httpx2
from fastapi import HTTPException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from app.infrastructure.observability import ROOT, stage
from app.modules.knowledge.agent.tools import KnowledgeTools, AgentLimitError
from .server import ARGUMENTS, RESULTS


def protocol_error(error):
    if isinstance(error,HTTPException):return error
    if isinstance(error,httpx2.HTTPStatusError) and error.response.status_code in {401,403,404}:
        return HTTPException(error.response.status_code,'MCP access denied')
    for child in getattr(error,'exceptions',[]):
        found=protocol_error(child)
        if found.status_code in {401,403,404}:return found
    return HTTPException(504 if isinstance(error,TimeoutError) else 503,'MCP unavailable; automatic direct fallback disabled')

class MCPKnowledgeTools(KnowledgeTools):
    def __init__(self,service,workspace,owner,knowledge,settings,session,capability,http_status):
        super().__init__(service,workspace,owner,knowledge,settings)
        self.session,self.capability,self.http_status=session,capability,http_status

    async def remote(self,name,args):
        arguments=ARGUMENTS[name].model_validate(args).model_dump()
        self.capability.observation=ROOT.get()
        self.http_status['auth']=None
        with stage('mcp_client',tool_name=name,results=0) as observation:
            try:
                async with asyncio.timeout(self.settings.mcp_timeout_seconds):
                    result=await self.session.call_tool(name,arguments,read_timeout_seconds=self.settings.mcp_timeout_seconds)
                if result.is_error:
                    code=(result.structured_content or {}).get('error',{}).get('code','tool_error')
                    raise HTTPException({'unauthenticated':401,'forbidden':403,'not_found':404,'invalid_input':422,'timeout':504}.get(code,503),'MCP tool failed')
                payload=result.structured_content
                if payload is None or len(json.dumps(payload,ensure_ascii=False).encode())>self.settings.mcp_max_result_bytes:
                    raise HTTPException(503,'MCP invalid result')
                value=RESULTS[name].model_validate(payload)
                observation.update(results=len(value.items) if hasattr(value,'items') else 1)
                return value
            except Exception as exc:
                if self.http_status['auth'] is not None:raise HTTPException(self.http_status['auth'],'MCP access denied') from None
                raise protocol_error(exc) from None

    async def search(self,query,top_k=5):
        if self.search_calls>=2:raise AgentLimitError('Search limit')
        self.search_calls+=1
        return await self.remote('search_knowledge',{'query':query,'top_k':top_k})
    async def list(self,offset=0,limit=10):return await self.remote('list_knowledge_documents',{'offset':offset,'limit':limit})
    async def info(self,document_id):return await self.remote('get_document_info',{'document_id':document_id})


@asynccontextmanager
async def mcp_tools(gateway,session_token,service,workspace,owner,knowledge,settings):
    async with gateway.issue(session_token,workspace,owner,knowledge) as (bearer,cap):
        http_status={'auth':None}
        body_error=None
        async def record_status(response):
            if response.status_code in {401,403,404}:http_status['auth']=response.status_code
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=gateway,raise_app_exceptions=False),base_url='http://localhost',
            headers={'Authorization':'Bearer '+bearer},timeout=settings.mcp_timeout_seconds,trust_env=False,follow_redirects=False,event_hooks={'response':[record_status]}) as http:
            try:
                async with streamable_http_client('http://localhost/mcp',http_client=http,terminate_on_close=False) as (read,write):
                    async with ClientSession(read,write,read_timeout_seconds=settings.mcp_timeout_seconds) as session:
                        async with asyncio.timeout(settings.mcp_timeout_seconds):
                            await session.initialize()
                            listed=await session.list_tools()
                        discovered={item.name:item for item in listed.tools}
                        if set(discovered)!=set(ARGUMENTS) or listed.next_cursor:
                            raise HTTPException(503,'Unexpected MCP tool set')
                        for name,schema in ARGUMENTS.items():
                            if discovered[name].input_schema!=schema.model_json_schema() or discovered[name].output_schema!=RESULTS[name].model_json_schema():
                                raise HTTPException(503,'Unexpected MCP schema')
                        try:
                            yield MCPKnowledgeTools(service,workspace,owner,knowledge,settings,session,cap,http_status)
                        except BaseException as exc:
                            body_error=exc
                            raise
            except Exception as exc:
                if body_error is not None:raise body_error from None
                if http_status['auth'] is not None:raise HTTPException(http_status['auth'],'MCP access denied') from None
                raise protocol_error(exc) from None
