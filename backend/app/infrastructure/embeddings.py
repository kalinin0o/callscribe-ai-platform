"""Embedding contract independent from LLMProvider; no generation or automatic pulls."""
import asyncio
import math
from typing import Protocol
import httpx
from ollama import AsyncClient, ResponseError
from app.config import Settings
from app.infrastructure.ollama_provider import sdk_client, close_client
from app.modules.knowledge.index_errors import IndexingError

DIMENSIONS = 1024


class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class OllamaEmbeddingProvider:
    def __init__(self, settings: Settings, model: str | None = None, client: AsyncClient | None = None):
        self.model = model or settings.embedding_model
        self.timeout = settings.embedding_timeout_seconds
        self.client = client if client is not None else sdk_client(settings, self.timeout)
        self.owns_client = client is None

    async def close(self):
        if self.owns_client:
            await close_client(self.client)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts or any(not text.strip() for text in texts):
            raise IndexingError("Нельзя индексировать пустой текст")
        try:
            async with asyncio.timeout(self.timeout):
                result = await self.client.embed(model=self.model, input=texts, truncate=False)
            vectors = result.embeddings
            if len(vectors) != len(texts) or any(len(v) != DIMENSIONS or any(not math.isfinite(x) for x in v) for v in vectors):
                raise IndexingError("Embedding-модель должна возвращать конечные векторы размерности 1024")
            return vectors
        except (TimeoutError, httpx.TimeoutException):
            raise IndexingError("Истекло время ожидания Ollama embeddings; повтор отключён") from None
        except (ConnectionError, httpx.RequestError):
            raise IndexingError("Ollama embeddings недоступна: проверьте OLLAMA_BASE_URL") from None
        except ResponseError as exc:
            if exc.status_code == 404:
                raise IndexingError("Embedding-модель не установлена в Ollama; автоматическое скачивание отключено") from None
            raise IndexingError("Ollama отклонила embedding-запрос; проверьте модель и размер чанка (обрезка отключена)") from None
        except (ValueError, TypeError, AttributeError):
            raise IndexingError("Некорректный ответ Ollama embeddings") from None
