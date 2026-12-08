"""Adapter for the Claude API through the official `anthropic` SDK.

- JSON answers use structured outputs (`output_config.format`), which guarantees valid JSON.
- The SDK's own retries are off (`max_retries=0`): `RetryingLLM` is the single retry policy.
- For models that support it, Anthropic's server-side fallback is on (`fallbacks: "default"`):
  if the model declines, the API reruns the request on a fallback model within the same call.
"""

import base64
import logging

import anthropic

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

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that accept `fallbacks: "default"` (Anthropic's guidance for these models).
FALLBACK_MODELS = {
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
}


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        api_key: str | None = None,
        base_url: str | None = None,
        http_client=None,
    ):
        self.model = model or DEFAULT_MODEL
        # Without an explicit key the SDK uses its own credentials (ANTHROPIC_API_KEY etc.).
        self.client = anthropic.AsyncAnthropic(
            api_key=api_key or None,
            base_url=base_url or None,
            max_retries=0,
            http_client=http_client,
        )

    @staticmethod
    def _content(request: LLMRequest):
        if not request.images:
            return request.prompt
        blocks = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.b64encode(image.data).decode("ascii"),
                },
            }
            for image in request.images
        ]
        return [*blocks, {"type": "text", "text": request.prompt}]

    async def complete(self, request: LLMRequest) -> LLMResponse:
        params = {
            "model": self.model,
            "max_tokens": request.max_output_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": self._content(request)}],
        }
        output_config = {}
        if request.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.json_schema}
        if request.effort is not None:
            output_config["effort"] = request.effort
        if output_config:
            params["output_config"] = output_config
        try:
            if self.model in FALLBACK_MODELS:
                message = await self.client.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                message = await self.client.messages.create(**params)
        except anthropic.APIConnectionError:  # Includes APITimeoutError.
            raise LLMTransientError("connection") from None
        except anthropic.APIStatusError as error:
            if is_transient_status(error.status_code):
                raise LLMTransientError(
                    f"status {error.status_code}",
                    retry_after=retry_after_seconds(error.response.headers),
                ) from None
            logger.warning(
                "llm_request_rejected provider=anthropic status=%s request_id=%s",
                error.status_code,
                error.request_id,
            )
            raise LLMPermanentError(f"status {error.status_code}") from None
        return self._response(message, request)

    def _response(self, message, request: LLMRequest) -> LLMResponse:
        if message.stop_reason == "refusal":
            category = getattr(message.stop_details, "category", None)
            logger.warning("llm_refused provider=anthropic category=%s", category)
            raise LLMRefused("The model declined the request.")
        if message.stop_reason == "max_tokens":
            raise LLMOutputError("The answer was cut off at the token limit.")
        text = "".join(block.text for block in message.content if block.type == "text")
        usage = LLMUsage(
            provider=self.name,
            model=message.model or self.model,  # The fallback model, if one answered.
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
        )
        data = parse_json(text) if request.json_schema is not None else None
        return LLMResponse(text=text, usage=usage, data=data)
