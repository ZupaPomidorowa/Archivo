"""Chat and metadata through a user's own OpenRouter key when the server has no model.

OpenRouter is replaced by an `httpx2.MockTransport`; no network, no paid calls.
"""

import asyncio
import functools
import json
from decimal import Decimal

import httpx2
import pytest
from api_helpers import processed_document, sign_up
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.llm import assistant
from app.llm.assistant import JobAssistant
from app.models import ChatMessage, Document, LlmUsage, ProcessingJob, User
from app.services.processing_results import DocumentResult, PageResult
from app.services.secrets import SecretBox
from app.worker.metadata import MetadataExtractor
from app.worker.runner import Worker

API = "/api/v1"
KEY = "sk-or-v1-" + "a1" * 24
MODEL_SLUG = "openai/gpt-4o-mini"  # Catalog id "or_gpt4o_mini".


class FakeOpenRouter:
    """Answers chat and metadata requests the way OpenRouter does, recording each request."""

    def __init__(self):
        self.requests = []

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append({"auth": request.headers.get("authorization"), "body": body})
        schema = body["response_format"]["json_schema"]["schema"]["properties"]
        if "answer" in schema:
            content = {
                "answer": "The development document says no OCR was performed.",
                "found": True,
                "citations": [{"source": "S1", "quote": "no OCR was performed"}],
            }
        else:
            content = {
                "title": "Heating invoice",
                "summary": "An invoice.",
                "document_type": "Invoice",
                "tags": ["Utilities"],
                "dates": [],
                "amounts": [{"value": "84.20", "currency": "EUR"}],
                "senders": ["City Utilities"],
            }
        return httpx2.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 400, "completion_tokens": 60, "cost": 0.00012},
            },
        )


@pytest.fixture
def openrouter(monkeypatch):
    fake = FakeOpenRouter()
    provider = functools.partial(
        assistant.OpenAICompatibleProvider, transport=httpx2.MockTransport(fake)
    )
    monkeypatch.setattr(assistant, "OpenAICompatibleProvider", provider)
    return fake


def give_key(client, headers, pg_engine, email, models=("or_gpt4o_mini",)):
    saved = client.put(f"{API}/ai/openrouter", headers=headers, json={"api_key": KEY})
    assert saved.status_code in (200, 204), saved.text
    with pg_engine.begin() as connection:
        connection.execute(
            update(User).where(User.email == email).values(ocr_llm_models=list(models))
        )


def status(client, headers):
    return client.get(f"{API}/ai/openrouter", headers=headers).json()


def ask(client, headers, question="Was OCR performed on the development document?"):
    conversation = client.post(f"{API}/conversations", headers=headers, json={}).json()["id"]
    return client.post(
        f"{API}/conversations/{conversation}/messages",
        headers=headers,
        json={"content": question},
    )


def test_chat_uses_the_users_own_key(make_app, pg_engine, openrouter):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "own-key@example.com")
        processed_document(client, headers)
        assert status(client, headers)["assistant"] == "none"
        assert ask(client, headers).status_code == 503  # No key yet.
        assert openrouter.requests == []

        give_key(client, headers, pg_engine, "own-key@example.com")
        assert status(client, headers) | {"configured": True} == {
            "configured": True,
            "assistant": "own_key",
            "assistant_model": "GPT-4o mini",
        }
        response = ask(client, headers)
    assert response.status_code == 200, response.text
    reply = response.json()["assistant_message"]
    assert reply["content"].startswith("The development document says")
    assert reply["citations"][0]["quote"] == "no OCR was performed"
    (sent,) = openrouter.requests
    assert sent["auth"] == f"Bearer {KEY}" and sent["body"]["model"] == MODEL_SLUG
    assert sent["body"]["usage"] == {"include": True}
    with pg_engine.connect() as connection:
        row = connection.execute(
            select(ChatMessage.model, ChatMessage.input_tokens, ChatMessage.cost_usd).where(
                ChatMessage.role == "assistant"
            )
        ).one()
    assert tuple(row) == (MODEL_SLUG, 400, Decimal("0.0001200000"))  # Cost from OpenRouter.


