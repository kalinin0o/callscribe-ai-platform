from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr = Field(max_length=254)
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return str(value).casefold()


class RegisterRequest(LoginRequest):
    password: SecretStr = Field(min_length=12, max_length=128)


class UserResponse(BaseModel):
    id: str
    email: str
    created_at: datetime


class SessionResponse(BaseModel):
    user: UserResponse
    csrf_token: str
