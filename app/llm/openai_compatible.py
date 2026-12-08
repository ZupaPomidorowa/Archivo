"""Adapter for any OpenAI-style `/chat/completions` endpoint over `httpx2`.

Covers OpenRouter (which also serves Claude, GPT, Gemini, Llama, ...), OpenAI, and local
servers such as Ollama, LM Studio, or vLLM. JSON answers are requested with
`response_format: json_schema`; endpoints differ in how well they honour it, so the answer is
parsed here and validated again by the caller.
"""

import base64
import logging
from decimal import Decimal, InvalidOperation

import httpx2

from app.llm.base import (
    LLMOutputError,
    LLMPermanentError,
    LLMRefused,
    LLMRequest,
    LLMResponse,
    LLMTransientError,
    LLMUsage,
    is_transient_status,
    parse_json,
    retry_after_seconds,
)

logger = logging.getLogger("ocr.llm")


class OpenAICompatibleProvider:
    name = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        transport=None,
        report_cost: bool = False,
    ):
        self.model = model
        # OpenRouter reports what a call cost when asked (`usage.include`); other servers may
        # reject the extra field, so this is opt-in.
        self.report_cost = report_cost
        self.url = base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        # No client-side timeout here: `TimeoutLLM` enforces the time limit per call.
        self.client = httpx2.AsyncClient(headers=headers, timeout=None, transport=transport)

    @staticmethod
    def _content(request: LLMRequest):
        if not request.images:
            return request.prompt
        parts = [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{image.media_type};base64,"
                    + base64.b64encode(image.data).decode("ascii")
                },
            }
            for image in request.images
        ]
        return [*parts, {"type": "text", "text": request.prompt}]

    async def complete(self, request: LLMRequest) -> LLMResponse:
        body = {
            "model": self.model,
            "max_tokens": request.max_output_tokens,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": self._content(request)},
            ],
        }
        if self.report_cost:
            body["usage"] = {"include": True}
        if request.json_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "schema": request.json_schema, "strict": True},
            }
        try:
            response = await self.client.post(self.url, json=body)
        except httpx2.HTTPError:
            raise LLMTransientError("connection") from None
        if response.status_code != 200:
            if is_transient_status(response.status_code):
                raise LLMTransientError(
                    f"status {response.status_code}",
                    retry_after=retry_after_seconds(response.headers),
                )
            logger.warning(
                "llm_request_rejected provider=openai_compatible status=%s", response.status_code
            )
            raise LLMPermanentError(f"status {response.status_code}")
        try:
            payload = response.json()
            choice = payload["choices"][0]
            text = choice["message"].get("content") or ""
            finish = choice.get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise LLMOutputError("The provider returned an unexpected response.") from None
        if finish == "content_filter":
            raise LLMRefused("The model declined the request.")
        if finish == "length":
            raise LLMOutputError("The answer was cut off at the token limit.")
        usage = payload.get("usage") or {}
        return LLMResponse(
            text=text,
            usage=LLMUsage(
                provider=self.name,
                model=payload.get("model") or self.model,
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
                cost_usd=_cost(usage.get("cost")),
            ),
            data=parse_json(text) if request.json_schema is not None else None,
        )

    async def aclose(self) -> None:
        await self.client.aclose()


def _cost(value) -> Decimal | None:
    """The dollar cost a provider reported, or None when it is missing or not a sane number."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        cost = Decimal(str(value))
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None
