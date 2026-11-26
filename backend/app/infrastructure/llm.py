"""Isolated provider contract and a deterministic, entirely local mock."""
import asyncio
import re
from typing import Protocol

from app.config import Settings
from app.modules.analyses.schemas import LLMDecision, TokenUsage
from app.modules.files.dialogue_models import Dialogue


class LLMProviderError(Exception):
    def __init__(self, code: str, message: str, *, model: str | None = None, usage: TokenUsage | None = None):
        self.code, self.model, self.usage = code, model, usage
        super().__init__(message)


class ProviderDecision(LLMDecision):
    model: str | None = None
    usage: TokenUsage | None = None


class LLMProvider(Protocol):
    async def analyze_dialogue(self, question: str, dialogue: Dialogue) -> LLMDecision: ...


class MockLLMProvider:
    async def analyze_dialogue(self, question: str, dialogue: Dialogue) -> LLMDecision:
        if not question.strip():
            raise ValueError("Question is required")
        await asyncio.sleep(0)
        words = set(re.findall(r"\w+", " ".join(message.text for message in dialogue.messages).casefold()))
        yes, no = bool(words & {"да", "yes"}), bool(words & {"нет", "no"})
        if yes and not no:
            return LLMDecision(category="yes", explanation="Mock: найдено явное «да»/yes; семантика вопроса не оценивается.")
        if no and not yes:
            return LLMDecision(category="no", explanation="Mock: найдено явное «нет»/no; семантика вопроса не оценивается.")
        return LLMDecision(category="unknown", explanation="Mock: однозначный маркер ответа отсутствует или маркеры противоречат друг другу.")


def get_llm_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider_mock:
        return MockLLMProvider()
    from app.infrastructure.openai_provider import OpenAIProvider
    return OpenAIProvider(settings)
