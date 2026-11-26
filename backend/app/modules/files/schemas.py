from datetime import datetime
from pydantic import BaseModel, JsonValue


class FileResponse(BaseModel):
    id: str
    workspace_id: str
    name: str
    size_bytes: int
    format: str
    row_count: int
    dialogue_count: int
    utterance_count: int
    created_at: datetime


class FilePage(BaseModel):
    items: list[FileResponse]
    total: int
    offset: int
    limit: int


class DialogueSummary(BaseModel):
    id: str
    external_id: str
    utterance_count: int


class DialoguePage(BaseModel):
    items: list[DialogueSummary]
    total: int
    offset: int
    limit: int


class UtteranceResponse(BaseModel):
    position: int
    role: str | None
    text: str
    metadata: dict[str, JsonValue] | None = None


class DialogueResponse(DialogueSummary):
    metadata: dict[str, JsonValue] | None = None
    utterances: list[UtteranceResponse]
    offset: int
    limit: int
