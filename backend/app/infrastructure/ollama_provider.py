"""Local Ollama adapter and metadata-only discovery; never pulls models or retries."""
import asyncio
import json
import logging
import re

import httpx
from ollama import AsyncClient, ResponseError
from pydantic import ValidationError

from app.config import Settings
from app.infrastructure.llm import LLMProviderError, ProviderDecision
from app.infrastructure.openai_provider import INSTRUCTIONS, PROMPT_VERSION
from app.modules.analyses.schemas import LLMDecision, TokenUsage
from app.modules.files.dialogue_models import Dialogue


def valid_local_model(name: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}", name)) and "cloud" not in name.casefold()


def sdk_client(settings: Settings, timeout: float) -> AsyncClient:
    # Server address is operator-controlled, never provided by the browser.
    logging.getLogger("ollama").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return AsyncClient(host=settings.ollama_base_url, timeout=timeout, trust_env=False,
        follow_redirects=False, transport=httpx.AsyncHTTPTransport(retries=0))


async def close_client(client: AsyncClient) -> None:
    # Official SDK currently exposes the underlying async transport via _client only.
    await client._client.aclose()


def safe_error(exc: Exception) -> LLMProviderError:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return LLMProviderError("timeout", "Истекло время ожидания Ollama; автоматический повтор отключён")
    if isinstance(exc, (ConnectionError, httpx.RequestError)):
        return LLMProviderError("connection", "Ollama недоступна: проверьте OLLAMA_BASE_URL, запуск сервера и доступ из Docker")
    if isinstance(exc, ResponseError):
        status = exc.status_code if isinstance(exc.status_code, int) else "unknown"
        return LLMProviderError("api_error", f"Ошибка Ollama API (HTTP {status}); автоматический повтор отключён")
    return LLMProviderError("invalid_response", "Ollama вернула некорректный структурированный ответ")


async def discover_ollama(settings: Settings, client: AsyncClient | None = None) -> dict:
    owns_client = client is None
    client = client if client is not None else sdk_client(settings, settings.ollama_discovery_timeout_seconds)
    try:
        async with asyncio.timeout(settings.ollama_discovery_timeout_seconds):
            tags = await client.list()  # GET /api/tags: metadata only, not inference.
            if len(tags.models) > 100:
                raise LLMProviderError("configuration", "Ollama: превышен лимит обнаружения 100 моделей")
            names = set()
            for entry in tags.models:
                name = entry.model
                if not name or not valid_local_model(name) or name in names:
                    continue
                # /api/show reads metadata without loading weights or generating tokens.
                info = await client.show(model=name)
                if "completion" in (info.capabilities or []):
                    names.add(name)
        models = [{"id": name, "configured": True, "paid": False, "reason": None,
                   "availability": "local"} for name in sorted(names)]
        return {"id": "ollama", "models": models,
            "reason": None if models else "Ollama: установленных локальных моделей с поддержкой completion нет"}
    except (TimeoutError, ConnectionError, httpx.RequestError, ResponseError, ValidationError, ValueError, TypeError, AttributeError, LLMProviderError) as exc:
        message = str(exc) if isinstance(exc, LLMProviderError) else str(safe_error(exc))
        return {"id": "ollama", "models": [], "reason": message}
    finally:
        if owns_client:
            await close_client(client)


class OllamaProvider:
    handler = "ollama-llm"
    prompt_version = PROMPT_VERSION

    def __init__(self, settings: Settings, *, model: str, client: AsyncClient | None = None):
        if not valid_local_model(model):
            raise LLMProviderError("configuration", "Недопустимое имя локальной модели Ollama")
        self.model, self.timeout, self.num_ctx = model, settings.ollama_timeout_seconds, settings.ollama_num_ctx
        self._owns_client = client is None
        self.client = client if client is not None else sdk_client(settings, self.timeout)
        self._semaphore = asyncio.Semaphore(1)

    async def close(self):
        if self._owns_client:
            await close_client(self.client)

    async def analyze_dialogue(self, question: str, dialogue: Dialogue) -> LLMDecision:
        if not question.strip():
            raise LLMProviderError("invalid_input", "Вопрос анализа не должен быть пустым")
        payload = json.dumps({"question": question, "messages": [
            {"role": item.role, "text": item.text} for item in dialogue.messages]}, ensure_ascii=False)
        schema = LLMDecision.model_json_schema()
        # Conservative UTF-8 byte bound prevents silently truncating long conversations.
        input_bound = len((INSTRUCTIONS + payload + json.dumps(schema)).encode("utf-8")) + 512
        if input_bound + 512 > self.num_ctx:
            raise LLMProviderError("context_limit", "Диалог может не поместиться в OLLAMA_NUM_CTX; обрезка запрещена. Увеличьте контекст с учётом памяти модели")
        details = {}
        try:
            async with asyncio.timeout(self.timeout), self._semaphore:
                response = await self.client.chat(model=self.model, stream=False,
                    messages=[{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": payload}],
                    format=schema, options={"temperature": 0, "num_predict": 512, "num_ctx": self.num_ctx})
            details["model"] = response.model or self.model
            if response.prompt_eval_count is not None and response.eval_count is not None:
                details["usage"] = TokenUsage(input_tokens=response.prompt_eval_count,
                    output_tokens=response.eval_count, total_tokens=response.prompt_eval_count + response.eval_count)
            if response.done is not True or response.done_reason not in {None, "stop"}:
                raise LLMProviderError("invalid_response", "Ollama не завершила структурированный ответ (возможно, достигнут лимит вывода)", **details)
            decision = LLMDecision.model_validate_json(response.message.content or "")
            if not decision.explanation.strip():
                raise ValueError("Empty explanation")
            return ProviderDecision(**decision.model_dump(), **details)
        except (TimeoutError, ConnectionError, httpx.RequestError, ResponseError) as exc:
            raise safe_error(exc) from None
        except (ValidationError, ValueError, TypeError, AttributeError):
            raise LLMProviderError("invalid_response", "Ollama вернула некорректный структурированный ответ", **details) from None
