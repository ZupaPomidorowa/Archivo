"""LLM adapters, decorators, fake, and factory (no network: httpx2.MockTransport)."""

import asyncio
import json
import os

import anthropic
import httpx2
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.llm.anthropic_provider import FALLBACK_BETA, AnthropicProvider
from app.llm.base import (
    LLMOutputError,
    LLMPermanentError,
    LLMRefused,
    LLMRequest,
    LLMResponse,
    LLMTransientError,
    LLMUnavailable,
    LLMUsage,
    UnavailableLLM,
    parse_json,
)
from app.llm.decorators import RetryingLLM, TimeoutLLM, UsageLoggingLLM
from app.llm.factory import create_llm, provider_for
from app.llm.fake import FAKE_TEXT, DevelopmentFakeLLM, placeholder
from app.llm.openai_compatible import OpenAICompatibleProvider

SECRET = "sk-test-do-not-log-0123456789"
DOCUMENT_TEXT = "Invoice 4711 for Jane Example, 1200 EUR"
SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "amount": {"type": "number"}},
    "required": ["title", "amount"],
    "additionalProperties": False,
}


def request(schema=None):
    return LLMRequest(
        system="Extract metadata.", prompt=DOCUMENT_TEXT, json_schema=schema, purpose="metadata"
    )


def run(coroutine):
    return asyncio.run(coroutine)


# Base helpers ----------------------------------------------------------------------------


def test_requests_and_responses_never_show_document_text():
    usage = LLMUsage("fake", "fake")
    assert DOCUMENT_TEXT not in repr(request())
    assert DOCUMENT_TEXT not in repr(LLMResponse(DOCUMENT_TEXT, usage, {"t": DOCUMENT_TEXT}))


@pytest.mark.parametrize("text", ['{"a": 1}', '```json\n{"a": 1}\n```', '  ```\n{"a": 1}```  '])
def test_parse_json_tolerates_code_fences(text):
    assert parse_json(text) == {"a": 1}


def test_parse_json_rejects_prose():
    with pytest.raises(LLMOutputError):
        parse_json("Sure! Here is the data: {a: 1}")


# Development fake ------------------------------------------------------------------------


def test_fake_text_is_labelled():
    response = run(DevelopmentFakeLLM().complete(request()))
    assert response.text == FAKE_TEXT and response.data is None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (None, None)


def test_fake_json_follows_the_schema():
    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "date": {"type": ["string", "null"], "format": "date"},
            "kind": {"enum": ["invoice", "letter"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "amount": {"anyOf": [{"type": "null"}, {"type": "number"}]},
            "sender": {"type": "object", "properties": {"name": {"type": "string"}}},
            "paid": {"type": "boolean"},
        },
    }
    response = run(DevelopmentFakeLLM().complete(request(schema)))
    assert response.data == {
        "title": FAKE_TEXT,
        "date": "2000-01-01",
        "kind": "invoice",
        "tags": [],
        "amount": 0,
        "sender": {"name": FAKE_TEXT},
        "paid": False,
    }
    assert json.loads(response.text) == response.data
    assert placeholder({"const": 3}) == 3


# Anthropic adapter -----------------------------------------------------------------------


def claude_message(text, *, stop="end_turn", model="claude-opus-5-5"):
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 120, "output_tokens": 30},
    }


def anthropic_provider(handler, model="claude-opus-5-5"):
    client = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicProvider(model=model, api_key=SECRET, http_client=client)


def test_anthropic_json_request_uses_structured_outputs_and_fallback():
    seen = {}

    def handler(http_request):
        seen["path"] = http_request.url.path
        seen["headers"] = http_request.headers
        seen["body"] = json.loads(http_request.content)
        return httpx2.Response(200, json=claude_message('{"title": "Invoice", "amount": 1200}'))

    response = run(anthropic_provider(handler).complete(request(SCHEMA)))
    assert response.data == {"title": "Invoice", "amount": 1200}
    assert response.usage == LLMUsage("anthropic", "claude-opus-5-5", 120, 30)
    body = seen["body"]
    assert seen["path"].endswith("/v1/messages")
    assert body["model"] == "claude-opus-5-5" and body["fallbacks"] == "default"
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}}
    assert body["system"] == "Extract metadata." and "thinking" not in body
    assert FALLBACK_BETA in seen["headers"]["anthropic-beta"]
    assert SECRET in seen["headers"]["authorization"]  # SDK 2.x sends the key as a bearer token.


