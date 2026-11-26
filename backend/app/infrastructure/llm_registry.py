"""Explicit provider factory, cloud allowlists and metadata-only local discovery."""
from app.config import Settings
from app.infrastructure.llm import LLMProvider, LLMProviderError, MockLLMProvider
from app.infrastructure.openai_provider import OpenAIProvider
from app.infrastructure.gemini_provider import GeminiProvider
from app.infrastructure.ollama_provider import OllamaProvider, discover_ollama

MODELS = {
    "mock": ("mock-v1",),
    "gemini": ("gemini-2.5-flash", "gemini-2.5-flash-lite"),
    "openai": ("gpt-4.1-mini", "gpt-4.1"),
}


def configured(settings: Settings, provider: str) -> bool:
    key = {"openai": settings.openai_api_key, "gemini": settings.gemini_api_key}.get(provider)
    return provider == "mock" or bool(key and key.get_secret_value().strip())


def validate_selection(settings: Settings, provider: str, model: str) -> None:
    if provider not in MODELS or model not in MODELS[provider]:
        raise LLMProviderError("configuration", "Недопустимое сочетание LLM-провайдера и модели")
    if not configured(settings, provider):
        name = "OPENAI_API_KEY" if provider == "openai" else "GEMINI_API_KEY"
        raise LLMProviderError("configuration", f"Для {provider} не настроен {name}")


def create_provider(settings: Settings, provider: str, model: str) -> LLMProvider:
    # Ollama was validated against discovery at task creation; no metadata calls in worker.
    if provider == "ollama":
        return OllamaProvider(settings, model=model)
    validate_selection(settings, provider, model)
    if provider == "mock":
        return MockLLMProvider()
    if provider == "openai":
        return OpenAIProvider(settings, model=model)
    return GeminiProvider(settings, model=model)


def model_catalog(settings: Settings) -> dict:
    return {"providers": [{"id": provider, "models": [
        {"id": model, "configured": configured(settings, provider), "paid": provider != "mock",
         "reason": None if configured(settings, provider) else "API-ключ не настроен",
         "availability": "not_checked" if provider != "mock" else "local"}
        for model in models]} for provider, models in MODELS.items()]}


async def available_model_catalog(settings: Settings) -> dict:
    catalog = model_catalog(settings)
    catalog["providers"].append(await discover_ollama(settings))
    return catalog


async def validate_task_selection(settings: Settings, provider: str, model: str) -> None:
    if provider != "ollama":
        validate_selection(settings, provider, model)
        return
    discovered = await discover_ollama(settings)
    if discovered["reason"]:
        raise LLMProviderError("configuration", discovered["reason"])
    if model not in {item["id"] for item in discovered["models"]}:
        raise LLMProviderError("configuration", "Модель Ollama не обнаружена среди установленных локальных LLM")
