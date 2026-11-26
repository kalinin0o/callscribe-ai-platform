from typing import Literal, TypedDict
from pydantic import BaseModel, ConfigDict, Field
from app.modules.knowledge.schemas import KnowledgeSearchInput, KnowledgeSearchHit, RAGResponse, RAGSource

ToolName = Literal["search_knowledge", "get_document_info", "list_knowledge_documents"]
Operation = Literal["route_query", "retrieve_documents", "evaluate_context", "rewrite_query", "generate_answer", "finalize",
    "search_knowledge", "get_document_info", "list_knowledge_documents", "bounded_fallback"]

class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: ToolName
    args: dict

class Action(BaseModel):
    operation: Operation
    status: Literal["completed", "failed"]

class AgentError(BaseModel):
    code: Literal["timeout", "tool_error", "model_error", "invalid_response", "limit_exceeded", "sources_changed"]

class AgentResponse(RAGResponse):
    status: Literal["succeeded", "insufficient_context", "failed"]
    execution_mode: Literal["tool_calling", "bounded_fallback", "unknown"]
    actions: list[Action] = Field(max_length=32)
    retrieval_attempts: int = Field(ge=0, le=2)
    error: AgentError | None = None

class Evaluation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sufficient: bool = Field(strict=True)

class RewrittenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=1000)

class AgentState(TypedDict):
    original_question: str
    current_query: str
    actions: list[Action]
    found_sources: list[KnowledgeSearchHit]
    retrieval_attempts: int
    tool_results: list[dict]
    plan: list[ToolCall]
    route: Literal["documents", "metadata", "abstain"]
    sufficient: bool
    status: Literal["running", "succeeded", "insufficient_context", "failed"]
    final_answer: str
    sources: list[RAGSource]
    error: AgentError | None
    execution_mode: Literal["tool_calling", "bounded_fallback", "unknown"]
