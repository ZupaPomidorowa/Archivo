"""The provider-independent LLM interface: one request in, text or JSON plus usage out.

Every adapter (`anthropic_provider`, `openai_compatible`, `fake`) and every decorator implements
`LLMProvider`, so callers never know which provider, retry policy, or time limit is in use.
Requests and responses carry document text; never log them.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

Purpose = Literal["metadata", "chat", "ocr", "test"]
Effort = Literal["low", "medium", "high"]
DEFAULT_MAX_OUTPUT_TOKENS = 16_000


@dataclass(frozen=True)
class LLMImage:
    """An image the model should look at (a page of a document); never logged."""

    media_type: str  # image/png or image/jpeg
    data: bytes

    def __repr__(self) -> str:
        return f"LLMImage({self.media_type!r}, {len(self.data)} bytes)"


@dataclass(frozen=True)
class LLMRequest:
    system: str
    prompt: str
    # A JSON Schema the answer must follow; the parsed object is returned as `data`.
    json_schema: dict[str, Any] | None = None
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    purpose: Purpose = "test"  # Only used in logs.
    # How much reasoning the task deserves; providers without such a control ignore it.
    effort: Effort | None = None
    # Cache scope, normally the workspace ID: answers are never shared across scopes, and
    # requests without a scope are not cached.
    scope: str | None = None
    # Images shown to the model before the prompt (providers without vision reject them).
    images: tuple[LLMImage, ...] = ()

    def __repr__(self) -> str:  # Never show prompt text in tracebacks or logs.
        return f"LLMRequest(purpose={self.purpose!r}, json={self.json_schema is not None})"


@dataclass(frozen=True)
class LLMUsage:
    provider: str
    model: str
    input_tokens: int | None = None  # None when the provider does not report usage.
    output_tokens: int | None = None
    cost_usd: Decimal | None = None  # None when the model has no known price.
    cached: bool = False  # Served from the answer cache: nothing was spent.
    purpose: str | None = None  # Set by `UsageRecordingLLM` ("ocr", "metadata"); for records.


@dataclass(frozen=True)
class LLMResponse:
    text: str
    usage: LLMUsage
    data: Any = None  # Parsed JSON when the request had a schema.

    def __repr__(self) -> str:
        return f"LLMResponse(usage={self.usage!r}, json={self.data is not None})"


class LLMProvider(Protocol):
    name: str  # Provider label for logs and usage, for example "anthropic".
    model: str

    async def complete(self, request: LLMRequest) -> LLMResponse: ...


class LLMError(Exception):
    """Base class. Messages are fixed and safe: no prompt, output, key, or provider text."""


class LLMUnavailable(LLMError):
    """AI is turned off or not configured (`OCR_AI_BACKEND=unavailable`)."""


class LLMTransientError(LLMError):
    """Worth retrying: rate limits, overloaded or failing servers, network errors, timeouts."""

    def __init__(self, reason: str = "transient", *, retry_after: float | None = None):
        super().__init__(reason)
        self.retry_after = retry_after


class LLMPermanentError(LLMError):
    """Retrying cannot help: bad request, wrong key, unknown model, missing permissions."""


class LLMRefused(LLMError):
    """The model declined to answer (after any server-side fallback)."""


class LLMOutputError(LLMError):
    """The answer was cut off at the token limit or is not the requested JSON."""


class UnavailableLLM:
    """Null Object for `OCR_AI_BACKEND=unavailable`: every call raises `LLMUnavailable`."""

    name = "unavailable"
    model = ""

    async def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMUnavailable("AI is turned off.")


def parse_json(text: str) -> Any:
    """Parse a JSON answer, tolerating a Markdown code fence around it."""
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        body = body.rsplit("```", 1)[0]
    try:
        return json.loads(body)
    except ValueError:
        raise LLMOutputError("The answer is not valid JSON.") from None


def retry_after_seconds(headers) -> float | None:
    """`Retry-After` in seconds (numeric form only), or None."""
    value = headers.get("retry-after") if headers is not None else None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds >= 0 else None


TRANSIENT_STATUS = {408, 409, 425, 429}


def is_transient_status(status: int) -> bool:
    return status in TRANSIENT_STATUS or status >= 500
