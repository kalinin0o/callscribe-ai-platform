from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Status = Literal["queued", "processing", "completed", "failed"]
Language = Literal["ru", "en", "de", "fr", "es", "it", "pt", "uk", "auto"]

class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str = Field(min_length=1, max_length=32767)

    @model_validator(mode="after")
    def ordered(self):
        if self.end < self.start or not self.text.strip():
            raise ValueError("Invalid audio segment")
        return self

class ASRResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str
    language: str
    segments: list[Segment] = Field(min_length=1, max_length=20000)
    provider: Literal["faster-whisper"] = "faster-whisper"
    device: Literal["cpu"] = "cpu"
    compute_type: Literal["int8"] = "int8"

class TranscriptionResponse(BaseModel):
    id: str
    workspace_id: str
    filename: str
    size: int
    content_type: str
    duration: float
    status: Status
    language: str
    model: str
    created_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    segment_count: int = 0
    attempts: int = 0
    last_analysis_id: str | None = None

class TranscriptionPage(BaseModel):
    items: list[TranscriptionResponse]
    total: int
    offset: int
    limit: int

class TranscriptResponse(BaseModel):
    transcription_id: str
    text: str
    segments: list[Segment]
    total_segments: int
    offset: int
    limit: int
    model: str
    language: str

class AnalyzeTranscript(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    provider: str = Field(default="mock", min_length=1, max_length=32)
    model: str = Field(default="mock-v1", min_length=1, max_length=128)

    @model_validator(mode="after")
    def question_not_blank(self):
        self.question = self.question.strip()
        if not self.question:
            raise ValueError("Question is required")
        return self