def test_anthropic_passes_the_effort_hint():
    seen = {}

    def handler(http_request):
        seen["body"] = json.loads(http_request.content)
        return httpx2.Response(200, json=claude_message('{"title": "x", "amount": 1}'))

    hinted = LLMRequest(system="s", prompt="p", json_schema=SCHEMA, effort="low")
    run(anthropic_provider(handler).complete(hinted))
    assert seen["body"]["output_config"]["effort"] == "low"
    assert seen["body"]["output_config"]["format"]["schema"] == SCHEMA


def test_anthropic_models_without_fallback_support_use_the_plain_endpoint():
    seen = {}

    def handler(http_request):
        seen["body"] = json.loads(http_request.content)
        seen["beta"] = http_request.headers.get("anthropic-beta")
        return httpx2.Response(200, json=claude_message("Hello", model="claude-haiku-5-5"))

    response = run(anthropic_provider(handler, "claude-haiku-5-5").complete(request()))
    assert response.text == "Hello" and response.data is None
    assert "fallbacks" not in seen["body"] and seen["beta"] is None
    assert "output_config" not in seen["body"]


def test_anthropic_reports_the_model_that_answered():
    def handler(http_request):
        return httpx2.Response(200, json=claude_message("ok", model="claude-opus-4-8"))

    response = run(anthropic_provider(handler).complete(request()))
    assert response.usage.model == "claude-opus-4-8"  # A server-side fallback answered.


@pytest.mark.parametrize(
    ("status", "headers", "error", "retry_after"),
    [
        (429, {"retry-after": "3"}, LLMTransientError, 3.0),
        (529, {}, LLMTransientError, None),
        (500, {}, LLMTransientError, None),
        (401, {}, LLMPermanentError, None),
        (400, {}, LLMPermanentError, None),
        (404, {}, LLMPermanentError, None),
    ],
)
def test_anthropic_errors_are_classified(status, headers, error, retry_after):
    def handler(http_request):
        payload = {"type": "error", "error": {"type": "x", "message": DOCUMENT_TEXT}}
        return httpx2.Response(status, json=payload, headers=headers)

    with pytest.raises(error) as raised:
        run(anthropic_provider(handler).complete(request()))
    assert DOCUMENT_TEXT not in str(raised.value)
    if retry_after is not None:
        assert raised.value.retry_after == retry_after


def test_anthropic_connection_errors_are_transient():
    def handler(http_request):
        raise httpx2.ConnectError("refused")

    with pytest.raises(LLMTransientError):
        run(anthropic_provider(handler).complete(request()))


@pytest.mark.parametrize(
    ("stop", "error"), [("refusal", LLMRefused), ("max_tokens", LLMOutputError)]
)
def test_anthropic_refusal_and_truncation(stop, error):
    def handler(http_request):
        return httpx2.Response(200, json=claude_message("partial", stop=stop))

    with pytest.raises(error):
        run(anthropic_provider(handler).complete(request(SCHEMA)))


# OpenAI-compatible adapter ---------------------------------------------------------------


def completion(text, *, finish="stop"):
    return {
        "id": "gen-1",
        "model": "anthropic/claude-opus-5-5",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 7},
    }


def compatible(handler, api_key=SECRET):
    return OpenAICompatibleProvider(
        base_url="https://openrouter.ai/api/v1",
        model="anthropic/claude-opus-5-5",
        api_key=api_key,
        transport=httpx2.MockTransport(handler),
    )


