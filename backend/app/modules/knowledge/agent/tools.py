"""Tools close over trusted server authorization; LLM arguments never contain scope."""
import asyncio
from pydantic import BaseModel, ConfigDict, Field
from langchain_core.tools import StructuredTool
from langsmith.run_helpers import tracing_context
from fastapi import HTTPException
from app.infrastructure.observability import stage
from app.modules.knowledge.schemas import KnowledgeSearchInput, KnowledgeSearchResponse

class ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offset: int = Field(default=0, ge=0, le=10000, strict=True)
    limit: int = Field(default=10, ge=1, le=20, strict=True)

class InfoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(pattern=r"^[0-9a-f]{32}$")

class SafeDocument(BaseModel):
    id: str
    filename: str
    status: str
    size: int
    chunk_count: int = 0

class DocumentList(BaseModel):
    items: list[SafeDocument]
    total: int

class AgentLimitError(ValueError):pass

class KnowledgeTools:
    def __init__(self, service, workspace, owner, knowledge, settings):
        self.service, self.workspace, self.owner, self.knowledge = service, workspace, owner, knowledge
        self.settings, self.search_calls, self.calls = settings, 0, 0
        self.tools = {
            "search_knowledge": StructuredTool.from_function(name="search_knowledge", description="Search document passages in the current knowledge base. Use for questions about document facts.", args_schema=KnowledgeSearchInput, coroutine=self.search),
            "get_document_info": StructuredTool.from_function(name="get_document_info", description="Get safe metadata for a known document ID in the current knowledge base. Never guess IDs.", args_schema=InfoArgs, coroutine=self.info),
            "list_knowledge_documents": StructuredTool.from_function(name="list_knowledge_documents", description="List available document metadata in the current knowledge base, with pagination. No document text.", args_schema=ListArgs, coroutine=self.list),
        }

    async def require_base(self):
        base = await self.service.require_base(self.workspace, self.owner, self.knowledge)
        if base["state"] != "active":raise HTTPException(409, "База знаний удаляется")

    async def search(self, query: str, top_k: int = 5) -> KnowledgeSearchResponse:
        await self.require_base()
        if self.search_calls >= 2:raise AgentLimitError("Search limit")
        self.search_calls += 1
        return await self.service.search(self.workspace, self.owner, self.knowledge, KnowledgeSearchInput(query=query, top_k=top_k))

    async def info(self, document_id: str) -> SafeDocument:
        await self.require_base()
        document = await self.service.repository.get_document(self.workspace, self.knowledge, document_id)
        if document is None or document.get("storage_state") != "ready":raise HTTPException(404, "Ресурс не найден")
        return SafeDocument(id=document["_id"], **{field:document.get(field,0) for field in ('filename','status','size','chunk_count')})

    async def list(self, offset: int = 0, limit: int = 10) -> DocumentList:
        await self.require_base()
        page = await self.service.documents(self.workspace, self.owner, self.knowledge, offset, limit)
        return DocumentList(items=[SafeDocument.model_validate(item.model_dump()) for item in page.items], total=page.total)

    async def invoke(self, name: str, arguments: dict):
        if name not in self.tools or self.calls >= 6:raise AgentLimitError("Tool limit")
        self.calls += 1
        with stage("agent_tool", tool_name=name, tool_calls=self.calls, retrieval_attempts=self.search_calls) as observation:
            try:
                with tracing_context(enabled=False):
                    async with asyncio.timeout(self.settings.agent_tool_timeout_seconds):
                        return await self.tools[name].ainvoke(arguments, config={"callbacks":[]})
            finally:
                observation.update(retrieval_attempts=self.search_calls)
