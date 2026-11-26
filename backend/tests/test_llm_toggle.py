from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError
from app.config import Settings
from app.infrastructure.llm import MockLLMProvider, LLMProviderError, get_llm_provider
from app.infrastructure.openai_provider import OpenAIProvider


@pytest.mark.parametrize("value,expected", [("true", True), ("false", False)])
def test_boolean_environment_is_the_only_switch(monkeypatch, value, expected):
    monkeypatch.setenv("LLM_PROVIDER_MOCK", value)
    monkeypatch.setenv("LLM_PROVIDER", "openai" if expected else "mock")
    settings = Settings(_env_file=None, openai_api_key="synthetic-key")
    assert settings.llm_provider_mock is expected
    with patch("app.infrastructure.openai_provider.AsyncOpenAI", return_value=AsyncMock()) as client:
        provider = get_llm_provider(settings)
        assert isinstance(provider, MockLLMProvider if expected else OpenAIProvider)
        assert client.call_count == (0 if expected else 1)


def test_missing_key_does_not_fall_back(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER_MOCK", "false")
    with pytest.raises(LLMProviderError, match="API-ключ"):
        get_llm_provider(Settings(_env_file=None, openai_api_key=None))


def test_default_mock_ignores_legacy_setting(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER_MOCK", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    assert isinstance(get_llm_provider(Settings(_env_file=None)), MockLLMProvider)


@pytest.mark.parametrize("model", ["", " ", "bad model"])
def test_invalid_model_is_rejected(model):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider_mock=False, openai_model=model)
