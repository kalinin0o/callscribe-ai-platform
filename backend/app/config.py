import logging
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore",
    )
    mongodb_uri: SecretStr = SecretStr("mongodb://127.0.0.1:27018")
    mongodb_database: str = Field(default="callscribe", min_length=1)
    mongodb_timeout_ms: int = Field(default=5000, ge=100, le=60000)
    storage_root: Path = Path("storage")
    transcription_storage_root: Path = Path("audio_storage")
    asr_model_cache: Path = Path("model_cache/whisper")
    asr_model: Literal["base", "small"] = "base"
    asr_language: Literal["ru", "en", "de", "fr", "es", "it", "pt", "uk", "auto"] = "ru"
    asr_cpu_threads: int = Field(default=4, ge=1, le=16)
    asr_timeout_seconds: float = Field(default=1800, ge=1, le=14400)
    asr_max_attempts: int = Field(default=2, ge=1, le=3)
    asr_max_active_per_user: int = Field(default=2, ge=1, le=10)
    max_audio_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    max_audio_duration_seconds: float = Field(default=7200, ge=1, le=14400)
    asr_max_text_chars: int = Field(default=500000, ge=1000, le=1000000)
    asr_max_segments: int = Field(default=10000, ge=1, le=20000)
    knowledge_storage_root: Path = Path("knowledge_storage")
    qdrant_url: str = "http://qdrant:6333"
    qdrant_collection: str = Field(default="knowledge_documents_v1", pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    qdrant_timeout_seconds: float = Field(default=10, gt=0, le=120)
    embedding_model: Literal["mxbai-embed-large", "mxbai-embed-large:latest"] = "mxbai-embed-large"
    embedding_timeout_seconds: float = Field(default=180, gt=0, le=1800)
    langfuse_enabled: bool = False
    langfuse_base_url: str = "https://cloud.langfuse.com"
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_timeout_seconds: int = Field(default=2, ge=1, le=10)
    mcp_enabled: bool = False
    agent_tool_transport: Literal["direct", "mcp"] = "direct"
    mcp_timeout_seconds: float = Field(default=55, gt=0, le=300)
    mcp_max_result_bytes: int = Field(default=262144, ge=4096, le=1048576)
    agent_request_timeout_seconds: float = Field(default=300, gt=0, le=900)
    agent_tool_timeout_seconds: float = Field(default=50, gt=0, le=300)
    agent_llm_timeout_seconds: float = Field(default=60, gt=0, le=300)
    rag_model: Literal["qwen2.5:7b"] = "qwen2.5:7b"
    rag_timeout_seconds: float = Field(default=90, gt=0, le=600)
    rag_request_timeout_seconds: float = Field(default=150, gt=0, le=1800)
    rag_max_context_chars: int = Field(default=6000, ge=512, le=20000)
    rag_max_output_tokens: int = Field(default=768, ge=128, le=2048)
    knowledge_search_candidates: int = Field(default=50, ge=20, le=200)
    knowledge_search_timeout_seconds: float = Field(default=50, gt=0, le=300)
    knowledge_index_timeout_seconds: float = Field(default=3600, ge=1, le=14400)
    knowledge_chunk_size: int = Field(default=512, ge=64, le=4096)
    knowledge_chunk_overlap: int = Field(default=64, ge=0, le=1024)
    knowledge_embedding_batch_size: int = Field(default=8, ge=1, le=32)
    knowledge_max_text_chars: int = Field(default=2000000, ge=1000, le=10000000)
    knowledge_max_chunks: int = Field(default=10000, ge=1, le=50000)
    max_knowledge_unpacked_bytes: int = Field(default=64 * 1024 * 1024, ge=1024, le=256 * 1024 * 1024)
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1, le=50 * 1024 * 1024)
    max_excel_rows: int = Field(default=10000, ge=1, le=100000)
    max_xlsx_unpacked_bytes: int = Field(default=64 * 1024 * 1024, ge=1024, le=256 * 1024 * 1024)
    llm_provider_mock: bool = True
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    gemeni_api_key: SecretStr | None = Field(default=None, exclude=True)
    openai_model: str = Field(default="gpt-4.1-mini", min_length=1, max_length=200, pattern=r"^\S+$")
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_timeout_seconds: float = Field(default=180, gt=0, le=1800)
    ollama_discovery_timeout_seconds: float = Field(default=5, gt=0, le=30)
    ollama_num_ctx: int = Field(default=8192, ge=4096, le=131072)
    llm_timeout_seconds: float = Field(default=30, gt=0, le=300)
    worker_poll_seconds: float = Field(default=1, gt=0, le=10)
    worker_lease_seconds: float = Field(default=30, ge=1, le=300)
    worker_heartbeat_seconds: float = Field(default=5, gt=0, le=60)
    analysis_max_active_per_user: int = Field(default=3, ge=1, le=20)
    analysis_max_dialogues: int = Field(default=10000, ge=1, le=100000)
    analysis_max_input_bytes: int = Field(default=20000000, ge=1024)
    analysis_max_dialogue_bytes: int = Field(default=500000, ge=1024)
    analysis_recovery_grace_seconds: int = Field(default=3600, ge=60)
    analysis_timeout_seconds: float = Field(default=120, ge=0.05, le=3600)
    session_cookie_name: str = Field(default="callscribe_session", pattern=r"^[a-zA-Z0-9_-]+$")
    session_cookie_secure: bool = False
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_lifetime_seconds: int = Field(default=86400, ge=60, le=2592000)
    csrf_allowed_origins: list[str] = ["http://127.0.0.1:5174", "http://localhost:5174"]

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
            raise ValueError("OLLAMA_BASE_URL must be an http(s) server origin without credentials")
        return value.rstrip("/")

    @field_validator("csrf_allowed_origins")
    @classmethod
    def validate_origins(cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError("At least one trusted origin is required")
        for value in values:
            parsed = urlsplit(value)
            if (parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path
                    or parsed.query or parsed.fragment or parsed.username or parsed.password
                    or "*" in value):
                raise ValueError("CSRF origins must be exact http(s) origins without a trailing slash")
        return values

    @model_validator(mode="after")
    def validate_cookie(self):
        if self.gemeni_api_key and self.gemeni_api_key.get_secret_value().strip():
            logging.getLogger(__name__).warning("GEMENI_API_KEY устарела; используйте GEMINI_API_KEY (имеет приоритет)")
        if self.gemini_api_key is None or not self.gemini_api_key.get_secret_value().strip():
            self.gemini_api_key = self.gemeni_api_key
        if self.knowledge_chunk_overlap >= self.knowledge_chunk_size:
            raise ValueError("Knowledge chunk overlap must be smaller than chunk size")
        if self.session_cookie_samesite == "none" and not self.session_cookie_secure:
            raise ValueError("SameSite=None requires Secure cookies")
        if self.worker_heartbeat_seconds >= self.worker_lease_seconds / 2:
            raise ValueError("Worker heartbeat must be less than half of the lease")
        return self
