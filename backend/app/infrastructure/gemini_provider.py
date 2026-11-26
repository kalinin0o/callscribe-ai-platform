"""Google GenAI async adapter; one attempt and validated structured output."""
import asyncio
import json
import logging
import httpx2 as httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from app.config import Settings
from app.infrastructure.llm import LLMProviderError, ProviderDecision
from app.infrastructure.openai_provider import INSTRUCTIONS, PROMPT_VERSION
from app.modules.analyses.schemas import LLMDecision, TokenUsage
from app.modules.files.dialogue_models import Dialogue


class GeminiProvider:
    handler = "gemini-llm"
    prompt_version = PROMPT_VERSION

    def __init__(self, settings: Settings, *, model: str, client=None):
        key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
        if client is None and not key.strip():
            raise LLMProviderError("configuration", "Для Gemini не настроен API-ключ")
        self.model, self.timeout = model, settings.llm_timeout_seconds
        self._owns_client = client is None
        logging.getLogger("google.genai").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        self.http_options = types.HttpOptions(timeout=int(self.timeout * 1000),
            retry_options=types.HttpRetryOptions(attempts=1))
        self.client = client if client is not None else genai.Client(
            api_key=key, http_options=self.http_options)

    async def close(self):
        if self._owns_client:
            await self.client.aio.aclose()
            self.client.close()

    async def analyze_dialogue(self, question: str, dialogue: Dialogue) -> LLMDecision:
        if not question.strip():
            raise LLMProviderError("invalid_input", "Вопрос анализа не должен быть пустым")
        payload = {"question": question, "messages": [
            {"role": message.role, "text": message.text} for message in dialogue.messages]}
        details = {}
        try:
            async with asyncio.timeout(self.timeout):
                response = await self.client.aio.models.generate_content(
                    model=self.model, contents=json.dumps(payload, ensure_ascii=False),
                    config=types.GenerateContentConfig(system_instruction=INSTRUCTIONS,
                        response_mime_type="application/json", response_schema=LLMDecision,
                        max_output_tokens=1024, thinking_config=types.ThinkingConfig(thinking_budget=0),
                        http_options=self.http_options))
            details["model"] = response.model_version or self.model
            usage = response.usage_metadata
            if usage is not None:
                details["usage"] = TokenUsage(input_tokens=usage.prompt_token_count or 0,
                    output_tokens=(usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0),
                    total_tokens=usage.total_token_count or 0)
            if not response.candidates or response.candidates[0].finish_reason != types.FinishReason.STOP:
                raise LLMProviderError("invalid_response", "Gemini не вернул полный структурированный ответ", **details)
            decision = LLMDecision.model_validate_json(response.text or "")
            if not decision.explanation.strip():
                raise ValueError("Empty explanation")
            return ProviderDecision(**decision.model_dump(), **details)
        except (TimeoutError, httpx.TimeoutException):
            raise LLMProviderError("timeout", "Истекло время ожидания ответа Gemini") from None
        except errors.APIError as exc:
            code = "rate_limit" if exc.code == 429 else "api_error"
            raise LLMProviderError(code, "Ошибка Gemini API; автоматический повтор отключён") from None
        except httpx.RequestError:
            raise LLMProviderError("api_error", "Ошибка соединения Gemini; автоматический повтор отключён") from None
        except (ValidationError, ValueError, TypeError, AttributeError):
            raise LLMProviderError("invalid_response", "Gemini вернул некорректный структурированный ответ", **details) from None
