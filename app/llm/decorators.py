"""Decorators that add a time limit, retries, and usage logging to any `LLMProvider`.

`create_llm` stacks them as UsageLoggingLLM(RetryingLLM(TimeoutLLM(provider))): every attempt
has its own time limit, retries cover timeouts too, and one log line describes the whole call.
Logs carry provider, model, purpose, token counts, timings, and error classes, never text.
"""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace

from app.llm.base import LLMError, LLMProvider, LLMRequest, LLMResponse, LLMTransientError

logger = logging.getLogger("ocr.llm")

RETRY_DELAYS_SECONDS = (1.0, 4.0)
MAX_RETRY_AFTER_SECONDS = 30.0


class LLMDecorator:
    """Base of every LLM decorator: wraps an `LLMProvider` and passes its name and model on."""

    def __init__(self, inner: LLMProvider):
        self.inner = inner

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def model(self) -> str:
        return self.inner.model


class TimeoutLLM(LLMDecorator):
    """Turn an attempt that takes longer than `seconds` into a retryable error."""

    def __init__(self, inner: LLMProvider, seconds: float):
        super().__init__(inner)
        self.seconds = seconds

    async def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            async with asyncio.timeout(self.seconds):
                return await self.inner.complete(request)
        except TimeoutError:
            raise LLMTransientError("timeout") from None


class RetryingLLM(LLMDecorator):
    """Retry `LLMTransientError` with exponential backoff and jitter, honouring Retry-After."""

    def __init__(
        self,
        inner: LLMProvider,
        delays: Sequence[float] = RETRY_DELAYS_SECONDS,
        *,
        max_retry_after: float = MAX_RETRY_AFTER_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ):
        super().__init__(inner)
        self.delays, self.max_retry_after = tuple(delays), max_retry_after
        self.sleep, self.jitter = sleep, jitter

    async def complete(self, request: LLMRequest) -> LLMResponse:
        for attempt, delay in enumerate((*self.delays, None), start=1):
            try:
                return await self.inner.complete(request)
            except LLMTransientError as error:
                if delay is None:
                    raise
                wait = delay * (1 + 0.25 * self.jitter())
                if error.retry_after is not None:
                    wait = min(max(error.retry_after, wait), self.max_retry_after)
                logger.warning(
                    "llm_retry provider=%s purpose=%s attempt=%s reason=%s wait=%.1fs",
                    self.name,
                    request.purpose,
                    attempt,
                    error,
                    wait,
                )
                await self.sleep(wait)
        raise AssertionError("unreachable")


class UsageLoggingLLM(LLMDecorator):
    """One log line per call: provider, model, purpose, tokens, and duration (no content)."""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        started = time.monotonic()
        try:
            response = await self.inner.complete(request)
        except LLMError as error:
            logger.warning(
                "llm_call_failed provider=%s model=%s purpose=%s error=%s duration_ms=%d",
                self.name,
                self.model,
                request.purpose,
                type(error).__name__,
                (time.monotonic() - started) * 1000,
            )
            raise
        usage = response.usage
        logger.info(
            "llm_call provider=%s model=%s purpose=%s cached=%s input_tokens=%s "
            "output_tokens=%s cost_usd=%s duration_ms=%d",
            usage.provider,
            usage.model,
            request.purpose,
            usage.cached,
            usage.input_tokens,
            usage.output_tokens,
            usage.cost_usd,
            (time.monotonic() - started) * 1000,
        )
        return response


class UsageRecordingLLM(LLMDecorator):
    """Append the usage of each completed call to `sink` (a list), so the worker can store it.

    Only usage is kept: never the request, the images, or the answer."""

    def __init__(self, inner: LLMProvider, sink: list, *, purpose: str = "ocr"):
        super().__init__(inner)
        self.sink, self.purpose = sink, purpose

    async def complete(self, request: LLMRequest) -> LLMResponse:
        response = await self.inner.complete(request)
        self.sink.append(replace(response.usage, purpose=self.purpose))
        return response
