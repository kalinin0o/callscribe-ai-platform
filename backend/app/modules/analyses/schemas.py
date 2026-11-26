from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

Category = Literal["yes", "no", "unknown"]


class LLMDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category
    explanation: str = Field(min_length=1, max_length=500)


class TokenUsage(BaseModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class DialogueResult(LLMDecision):
    dialogue_id: str
    external_id: str | None = None
    prompt_version: str | None = None
    provider: str | None = None
    model: str | None = None
    usage: TokenUsage | None = None


class AnalysisSummary(BaseModel):
    total_dialogues: int = Field(ge=0)
    counts: dict[Category, int]
    percentages: dict[Category, float]


Status = Literal["queued", "running", "succeeded", "failed"]


class AnalysisResume(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_uncertain_calls: bool = False


class AnalysisCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str = Field(min_length=1, max_length=128)
    provider: str = Field(default="mock", min_length=1, max_length=32)
    model: str = Field(default="mock-v1", min_length=1, max_length=128)
    question: str | None = Field(default=None, min_length=1, max_length=2000)

    @field_validator("question", mode="before")
    @classmethod
    def trim_question(cls, value):
        return value.strip() if isinstance(value, str) else value


class AnalysisAccepted(BaseModel):
    analysis_id: str
    status: Status = "queued"


class AnalysisResult(BaseModel):
    handler: Literal["local-test", "mock-llm", "openai-llm", "gemini-llm", "ollama-llm"]
    dialogues: int
    messages: int
    summary: AnalysisSummary | None = None


class AnalysisResponse(BaseModel):
    transcription_id: str | None = None
    provider: str | None = None
    model: str | None = None
    analysis_id: str
    uncertain_calls: bool = False
    workspace_id: str
    file_id: str
    file_name: str
    status: Status
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    progress: int = Field(ge=0, le=100)
    error: str | None
    question: str | None = None
    result: AnalysisResult | None


class AnalysisPage(BaseModel):
    items: list[AnalysisResponse]
    total: int
    offset: int
    limit: int


class DialogueResultPage(BaseModel):
    items: list[DialogueResult]
    total: int
    offset: int
    limit: int
    summary: AnalysisSummary | None