def test_own_key_wins_over_the_development_fake(make_app, pg_engine, openrouter):
    with TestClient(make_app(ai_backend="development_fake")) as client:
        headers = sign_up(client, "fake-and-key@example.com")
        processed_document(client, headers)
        assert status(client, headers)["assistant"] == "development_fake"
        fake = ask(client, headers).json()["assistant_message"]["content"]
        assert fake.startswith("DEVELOPMENT FAKE") and openrouter.requests == []

        give_key(client, headers, pg_engine, "fake-and-key@example.com")
        assert status(client, headers)["assistant"] == "own_key"
        real = ask(client, headers).json()["assistant_message"]["content"]
    assert real.startswith("The development document says") and len(openrouter.requests) == 1


def test_a_key_without_a_picked_model_is_not_used(make_app, pg_engine, openrouter):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "key-no-model@example.com")
        processed_document(client, headers)
        give_key(client, headers, pg_engine, "key-no-model@example.com", models=())
        assert status(client, headers)["assistant"] == "none"
        assert ask(client, headers).status_code == 503


def test_server_model_overrides_users_keys(make_app, pg_engine, openrouter, settings):
    settings.llm_base_url, settings.llm_model = "http://server-llm.invalid/v1", "server-model"
    with TestClient(make_app(ai_backend="openai_compatible")) as client:
        headers = sign_up(client, "server-wins@example.com")
        give_key(client, headers, pg_engine, "server-wins@example.com")
        assert status(client, headers) == {
            "configured": True,
            "assistant": "server",
            "assistant_model": None,
        }


# Metadata suggestions in the worker -------------------------------------------------------


class Pages:
    async def process(self, job, source, workdir, report):
        return DocumentResult((PageResult(1, "Invoice from City Utilities, 84.20 EUR"),))


@pytest.mark.anyio
async def test_suggestions_use_the_uploaders_key_and_record_the_cost(
    settings, sessions, worker_storage, add_job, archive, pg_engine, openrouter
):
    with pg_engine.begin() as connection:
        connection.execute(
            update(User)
            .where(User.id == archive.user_a)
            .values(
                openrouter_key=SecretBox(settings).encrypt(KEY), ocr_llm_models=["or_gpt4o_mini"]
            )
        )
    ref = add_job(created_by=archive.user_a)  # An "Auto-detect" upload: no LLM for OCR.
    settings.worker_poll_seconds, settings.worker_shutdown_grace_seconds = 0.05, 0
    metadata = MetadataExtractor(settings, sessions, JobAssistant(settings, sessions, server=None))
    worker = Worker(settings, sessions, worker_storage, Pages(), metadata=metadata)
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        for _ in range(200):
            async with sessions() as session:
                job = await session.get(ProcessingJob, ref.job_id)
                usage = (await session.scalars(select(LlmUsage))).all()
            if job.status == "completed" and usage:
                break
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)

    async with sessions() as session:
        document = await session.get(Document, ref.document_id)
        (record,) = (await session.scalars(select(LlmUsage))).all()
    assert document.ai_suggestions["title"] == "Heating invoice"
    assert document.title is None  # Still only a suggestion.
    assert (record.purpose, record.model, record.user_id) == (
        "metadata",
        MODEL_SLUG,
        archive.user_a,
    )
    assert record.cost_usd == Decimal("0.0001200000")
    assert openrouter.requests[0]["auth"] == f"Bearer {KEY}"


@pytest.mark.anyio
async def test_no_key_and_no_server_model_skips_suggestions(
    settings, sessions, worker_storage, add_job, archive, openrouter, caplog
):
    caplog.set_level("INFO", logger="ocr.worker")
    ref = add_job(created_by=archive.user_a)
    metadata = MetadataExtractor(settings, sessions, JobAssistant(settings, sessions, server=None))
    async with sessions() as session:
        job = await session.get(ProcessingJob, ref.job_id)
    claimed = type("Job", (), {"job_id": ref.job_id, "created_by": archive.user_a, "llm_usage": []})
    assert await metadata.suggest(claimed) is False
    assert "ai_metadata_skipped" in caplog.text and "reason=no_model" in caplog.text
    assert openrouter.requests == [] and job is not None