def test_openai_compatible_json_request():
    seen = {}

    def handler(http_request):
        seen["url"] = str(http_request.url)
        seen["auth"] = http_request.headers.get("authorization")
        seen["body"] = json.loads(http_request.content)
        return httpx2.Response(
            200, json=completion('```json\n{"title": "Invoice", "amount": 1}\n```')
        )

    response = run(compatible(handler).complete(request(SCHEMA)))
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["auth"] == f"Bearer {SECRET}"
    body = seen["body"]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert response.data == {"title": "Invoice", "amount": 1}
    assert response.usage == LLMUsage("openai_compatible", "anthropic/claude-opus-5-5", 50, 7)


def test_openai_compatible_without_key_sends_no_authorization():
    def handler(http_request):
        assert "authorization" not in http_request.headers
        return httpx2.Response(200, json=completion("hi"))

    assert run(compatible(handler, api_key=None).complete(request())).text == "hi"


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, LLMTransientError), (503, LLMTransientError), (401, LLMPermanentError)],
)
def test_openai_compatible_errors_are_classified(status, error):
    def handler(http_request):
        return httpx2.Response(
            status, json={"error": {"message": DOCUMENT_TEXT}}, headers={"retry-after": "2"}
        )

    with pytest.raises(error) as raised:
        run(compatible(handler).complete(request()))
    assert DOCUMENT_TEXT not in str(raised.value)


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (completion("x", finish="length"), LLMOutputError),
        (completion("x", finish="content_filter"), LLMRefused),
        ({"unexpected": True}, LLMOutputError),
        (completion("not json"), LLMOutputError),
    ],
)
def test_openai_compatible_bad_answers(payload, error):
    def handler(http_request):
        return httpx2.Response(200, json=payload)

    with pytest.raises(error):
        run(compatible(handler).complete(request(SCHEMA)))


def test_openai_compatible_network_errors_are_transient():
    def handler(http_request):
        raise httpx2.ReadError("reset")

    with pytest.raises(LLMTransientError):
        run(compatible(handler).complete(request()))


# Decorators ------------------------------------------------------------------------------


class Scripted:
    """Raises or returns the scripted outcomes in order."""

    name, model = "scripted", "scripted-model"

    def __init__(self, *outcomes, delay=0.0):
        self.outcomes, self.calls, self.delay = list(outcomes), 0, delay

    async def complete(self, request):
        self.calls += 1
        await asyncio.sleep(self.delay)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


OK = LLMResponse("done", LLMUsage("scripted", "scripted-model", 11, 3))


def retrying(inner, waits):
    async def sleep(seconds):
        waits.append(seconds)

    return RetryingLLM(inner, sleep=sleep, jitter=lambda: 0.0)


def test_transient_errors_are_retried_with_backoff():
    inner, waits = Scripted(LLMTransientError(), LLMTransientError(), OK), []
    assert run(retrying(inner, waits).complete(request())) is OK
    assert inner.calls == 3 and waits == [1.0, 4.0]


def test_retry_after_is_honoured_up_to_a_cap():
    inner, waits = (
        Scripted(LLMTransientError(retry_after=10), LLMTransientError(retry_after=500), OK),
        [],
    )
    run(retrying(inner, waits).complete(request()))
    assert waits == [10, 30.0]


def test_retries_give_up_after_three_attempts():
    inner, waits = Scripted(*[LLMTransientError()] * 3), []
    with pytest.raises(LLMTransientError):
        run(retrying(inner, waits).complete(request()))
    assert inner.calls == 3


@pytest.mark.parametrize("error", [LLMPermanentError(), LLMRefused(), LLMOutputError()])
def test_other_errors_are_not_retried(error):
    inner, waits = Scripted(error), []
    with pytest.raises(type(error)):
        run(retrying(inner, waits).complete(request()))
    assert inner.calls == 1 and waits == []


