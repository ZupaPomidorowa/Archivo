"""Build the configured LLM provider (`OCR_AI_BACKEND`) with its decorators."""

from app.llm.anthropic_provider import AnthropicProvider
from app.llm.base import LLMProvider, UnavailableLLM
from app.llm.cache import CachingLLM
from app.llm.decorators import RetryingLLM, TimeoutLLM, UsageLoggingLLM
from app.llm.fake import DevelopmentFakeLLM
from app.llm.openai_compatible import OpenAICompatibleProvider
from app.llm.pricing import PricingLLM


def provider_for(settings) -> LLMProvider:
    """The bare adapter for `settings.ai_backend`, without decorators."""
    key = settings.llm_api_key.get_secret_value() or None
    match settings.ai_backend:
        case "anthropic":
            return AnthropicProvider(
                model=settings.llm_model, api_key=key, base_url=settings.llm_base_url or None
            )
        case "openai_compatible":
            return OpenAICompatibleProvider(
                base_url=settings.llm_base_url, model=settings.llm_model, api_key=key
            )
        case "development_fake":
            return DevelopmentFakeLLM()
        case _:
            return UnavailableLLM()


def create_llm(settings) -> LLMProvider:
    """UsageLoggingLLM(CachingLLM(PricingLLM(RetryingLLM(TimeoutLLM(provider)))))."""
    provider = provider_for(settings)
    if isinstance(provider, UnavailableLLM):
        return provider
    priced = PricingLLM(
        RetryingLLM(TimeoutLLM(provider, settings.llm_timeout_seconds)), settings.llm_prices
    )
    cached = CachingLLM(
        priced, max_entries=settings.ai_cache_size, ttl_seconds=settings.ai_cache_ttl_seconds
    )
    return UsageLoggingLLM(cached)
