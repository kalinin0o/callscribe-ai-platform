from pydantic import BaseModel, ConfigDict, Field, JsonValue


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str | None
    text: str = Field(min_length=1, max_length=32767)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class Dialogue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_id: str = Field(min_length=1, max_length=32767)
    messages: list[Message] = Field(min_length=1)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)
