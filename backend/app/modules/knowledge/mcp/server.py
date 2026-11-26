"""Official MCP SDK 2.x Streamable HTTP server in the existing backend."""
import asyncio
from dataclasses import dataclass, field
import json
import logging
import secrets
from time import monotonic
from contextlib import asynccontextmanager, nullcontext

from fastapi import HTTPException
from pydantic import ValidationError, SecretStr
from starlette.responses import JSONResponse
from starlette.requests import Request
from mcp.server.lowlevel import Server
from mcp.server.transport_security import TransportSecuritySettings
from mcp import types

from app.infrastructure.observability import ROOT, stage, request_trace
from app.modules.knowledge.agent.tools import KnowledgeTools, ListArgs, InfoArgs, DocumentList, SafeDocument, AgentLimitError
from app.modules.knowledge.schemas import KnowledgeSearchInput, KnowledgeSearchResponse

ARGUMENTS={'search_knowledge':KnowledgeSearchInput,'list_knowledge_documents':ListArgs,'get_document_info':InfoArgs}
RESULTS={'search_knowledge':KnowledgeSearchResponse,'list_knowledge_documents':DocumentList,'get_document_info':SafeDocument}
DESCRIPTIONS={'search_knowledge':'Search authorized knowledge passages.','list_knowledge_documents':'List authorized document metadata.',
    'get_document_info':'Get safe metadata for an authorized document.'}

@dataclass(repr=False)
class Capability:
    session_token: SecretStr
    owner: str
    workspace: str
    knowledge: str
    expires: float
    tools: KnowledgeTools
    observation: object = field(default=None,repr=False)

class ClosedMCP:
    def __init__(self,settings,authenticate,service_factory):
        self.settings,self.authenticate,self.service_factory=settings,authenticate,service_factory
        self.capabilities={}
        logging.getLogger("mcp").setLevel(logging.CRITICAL)
        self.server=Server('callscribe-knowledge',version='1',on_list_tools=self.list_tools,on_call_tool=self.call_tool)
        self.http=self.server.streamable_http_app(streamable_http_path='/mcp',stateless_http=True,json_response=True,
            max_request_body_size=16384,transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                allowed_hosts=['localhost','localhost:*','127.0.0.1','127.0.0.1:*','backend','backend:*'],allowed_origins=settings.csrf_allowed_origins))

    async def list_tools(self,context,params):
        return types.ListToolsResult(tools=[types.Tool(name=name,description=DESCRIPTIONS[name],input_schema=schema.model_json_schema(),
            output_schema=RESULTS[name].model_json_schema(),annotations=types.ToolAnnotations(read_only_hint=True,destructive_hint=False))
            for name,schema in ARGUMENTS.items()])

    async def call_tool(self,context,params):
        cap=context.request.state.knowledge_mcp
        token=ROOT.set(cap.observation)
        try:
            with (nullcontext() if cap.observation is not None else request_trace(self.settings,kind='mcp')):
                with stage('mcp_server',tool_name=params.name,results=0) as observation:
                    try:
                        if params.name not in ARGUMENTS:raise ValueError('Unknown tool')
                        args=ARGUMENTS[params.name].model_validate(params.arguments or {}).model_dump()
                        result=await cap.tools.invoke(params.name,args)
                        payload=result.model_dump(mode='json')
                        if len(json.dumps(payload,ensure_ascii=False).encode())>self.settings.mcp_max_result_bytes:
                            observation.update(error_type='provider_error')
                            return self.error('result_too_large')
                        observation.update(results=len(payload.get('items',[])) if 'items' in payload else 1)
                        return types.CallToolResult(content=[types.TextContent(type='text',text='Tool completed')],structured_content=payload)
                    except HTTPException as exc:
                        observation.update(error_type='http_4xx' if exc.status_code<500 else 'http_5xx')
                        return self.error({401:'unauthenticated',403:'forbidden',404:'not_found',504:'timeout'}.get(exc.status_code,'tool_error'))
                    except TimeoutError:
                        observation.update(error_type='timeout');return self.error('timeout')
                    except (ValidationError,ValueError,TypeError,KeyError,AgentLimitError):
                        observation.update(error_type='provider_error');return self.error('invalid_input')
                    except Exception:
                        observation.update(error_type='provider_error');return self.error('tool_error')
        finally:ROOT.reset(token)

    @staticmethod
    def error(code):
        return types.CallToolResult(is_error=True,content=[types.TextContent(type='text',text='MCP tool failed')],structured_content={'error':{'code':code}})

    @asynccontextmanager
    async def issue(self,session_token,workspace,owner,knowledge):
        # Only called by trusted backend code after ordinary HTTP session/CSRF validation.
        user,_=await self.authenticate(session_token)
        if user.get('_id',user.get('id'))!=owner:raise HTTPException(403,'MCP scope mismatch')
        service=self.service_factory()
        tools=KnowledgeTools(service,workspace,owner,knowledge,self.settings)
        await tools.require_base()
        now=monotonic()
        for key in [key for key,value in self.capabilities.items() if value.expires<=now]:self.capabilities.pop(key,None)
        if len(self.capabilities)>=128:raise HTTPException(503,'MCP capacity exceeded')
        key=secrets.token_urlsafe(32)
        cap=Capability(SecretStr(session_token),owner,workspace,knowledge,now+self.settings.agent_request_timeout_seconds+30,tools)
        self.capabilities[key]=cap
        try:yield key,cap
        finally:self.capabilities.pop(key,None)

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.http(scope,receive,send)
        request=Request(scope)
        try:
            if request.headers.get('origin') and request.headers['origin'] not in self.settings.csrf_allowed_origins:
                raise HTTPException(403,'MCP origin rejected')
            authorization=request.headers.get('authorization','')
            cap=self.capabilities.get(authorization[7:]) if authorization.startswith('Bearer ') and len(authorization)<=128 else None
            if cap is None or cap.expires<=monotonic():raise HTTPException(401,'MCP authentication required')
            async with asyncio.timeout(self.settings.mcp_timeout_seconds):
                user,_=await self.authenticate(cap.session_token.get_secret_value())
                if user.get('_id',user.get('id'))!=cap.owner:raise HTTPException(403,'MCP scope mismatch')
                await cap.tools.require_base()
        except HTTPException as exc:
            return await JSONResponse({'detail':'MCP access denied'},status_code=exc.status_code,headers={'Cache-Control':'no-store',**({'WWW-Authenticate':'Bearer'} if exc.status_code==401 else {})})(scope,receive,send)
        except Exception:
            return await JSONResponse({'detail':'MCP authorization unavailable'},status_code=503,headers={'Cache-Control':'no-store'})(scope,receive,send)
        scope.setdefault('state',{})['knowledge_mcp']=cap
        # No ambient cookie authentication; CSRF is handled by capability issuance, not MCP headers.
        async def private_send(message):
            if message['type']=='http.response.start':
                headers=[(key,value) for key,value in message.get('headers',[]) if key.lower()!=b'cache-control']
                message={**message,'headers':headers+[(b'cache-control',b'no-store'),(b'vary',b'Authorization')]}
            await send(message)
        await self.http(scope,receive,private_send)
