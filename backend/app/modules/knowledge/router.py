from app.modules.knowledge.agent.service import AgentService
from app.modules.knowledge.agent.schemas import AgentResponse
import asyncio
from fastapi import HTTPException, APIRouter, Depends, File, Query, Request, Response, UploadFile
from app.modules.auth.dependencies import get_current_user, require_json
from app.modules.auth.schemas import UserResponse
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.knowledge.repository import KnowledgeRepository
from app.modules.knowledge.schemas import KnowledgeInput, KnowledgePatch, KnowledgeResponse, KnowledgePage, DocumentResponse, DocumentPage, KnowledgeSearchInput, KnowledgeSearchResponse
from app.modules.knowledge.service import KnowledgeService
from app.modules.knowledge.storage import KnowledgeStorage
from app.modules.knowledge.rag import RAGService
from app.modules.knowledge.schemas import RAGResponse

router = APIRouter(prefix="/workspaces/{workspace_id}/knowledge-bases", tags=["knowledge"])


def get_service(request: Request):
    return KnowledgeService(KnowledgeRepository(request.app.state.database), WorkspaceRepository(request.app.state.database),
        KnowledgeStorage(request.app.state.settings.knowledge_storage_root), request.app.state.settings)


@router.post("", response_model=KnowledgeResponse, status_code=201, dependencies=[Depends(require_json)])
async def create(workspace_id: str, data: KnowledgeInput, user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.create(workspace_id, user.id, data)


@router.get("", response_model=KnowledgePage)
async def list_bases(workspace_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.list(workspace_id, user.id, offset, limit)


@router.get("/{knowledge_id}", response_model=KnowledgeResponse)
async def get(workspace_id: str, knowledge_id: str, user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.get(workspace_id, user.id, knowledge_id)


@router.patch("/{knowledge_id}", response_model=KnowledgeResponse, dependencies=[Depends(require_json)])
async def update(workspace_id: str, knowledge_id: str, data: KnowledgePatch, user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.update(workspace_id, user.id, knowledge_id, data)


@router.delete("/{knowledge_id}", status_code=204)
async def delete(workspace_id: str, knowledge_id: str, user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    await service.delete(workspace_id, user.id, knowledge_id)
    return Response(status_code=204)


@router.get("/{knowledge_id}/documents", response_model=DocumentPage)
async def documents(workspace_id: str, knowledge_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.documents(workspace_id, user.id, knowledge_id, offset, limit)


@router.post("/{knowledge_id}/documents", response_model=DocumentResponse, status_code=201)
async def upload(workspace_id: str, knowledge_id: str, file: UploadFile = File(...),
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    try:
        return await service.upload(workspace_id, user.id, knowledge_id, file)
    finally:
        await file.close()


@router.delete("/{knowledge_id}/documents/{document_id}", status_code=204)
async def delete_document(workspace_id: str, knowledge_id: str, document_id: str,
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    await service.delete_document(workspace_id, user.id, knowledge_id, document_id)
    return Response(status_code=204)


@router.post("/{knowledge_id}/documents/{document_id}/index", response_model=DocumentResponse, status_code=202)
async def index_document(workspace_id: str, knowledge_id: str, document_id: str,
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.start_indexing(workspace_id, user.id, knowledge_id, document_id)


@router.get("/{knowledge_id}/documents/{document_id}/index", response_model=DocumentResponse)
async def index_status(workspace_id: str, knowledge_id: str, document_id: str,
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    return await service.index_status(workspace_id, user.id, knowledge_id, document_id)


@router.post("/{knowledge_id}/search", response_model=KnowledgeSearchResponse, dependencies=[Depends(require_json)])
async def search(workspace_id: str, knowledge_id: str, data: KnowledgeSearchInput, request: Request,
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    try:
        # Default budget returns a structured error before the reverse proxy's 60s timeout.
        async with asyncio.timeout(request.app.state.settings.knowledge_search_timeout_seconds):
            return await service.search(workspace_id, user.id, knowledge_id, data)
    except TimeoutError:
        raise HTTPException(504, "Превышено время семантического поиска; проверьте Ollama/Qdrant и повторите запрос вручную") from None


@router.post("/{knowledge_id}/ask", response_model=RAGResponse, dependencies=[Depends(require_json)])
async def ask(workspace_id: str, knowledge_id: str, data: KnowledgeSearchInput, request: Request,
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    try:
        async with asyncio.timeout(request.app.state.settings.rag_request_timeout_seconds):
            return await RAGService(service, request.app.state.settings).ask(workspace_id, user.id, knowledge_id, data)
    except TimeoutError:
        raise HTTPException(504, "Превышено время RAG-запроса; повторите вопрос вручную") from None


@router.post("/{knowledge_id}/agent/ask", response_model=AgentResponse, dependencies=[Depends(require_json)])
async def ask_agent(workspace_id: str, knowledge_id: str, data: KnowledgeSearchInput, request: Request,
    user: UserResponse = Depends(get_current_user), service=Depends(get_service)):
    settings=request.app.state.settings
    if settings.agent_tool_transport == "direct":
        return await AgentService(service, settings).ask(workspace_id, user.id, knowledge_id, data)
    if not settings.mcp_enabled:
        raise HTTPException(503, "MCP transport выбран, но MCP_ENABLED отключён; автоматический fallback запрещён")
    from app.modules.knowledge.mcp.client import mcp_tools
    async with mcp_tools(request.app.state.mcp_gateway,request.cookies.get(settings.session_cookie_name),service,
        workspace_id,user.id,knowledge_id,settings) as tools:
        return await AgentService(service,settings,tools_factory=lambda *args:tools).ask(workspace_id,user.id,knowledge_id,data)
