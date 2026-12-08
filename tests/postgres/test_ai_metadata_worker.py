"""AI metadata through the real worker loop: suggestions after OCR, confirmed data untouched."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, insert, update

from app.llm.base import LLMRequest, LLMResponse, LLMTransientError, LLMUsage
from app.llm.fake import DevelopmentFakeLLM
from app.models import Document, DocumentPage, ProcessingJob, Tag
from app.repositories.processing import ProcessingRepository
from app.services.processing_results import DocumentResult, PageResult
from app.worker.metadata import MetadataExtractor
from app.worker.runner import Worker

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]

ANSWER = {
    "title": "Electricity bill March 2024",
    "summary": "Monthly bill.",
    "document_type": "Invoice",
    "tags": ["Utilities"],
    "dates": ["2024-03-31"],
    "amounts": [{"value": "84.20", "currency": "EUR"}],
    "senders": ["City Utilities"],
}


class Pages:
    def __init__(self, *texts):
        self.texts = texts

    async def process(self, job, source, workdir, report):
        return DocumentResult(tuple(PageResult(n, t) for n, t in enumerate(self.texts, 1)))


class ScriptedLLM:
    name, model = "scripted", "scripted-model"

    def __init__(self, outcome, before=None):
        self.outcome, self.before, self.requests = outcome, before, []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if self.before:
            self.before()
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return LLMResponse("", LLMUsage(self.name, self.model, 10, 5), data=self.outcome)


@pytest.fixture
def run_with(settings, sessions, worker_storage):
    settings.worker_poll_seconds = 0.05
    settings.worker_shutdown_grace_seconds = 0

    async def run(processor, llm, ref):
        metadata = MetadataExtractor(settings, sessions, llm)
        worker = Worker(settings, sessions, worker_storage, processor, metadata=metadata)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop))
        try:
            for _ in range(400):
                async with sessions() as session:
                    job = await session.get(ProcessingJob, ref.job_id)
                if job.status in {"completed", "failed"}:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)  # The AI step runs right after completion.
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)
        async with sessions() as session:
            return (
                await session.get(ProcessingJob, ref.job_id),
                await session.get(Document, ref.document_id),
            )

    return run


def add_tag(pg_engine, workspace_id, name):
    with pg_engine.begin() as connection:
        connection.execute(insert(Tag).values(workspace_id=workspace_id, name=name))


async def test_suggestions_are_saved_without_touching_confirmed_data(
    run_with, add_job, pg_engine, archive
):
    ref = add_job()
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document)
            .where(Document.id == ref.document_id)
            .values(title="My own title", confirmed_metadata={"senders": ["Kept"]})
        )
    add_tag(pg_engine, ref.workspace_id, "Utilities")
    add_tag(pg_engine, archive.workspace_b, "Secret other workspace tag")
    llm = ScriptedLLM(ANSWER)

    job, document = await run_with(Pages("Invoice from City Utilities, total 84.20 EUR"), llm, ref)

    assert job.status == "completed" and job.progress == 100
    assert document.ai_suggestions == {
        "title": "Electricity bill March 2024",
        "summary": "Monthly bill.",
        "document_type": "Invoice",
        "tags": ["Utilities"],
        "metadata": {
            "dates": ["2024-03-31"],
            "amounts": [{"value": "84.20", "currency": "EUR"}],
            "senders": ["City Utilities"],
        },
    }
    assert document.title == "My own title"
    assert document.confirmed_metadata == {"senders": ["Kept"]}
    (request,) = llm.requests
    assert "Invoice from City Utilities" in request.prompt
    assert "Existing tags: Invoice, Utilities" in request.prompt  # "Invoice" is a fixture tag.
    assert "Secret other workspace tag" not in request.prompt


async def test_ai_failure_never_changes_the_completed_job(run_with, add_job, caplog):
    ref = add_job()
    llm = ScriptedLLM(LLMTransientError("status 503"))
    job, document = await run_with(Pages("Some text"), llm, ref)
    assert (job.status, job.error_code) == ("completed", None)
    assert document.ai_suggestions is None and document.status == "completed"
    assert "ai_metadata_failed" in caplog.text and "LLMTransientError" in caplog.text
    assert "Some text" not in caplog.text


async def test_blank_documents_skip_the_model(run_with, add_job):
    ref = add_job()
    llm = ScriptedLLM(ANSWER)
    job, document = await run_with(Pages("   ", ""), llm, ref)
    assert job.status == "completed" and llm.requests == []
    assert document.ai_suggestions is None


async def test_document_trashed_during_the_ai_call_gets_no_suggestions(
    run_with, add_job, pg_engine
):
    ref = add_job()

    def trash():
        with pg_engine.begin() as connection:
            connection.execute(
                update(Document)
                .where(Document.id == ref.document_id)
                .values(deleted_at=func.now(), restore_until=func.now() + timedelta(hours=720))
            )

    llm = ScriptedLLM(ANSWER, before=trash)
    job, document = await run_with(Pages("Text"), llm, ref)
    assert job.status == "completed" and len(llm.requests) == 1
    assert document.deleted_at is not None and document.ai_suggestions is None


async def test_development_fake_gives_labelled_suggestions(run_with, add_job):
    ref = add_job()

    class RecordingFake(DevelopmentFakeLLM):
        requests = []

        async def complete(self, request):
            self.requests.append(request)
            return await super().complete(request)

    _, document = await run_with(Pages("Text"), RecordingFake(), ref)
    assert document.ai_suggestions["title"].startswith("DEVELOPMENT FAKE")


async def test_effective_text_and_vocabulary_are_workspace_scoped(
    sessions, add_job, pg_engine, archive, document_values
):
    ref = add_job()
    with pg_engine.begin() as connection:
        for number, ocr, corrected in ((1, "ocr one", "corrected one"), (2, "ocr two", None)):
            connection.execute(
                insert(DocumentPage).values(
                    workspace_id=ref.workspace_id,
                    document_id=ref.document_id,
                    page_number=number,
                    ocr_text=ocr,
                    corrected_text=corrected,
                )
            )
        for workspace_id, kind, trashed in (
            (ref.workspace_id, "Invoice", False),
            (ref.workspace_id, "invoice draft", True),
            (archive.workspace_b, "Other workspace type", False),
        ):
            values = document_values(workspace_id, document_type=kind)
            if trashed:
                values |= {
                    "deleted_at": func.now(),
                    "restore_until": func.now() + timedelta(hours=720),
                }
            connection.execute(insert(Document).values(values))
    add_tag(pg_engine, ref.workspace_id, "b-tag")
    add_tag(pg_engine, ref.workspace_id, "A-tag")
    async with sessions() as session:
        repository = ProcessingRepository(session, ref.workspace_id)
        assert await repository.effective_pages(ref.document_id) == [
            (1, "corrected one"),
            (2, "ocr two"),
        ]
        tags, kinds = await repository.vocabulary(100)
        assert tags == ["A-tag", "b-tag", "Invoice"] and kinds == ["Invoice"]  # Case-insensitive.
        other = ProcessingRepository(session, archive.workspace_b)
        assert await other.effective_pages(ref.document_id) is None
