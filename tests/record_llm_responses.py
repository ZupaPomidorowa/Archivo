"""Record real model answers to our metadata and chat prompts, for offline replay tests.

    uv run --locked python tests/record_llm_responses.py

Uses the OpenAI-compatible provider from your settings (`.env`), normally a free local Ollama,
and only the synthetic texts in tests/ocr_fixtures.py, so no personal data is recorded. Each case
is saved as tests/fixtures/llm/<case>.json with the request it answers and the raw HTTP response.
`tests/test_llm_recorded.py` replays them through the adapter, repair, and citation mapping.

Re-record after changing a prompt or schema: the replay test fails when a fixture no longer
matches the request the code builds today.
"""

import asyncio
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx2  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.llm import archive_chat  # noqa: E402
from app.llm.openai_compatible import OpenAICompatibleProvider  # noqa: E402
from app.services.ports import SourcePage  # noqa: E402
from app.worker import metadata  # noqa: E402
from tests.ocr_fixtures import ENGLISH, GERMAN, POLISH  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "llm"
VOCABULARY = {"tags": ["Utilities", "Taxes"], "document_types": ["Invoice"]}
SOURCES = [
    {
        "id": "00000000-0000-4000-8000-000000000001",
        "page": 1,
        "revision": 1,
        "title": "Heating repair invoice",
        "text": ENGLISH,
    },
    {
        "id": "00000000-0000-4000-8000-000000000002",
        "page": 1,
        "revision": 1,
        "title": "Rechnung Heizung",
        "text": GERMAN,
    },
]
CASES = {
    "metadata_english": {"kind": "metadata", "text": ENGLISH},
    "metadata_german": {"kind": "metadata", "text": GERMAN},
    "metadata_polish": {"kind": "metadata", "text": POLISH},
    "chat_found": {
        "kind": "chat",
        "question": "Within how many days must the heating invoice be paid?",
    },
    "chat_not_found": {"kind": "chat", "question": "What is my car insurance number?"},
}


def source_pages(sources=SOURCES):
    return tuple(
        SourcePage(UUID(s["id"]), s["page"], s["revision"], s["text"], s["title"]) for s in sources
    )


def build(case: dict):
    """The request our code builds today for a recorded case (shared with the replay test)."""
    if case["kind"] == "metadata":
        text = metadata.select_text([(1, case["text"])], 24_000)
        return metadata.build_request(text, VOCABULARY["tags"], VOCABULARY["document_types"])
    return archive_chat.build_request(case["question"], source_pages())


def fingerprint(request) -> str:
    material = [request.system, request.prompt, request.json_schema, request.effort]
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()[:16]


class Recording(httpx2.AsyncBaseTransport):
    def __init__(self):
        self.inner, self.last = httpx2.AsyncHTTPTransport(), None

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        body = await response.aread()
        self.last = json.loads(body)
        return httpx2.Response(response.status_code, headers=response.headers, content=body)


async def main():
    settings = Settings()
    if settings.ai_backend != "openai_compatible":
        raise SystemExit("Set OCR_AI_BACKEND=openai_compatible (for example a local Ollama).")
    transport = Recording()
    provider = OpenAICompatibleProvider(
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key.get_secret_value() or None,
        transport=transport,
    )
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name, case in CASES.items():
        request = build(case)
        await provider.complete(request)
        record = {
            "case": name,
            "model": settings.llm_model,
            "recorded_at": datetime.now(UTC).date().isoformat(),
            "request_fingerprint": fingerprint(request),
            "input": case,
            "response": transport.last,
        }
        path = FIXTURES / f"{name}.json"
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"recorded {path.relative_to(ROOT)}")
    await provider.aclose()


if __name__ == "__main__":
    asyncio.run(main())
