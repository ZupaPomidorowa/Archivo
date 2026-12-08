"""The answer cache and token pricing (no network)."""

import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.llm.base import LLMRefused, LLMRequest, LLMResponse, LLMTransientError, LLMUsage
from app.llm.cache import CachingLLM, cache_key
from app.llm.factory import create_llm
from app.llm.pricing import DEFAULT_PRICES, PricingLLM, cost


class Counting:
    name, model = "anthropic", "claude-opus-5-5"

    def __init__(self, *outcomes, model="claude-opus-5-5", tokens=(1_000, 200)):
        self.outcomes, self.calls, self.answer_model, self.tokens = list(outcomes), 0, model, tokens

    async def complete(self, request):
        self.calls += 1
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
        usage = LLMUsage(self.name, self.answer_model, *self.tokens)
        return LLMResponse(f"answer {self.calls}", usage, data={"n": self.calls})


def req(prompt="question", scope="workspace-a", **changes):
    return LLMRequest(
        system="sys", prompt=prompt, json_schema={"type": "object"}, scope=scope, **changes
    )


def run(coroutine):
    return asyncio.run(coroutine)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


# Cache -----------------------------------------------------------------------------------


def test_repeated_requests_hit_the_cache_and_cost_nothing():
    inner = Counting()
    cache = CachingLLM(PricingLLM(inner))
    first = run(cache.complete(req()))
    second = run(cache.complete(req()))
    assert inner.calls == 1
    assert first.usage.cached is False and first.usage.cost_usd == Decimal("0.0080000000")
    assert second.text == first.text and second.data == first.data
    assert (second.usage.cached, second.usage.input_tokens, second.usage.output_tokens) == (
        True,
        0,
        0,
    )
    assert second.usage.cost_usd == 0 and second.usage.model == "claude-opus-5-5"


@pytest.mark.parametrize(
    "other",
    [
        req(scope="workspace-b"),  # Never shared across workspaces.
        req(prompt="question with corrected text"),  # Corrections change the prompt.
        req(effort="high"),
        req(max_output_tokens=10),
        LLMRequest(system="changed prompt version", prompt="question", scope="workspace-a"),
    ],
)
def test_anything_that_changes_the_request_misses(other):
    inner = Counting()
    cache = CachingLLM(inner)
    run(cache.complete(req()))
    run(cache.complete(other))
    assert inner.calls == 2


def test_another_model_is_another_key():
    assert cache_key("anthropic", "claude-opus-5-5", req()) != cache_key(
        "anthropic", "claude-sonnet-5-5", req()
    )


def test_requests_without_scope_are_not_cached():
    inner = Counting()
    cache = CachingLLM(inner)
    run(cache.complete(req(scope=None)))
    run(cache.complete(req(scope=None)))
    assert inner.calls == 2 and len(cache) == 0


@pytest.mark.parametrize("error", [LLMTransientError(), LLMRefused()])
def test_failures_are_not_cached(error):
    inner = Counting(error)
    cache = CachingLLM(inner)
    with pytest.raises(type(error)):
        run(cache.complete(req()))
    assert run(cache.complete(req())).usage.cached is False and inner.calls == 2


def test_entries_expire():
    clock, inner = Clock(), Counting()
    cache = CachingLLM(inner, ttl_seconds=60, clock=clock)
    run(cache.complete(req()))
    clock.now = 59
    assert run(cache.complete(req())).usage.cached
    clock.now = 60
    assert not run(cache.complete(req())).usage.cached and inner.calls == 2


def test_least_recently_used_entries_are_evicted():
    inner = Counting()
    cache = CachingLLM(inner, max_entries=2)
    for prompt in ("a", "b", "a", "c"):  # "b" is now the least recently used.
        run(cache.complete(req(prompt)))
    assert len(cache) == 2 and inner.calls == 3
    run(cache.complete(req("a")))
    run(cache.complete(req("b")))
    assert inner.calls == 4


@pytest.mark.parametrize("settings", [{"max_entries": 0}, {"ttl_seconds": 0}])
def test_cache_can_be_turned_off(settings):
    inner = Counting()
    cache = CachingLLM(inner, **settings)
    run(cache.complete(req()))
    run(cache.complete(req()))
    assert inner.calls == 2


def test_cached_data_cannot_be_changed_by_callers():
    cache = CachingLLM(Counting())
    run(cache.complete(req())).data["n"] = "changed"
    run(cache.complete(req())).data["n"] = "changed again"
    assert run(cache.complete(req())).data == {"n": 1}


# Pricing ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "tokens", "expected"),
    [
        ("claude-opus-5-5", (1_000_000, 1_000_000), Decimal("24")),
        ("claude-haiku-5-5", (12_345, 678), Decimal("0.0015735000")),
        ("claude-sonnet-5-5", (1, 1), Decimal("0.0000120000")),
    ],
)
def test_cost_uses_the_price_table(model, tokens, expected):
    assert cost(LLMUsage("anthropic", model, *tokens), DEFAULT_PRICES) == expected


def test_unknown_models_and_missing_counts_have_no_cost():
    assert cost(LLMUsage("openai_compatible", "some/model", 10, 10), DEFAULT_PRICES) is None
    assert cost(LLMUsage("anthropic", "claude-opus-5-5", None, 10), DEFAULT_PRICES) is None


def test_prices_follow_the_model_that_answered_and_can_be_overridden():
    fallback = Counting(model="claude-opus-5")  # A server-side fallback answered.
    assert run(PricingLLM(fallback).complete(req())).usage.cost_usd == Decimal("0.0100000000")
    local = Counting(model="gemma4:e2b")
    priced = PricingLLM(local, {"gemma4:e2b": (Decimal(0), Decimal(0))})
    assert run(priced.complete(req())).usage.cost_usd == 0
    cheaper = PricingLLM(Counting(), {"claude-opus-5-5": (Decimal(1), Decimal(1))})
    assert run(cheaper.complete(req())).usage.cost_usd == Decimal("0.0012000000")


# Settings and factory --------------------------------------------------------------------


def settings_for(**values):
    return Settings(_env_file=None, environment="test", **values)


def test_prices_setting_parses_and_validates():
    settings = settings_for(llm_prices={"gemma4:e2b": [0, "0.5"]})
    assert settings.llm_prices["gemma4:e2b"] == (Decimal(0), Decimal("0.5"))
    for bad in ({"m": [-1, 0]}, {"m": [1]}, {"m": ["nan", 1]}, {" ": [1, 1]}):
        with pytest.raises(ValidationError):
            settings_for(llm_prices=bad)


def test_factory_stacks_cache_and_pricing():
    llm = create_llm(settings_for(ai_backend="development_fake", ai_cache_size=7))
    cache = llm.inner
    assert isinstance(cache, CachingLLM) and cache.max_entries == 7
    assert isinstance(cache.inner, PricingLLM)
    first = run(llm.complete(req()))
    assert first.usage.cost_usd is None  # The fake has no tokens and no price.
    assert run(llm.complete(req())).usage.cached
