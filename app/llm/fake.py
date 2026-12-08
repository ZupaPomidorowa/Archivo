"""Labelled development stand-in for a language model: deterministic, free, offline.

Text requests get a fixed marker sentence; JSON requests get a placeholder object built from
the schema, so callers exercise their full path (parsing, validation, saving) in demos and
tests. Usage has no token counts, so nothing is ever priced.
"""

import json
from typing import Any

from app.llm.base import LLMRequest, LLMResponse, LLMUsage

FAKE_TEXT = "DEVELOPMENT FAKE: no language model was used."


def placeholder(schema: dict[str, Any]) -> Any:
    """A deterministic value that matches a (simple) JSON Schema."""
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if schema.get(key):
            options = [option for option in schema[key] if option.get("type") != "null"]
            return placeholder(options[0] if options else schema[key][0])
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((item for item in kind if item != "null"), "null")
    if kind == "object":
        return {name: placeholder(sub) for name, sub in schema.get("properties", {}).items()}
    if kind == "array":
        return []
    if kind == "string":
        return "2000-01-01" if schema.get("format") == "date" else FAKE_TEXT
    if kind in {"integer", "number"}:
        return 0
    if kind == "boolean":
        return False
    return None


class DevelopmentFakeLLM:
    name = "development_fake"
    model = "development_fake"

    async def complete(self, request: LLMRequest) -> LLMResponse:
        usage = LLMUsage(provider=self.name, model=self.model)
        if request.json_schema is None:
            return LLMResponse(text=FAKE_TEXT, usage=usage)
        data = placeholder(request.json_schema)
        return LLMResponse(text=json.dumps(data), usage=usage, data=data)
