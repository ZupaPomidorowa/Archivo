"""The LLM chat adapter through the API, with the chat service's retrieval and checks."""

from decimal import Decimal

from api_helpers import processed_document, sign_up
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.llm.archive_chat import REFUSAL_ANSWER, LLMArchiveAI
from app.llm.base import LLMRefused, LLMResponse, LLMTransientError, LLMUsage
from app.llm.cache import CachingLLM
from app.llm.pricing import PricingLLM
from app.models import ChatMessage

API = "/api/v1"


class Scripted:
    name, model = "scripted", "scripted-model"

    def __init__(self, outcome):
        self.outcome, self.requests = outcome, []

    async def complete(self, request):
        self.requests.append(request)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return LLMResponse("", LLMUsage("scripted", "scripted-model", 1200, 80), data=self.outcome)


def ask(client, headers, question):
    conversation = client.post(f"{API}/conversations", headers=headers, json={}).json()["id"]
    return client.post(
        f"{API}/conversations/{conversation}/messages",
        headers=headers,
        json={"content": question},
    )


def test_answer_with_verified_citations_and_usage(make_app, pg_engine):
    llm = Scripted(
        {
            "answer": "The page says no OCR was performed.",
            "found": True,
            "citations": [
                {"source": "S1", "quote": "no OCR was performed"},
                {"source": "S2", "quote": "a quote that is not on the page"},
            ],
        }
    )
    with TestClient(make_app(ai=LLMArchiveAI(llm))) as client:
        headers = sign_up(client, "chat-llm@example.com")
        processed_document(client, headers, filename="lease_2026.pdf")
        response = ask(client, headers, "Was OCR performed on the development document?")
    assert response.status_code == 200
    reply = response.json()["assistant_message"]
    assert reply["content"] == "The page says no OCR was performed."
    first, second = reply["citations"]
    assert first["quote"] == "no OCR was performed" and first["page_number"] == 1
    assert second["quote"] is None  # Not on the page: the citation stays, the quote does not.
    (request,) = llm.requests
    assert 'document="lease_2026.pdf"' in request.prompt
    with pg_engine.connect() as connection:
        row = connection.execute(
            select(
                ChatMessage.provider,
                ChatMessage.model,
                ChatMessage.input_tokens,
                ChatMessage.output_tokens,
                ChatMessage.cost_usd,
            ).where(ChatMessage.role == "assistant")
        ).one()
    assert tuple(row) == ("scripted", "scripted-model", 1200, 80, None)


def test_provider_outage_returns_503_and_saves_nothing(make_app, pg_engine):
    with TestClient(make_app(ai=LLMArchiveAI(Scripted(LLMTransientError())))) as client:
        headers = sign_up(client, "chat-down@example.com")
        processed_document(client, headers)
        response = ask(client, headers, "development document?")
    assert response.status_code == 503
    with pg_engine.connect() as connection:
        assert connection.scalar(select(ChatMessage.id).limit(1)) is None


def test_refusal_is_saved_as_a_transparent_answer(make_app):
    with TestClient(make_app(ai=LLMArchiveAI(Scripted(LLMRefused())))) as client:
        headers = sign_up(client, "chat-refused@example.com")
        processed_document(client, headers)
        reply = ask(client, headers, "development document?").json()["assistant_message"]
    assert reply["content"] == REFUSAL_ANSWER and reply["citations"] == []


def test_no_matching_pages_skips_the_model(make_app):
    llm = Scripted({"answer": "unused", "found": True, "citations": []})
    with TestClient(make_app(ai=LLMArchiveAI(llm))) as client:
        headers = sign_up(client, "chat-empty@example.com")
        processed_document(client, headers)
        reply = ask(client, headers, "zebra xylophone").json()["assistant_message"]
    assert llm.requests == [] and reply["citations"] == []
    assert reply["content"].startswith("I couldn't find anything")


def test_repeated_question_is_answered_from_the_cache_until_text_changes(make_app, pg_engine):
    class Claude(Scripted):
        name, model = "anthropic", "claude-opus-5-5"

        async def complete(self, request):
            self.requests.append(request)
            usage = LLMUsage("anthropic", "claude-opus-5-5", 1_000, 200)
            return LLMResponse("", usage, data=self.outcome)

    llm = Claude({"answer": "No OCR was performed.", "found": True, "citations": []})
    adapter = LLMArchiveAI(CachingLLM(PricingLLM(llm)))
    with TestClient(make_app(ai=adapter)) as client:
        headers = sign_up(client, "chat-cache@example.com")
        document_id = processed_document(client, headers)
        question = "Was OCR performed on the development document?"
        assert ask(client, headers, question).status_code == 200
        assert ask(client, headers, question).status_code == 200
        assert len(llm.requests) == 1  # Second answer from the cache.

        page = client.get(f"{API}/documents/{document_id}/pages/1", headers=headers).json()
        client.patch(
            f"{API}/documents/{document_id}/pages/1",
            headers=headers,
            json={
                "corrected_text": "Corrected: the development document had no OCR performed.",
                "expected_revision": page["revision"],
            },
        ).raise_for_status()
        assert ask(client, headers, question).status_code == 200
        assert len(llm.requests) == 2  # The correction changed the sources.

    with pg_engine.connect() as connection:
        rows = connection.execute(
            select(ChatMessage.input_tokens, ChatMessage.output_tokens, ChatMessage.cost_usd)
            .where(ChatMessage.role == "assistant")
            .order_by(ChatMessage.created_at)
        ).all()
    assert [tuple(row) for row in rows] == [
        (1_000, 200, Decimal("0.0080000000")),  # $4 / $20 per million tokens.
        (0, 0, Decimal(0)),  # Served from the cache: nothing spent.
        (1_000, 200, Decimal("0.0080000000")),
    ]