def test_slow_attempts_time_out_and_are_retried():
    slow = Scripted(OK, OK, delay=5)
    with pytest.raises(LLMTransientError, match="timeout"):
        run(TimeoutLLM(slow, 0.05).complete(request()))

    class SlowThenFast(Scripted):
        async def complete(self, request):
            self.delay = 5 if self.calls == 0 else 0
            return await super().complete(request)

    inner, waits = SlowThenFast(OK, OK), []
    assert run(retrying(TimeoutLLM(inner, 0.05), waits).complete(request())) is OK


def test_usage_log_has_tokens_but_no_content(caplog):
    caplog.set_level("INFO", logger="ocr.llm")
    run(UsageLoggingLLM(Scripted(OK)).complete(request()))
    with pytest.raises(LLMPermanentError):
        run(UsageLoggingLLM(Scripted(LLMPermanentError())).complete(request()))
    assert "llm_call provider=scripted model=scripted-model purpose=metadata" in caplog.text
    assert "input_tokens=11 output_tokens=3" in caplog.text
    assert "llm_call_failed" in caplog.text and "error=LLMPermanentError" in caplog.text
    assert DOCUMENT_TEXT not in caplog.text and "done" not in caplog.text


def test_wrappers_expose_the_inner_provider():
    stack = UsageLoggingLLM(RetryingLLM(TimeoutLLM(Scripted(OK), 1)))
    assert (stack.name, stack.model) == ("scripted", "scripted-model")


# Factory and settings --------------------------------------------------------------------


def settings_for(**values):
    return Settings(_env_file=None, environment="test", **values)


def test_unavailable_backend_raises_cleanly():
    llm = create_llm(settings_for())
    assert isinstance(llm, UnavailableLLM)
    with pytest.raises(LLMUnavailable):
        run(llm.complete(request()))


def test_factory_builds_each_backend():
    fake = create_llm(settings_for(ai_backend="development_fake"))
    assert isinstance(fake, UsageLoggingLLM) and fake.name == "development_fake"

    claude = provider_for(settings_for(ai_backend="anthropic", llm_api_key=SECRET))
    assert isinstance(claude, AnthropicProvider) and claude.model == "claude-opus-5-5"
    assert claude.client.max_retries == 0

    named = provider_for(settings_for(ai_backend="anthropic", llm_model="claude-sonnet-5-5"))
    assert named.model == "claude-sonnet-5-5"

    router = provider_for(
        settings_for(
            ai_backend="openai_compatible",
            llm_base_url="https://openrouter.ai/api/v1/",
            llm_model="openai/gpt-5",
        )
    )
    assert isinstance(router, OpenAICompatibleProvider)
    assert router.url == "https://openrouter.ai/api/v1/chat/completions"


@pytest.mark.parametrize(
    "values",
    [
        {"ai_backend": "openai_compatible", "llm_model": "m"},
        {"ai_backend": "openai_compatible", "llm_base_url": "https://x.example/v1"},
        {"llm_base_url": "ftp://x.example"},
        {"llm_base_url": "https://user:pass@x.example/v1"},
        {"llm_timeout_seconds": 0},
    ],
)
def test_invalid_llm_settings_are_rejected(values):
    with pytest.raises(ValidationError):
        settings_for(**values)


def test_api_key_is_never_shown():
    settings = settings_for(ai_backend="anthropic", llm_api_key=SECRET)
    assert SECRET not in repr(settings) and SECRET not in str(settings.model_dump())


def test_production_rejects_the_fake():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            session_secret="x" * 40,
            ai_backend="development_fake",
        )


@pytest.mark.skipif(
    os.environ.get("OCR_LLM_LIVE_TEST") != "1",
    reason="Set OCR_LLM_LIVE_TEST=1 with OCR_AI_BACKEND and credentials to call a real provider.",
)
def test_live_provider_round_trip():
    llm = create_llm(Settings())
    response = run(
        llm.complete(
            LLMRequest(
                system="Answer with JSON only.",
                prompt="Give the title 'Live test' and the amount 1.",
                json_schema=SCHEMA,
                max_output_tokens=2000,
                purpose="test",
            )
        )
    )
    assert set(response.data) == {"title", "amount"}
    assert response.usage.input_tokens and response.usage.output_tokens
