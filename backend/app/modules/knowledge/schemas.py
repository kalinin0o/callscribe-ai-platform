from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class KnowledgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)


class KnowledgePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Укажите название или описание; null не допускается")
        return self


class KnowledgeResponse(BaseModel):
    id: str
    workspace_id: str
    name: str
    description: str
    created_at: datetime
    updated_at: datetime
    deleting: bool = False


class KnowledgePage(BaseModel):
    items: list[KnowledgeResponse]
    total: int
    offset: int
    limit: int


class DocumentResponse(BaseModel):
    id: str
    workspace_id: str
    knowledge_base_id: str
    filename: str
    content_type: str
    size: int
    status: Literal["uploaded", "processing", "indexed", "failed"]
    created_at: datetime
    chunk_count: int = 0
    index_progress: int = 0
    index_model: str | None = None
    index_error: str | None = None
    index_started_at: datetime | None = None
    index_finished_at: datetime | None = None
    index_duration_seconds: float | None = None
    index_cleanup_pending: bool = False


class DocumentPage(BaseModel):
    items: list[DocumentResponse]
    total: int
    offset: int
    limit: int


class KnowledgeSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20, strict=True)


class KnowledgeSearchHit(BaseModel):
    document_id: str
    filename: str
    page_number: int | None = Field(default=None, ge=1)
    text: str
    score: float = Field(allow_inf_nan=False)
    chunk_id: str


class KnowledgeSearchResponse(BaseModel):
    query: str
    top_k: int
    items: list[KnowledgeSearchHit]


class RAGDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    answer: str = Field(min_length=1, max_length=4000)
    source_ids: list[str] = Field(max_length=20)
    insufficient_context: bool = Field(strict=True)


class RAGSource(BaseModel):
    source_id: str
    document_id: str
    filename: str
    page_number: int | None
    chunk_id: str
    text: str


class RAGResponse(BaseModel):
    answer: str
    sources: list[RAGSource]
    insufficient_context: bool
