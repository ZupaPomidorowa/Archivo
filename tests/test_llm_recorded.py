"""Replay real model answers (recorded from a local Ollama) through our adapters.

The fixtures in tests/fixtures/llm/ hold raw HTTP responses to our actual metadata and chat
prompts on synthetic texts. Replaying them checks parsing, repair, and citation mapping against
real model behaviour, offline and for free. Re-record with tests/record_llm_responses.py.
"""

import asyncio
import importlib.util
import json
from pathlib import Path

import httpx2
import pytest

from app.llm.archive_chat import LLMArchiveAI
from app.llm.openai_compatible import OpenAICompatibleProvider
from app.worker.metadata import repair

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = sorted((ROOT / "tests" / "fixtures" / "llm").glob("*.json"))
spec = importlib.util.spec_from_file_location(
    "record_llm_responses", ROOT / "tests" / "record_llm_responses.py"
)
recorder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recorder)


def replay(record):
    def handler(request):
        return httpx2.Response(200, json=record["response"])

    return OpenAICompatibleProvider(
        base_url="http://recorded.invalid/v1",
        model=record["model"],
        transport=httpx2.MockTransport(handler),
    )


def normalize(text):
    return " ".join(text.split()).casefold()


@pytest.fixture(params=FIXTURES, ids=[path.stem for path in FIXTURES])
def record(request):
    return json.loads(request.param.read_text(encoding="utf-8"))


def test_all_cases_are_recorded():
    assert {path.stem for path in FIXTURES} == set(recorder.CASES)


def test_fixture_matches_the_current_prompt(record):
    request = recorder.build(record["input"])
    assert recorder.fingerprint(request) == record["request_fingerprint"], (
        "The prompt or schema changed: re-record with tests/record_llm_responses.py"
    )


def test_recorded_answer_is_usable(record):
    case, provider = record["input"], replay(record)
    if case["kind"] == "metadata":
        response = asyncio.run(provider.complete(recorder.build(case)))
        suggestions = repair(response.data)
        assert suggestions and suggestions.get("title")
        assert response.usage.input_tokens and response.usage.output_tokens
        for value in suggestions.get("tags", []) + suggestions.get("metadata", {}).get(
            "senders", []
        ):
            assert value.casefold() not in {"null", "none", "n/a"}
        return
    sources = recorder.source_pages()
    answer = asyncio.run(LLMArchiveAI(provider).answer(None, case["question"], sources))
    texts = {(source.document_id, source.page_number): source.text for source in sources}
    if record["case"] == "chat_not_found":
        assert answer.citations == ()
        return
    assert answer.text and answer.citations
    for citation in answer.citations:
        page = texts[(citation.document_id, citation.page_number)]
        assert normalize(citation.text) in normalize(page)  # Quotes are verbatim.
