"""In-memory answer cache (Decorator) for LLM calls, per process.

The key is a SHA-256 hash of the request's scope (the workspace ID), the provider and model,
and the full request: instructions, prompt (which contains the document text and page
revisions), schema, effort, and output limit. So:

- two workspaces never share an answer, and requests without a scope are not cached;
- a corrected page, a different source set, another model, or a changed prompt is a new key;
- trashed pages are never retrieved, so they cannot produce a hit.

Only successful answers are stored, at most `max_entries` for `ttl_seconds` (least recently used
evicted first). Nothing is written to disk. A hit reports `cached=True` with zero tokens and
zero cost, because nothing was spent.
"""

import copy
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

from app.llm.base import LLMProvider, LLMRequest, LLMResponse
from app.llm.decorators import LLMDecorator


def cache_key(provider: str, model: str, request: LLMRequest) -> str:
    material = {
        "scope": request.scope,
        "provider": provider,
        "model": model,
        "system": request.system,
        "prompt": request.prompt,
        "schema": request.json_schema,
        "effort": request.effort,
        "max_output_tokens": request.max_output_tokens,
        "images": [
            [image.media_type, hashlib.sha256(image.data).hexdigest()] for image in request.images
        ],
    }
    encoded = json.dumps(material, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


class CachingLLM(LLMDecorator):
    def __init__(
        self,
        inner: LLMProvider,
        *,
        max_entries: int = 256,
        ttl_seconds: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ):
        super().__init__(inner)
        self.max_entries, self.ttl_seconds = max_entries, ttl_seconds
        self.clock = clock
        self._entries: OrderedDict[str, tuple[float, LLMResponse]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def enabled(self) -> bool:
        return self.max_entries > 0 and self.ttl_seconds > 0

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if not self.enabled or request.scope is None:
            return await self.inner.complete(request)
        key = cache_key(self.inner.name, self.inner.model, request)
        hit = self._get(key)
        if hit is not None:
            return hit
        response = await self.inner.complete(request)  # Errors propagate and are not stored.
        self._put(key, response)
        return response

    def _get(self, key: str) -> LLMResponse | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        stored_at, response = entry
        if self.clock() - stored_at >= self.ttl_seconds:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        usage = replace(
            response.usage, input_tokens=0, output_tokens=0, cost_usd=Decimal(0), cached=True
        )
        # A copy, so a caller changing the parsed data cannot alter the cached answer.
        return replace(response, usage=usage, data=copy.deepcopy(response.data))

    def _put(self, key: str, response: LLMResponse) -> None:
        self._entries[key] = (self.clock(), replace(response, data=copy.deepcopy(response.data)))
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
