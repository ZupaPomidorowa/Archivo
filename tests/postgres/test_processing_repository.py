from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.models import Document, DocumentPage, ProcessingJob
from app.repositories.processing import ProcessingRepository
from app.services.processing_results import (
    ERROR_MESSAGES,
    DocumentResult,
    PageCountMismatch,
    PageResult,
)

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]

WORKER = "worker-1"


def repo(session, ref):
    return ProcessingRepository(session, ref.workspace_id)


async def claim(sessions, ref, *, worker_id=WORKER, lease_seconds=60):
    async with sessions.begin() as session:
        return await repo(session, ref).claim(
            ref.document_id, ref.job_id, worker_id=worker_id, lease_seconds=lease_seconds
        )


async def load(sessions, ref):
    async with sessions() as session:
        job = await session.get(ProcessingJob, ref.job_id)
        document = await session.get(Document, ref.document_id)
        pages = (
            await session.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == ref.document_id)
                .order_by(DocumentPage.page_number)
            )
        ).all()
        return job, document, pages


def result(*texts, pdf=None):
    pages = tuple(PageResult(n, text, "eng", 0.5) for n, text in enumerate(texts, start=1))
    return DocumentResult(pages, pdf)


async def test_claim_starts_job_with_database_clock_lease(sessions, add_job):
    ref = add_job(page_count=3, ocr_languages=["deu"])
    claimed = await claim(sessions, ref, lease_seconds=60)
    assert claimed.job_id == ref.job_id and claimed.page_count == 3
    assert claimed.ocr_languages == ("deu",) and claimed.media_type == "application/pdf"
    job, document, _ = await load(sessions, ref)
    assert job.status == document.status == "processing"
    assert job.progress == 5 and job.worker_id == WORKER and job.claim_count == 1
    assert job.lease_expires_at - job.started_at == timedelta(seconds=60)
    assert await claim(sessions, ref, worker_id="worker-2") is None  # Duplicate delivery.


@pytest.mark.parametrize(
    "job",
    [{"submitted_at": None}, {"processing_mode": "development_fake"}],
    ids=["not-submitted", "fake"],
)
async def test_unclaimable_jobs_are_skipped(sessions, add_job, job):
    ref = add_job(**job)
    assert await claim(sessions, ref) is None
    assert (await load(sessions, ref))[0].status == "queued"


async def test_trashed_document_is_not_claimed(sessions, add_job, pg_engine):
    ref = add_job()
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document).values(
                deleted_at=func.now(), restore_until=func.now() + timedelta(hours=720)
            )
        )
    assert await claim(sessions, ref) is None


async def test_heartbeat_renews_lease_and_reports_ownership(sessions, add_job, pg_engine):
    ref = add_job()
    await claim(sessions, ref, lease_seconds=60)

    async def beat(progress, worker_id=WORKER):
        async with sessions.begin() as session:
            return await repo(session, ref).heartbeat(
                ref.document_id,
                ref.job_id,
                worker_id=worker_id,
                progress=progress,
                lease_seconds=600,
            )

    assert await beat(40) == "ok"
    assert await beat(20) == "ok"  # Progress never goes backwards...
    job, _, _ = await load(sessions, ref)
    assert job.progress == 40 and job.lease_expires_at - job.started_at >= timedelta(seconds=600)
    assert await beat(250) == "ok"
    assert (await load(sessions, ref))[0].progress == 99  # ...and stays below 100.
    assert await beat(50, worker_id="other") == "lost"
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document).values(
                deleted_at=func.now(), restore_until=func.now() + timedelta(hours=720)
            )
        )
    assert await beat(50) == "trashed"


async def test_complete_writes_pages_and_keeps_corrections(sessions, add_job, pg_engine):
    ref = add_job(page_count=2)
    with pg_engine.begin() as connection:
        connection.execute(
            DocumentPage.__table__.insert().values(
                workspace_id=ref.workspace_id,
                document_id=ref.document_id,
                page_number=1,
                ocr_text="old text",
                corrected_text="user correction",
            )
        )
        connection.execute(
            update(Document)
            .where(Document.id == ref.document_id)
            .values(searchable_pdf_storage_key="a" * 32)
        )
    await claim(sessions, ref)
    async with sessions.begin() as session:
        saved, replaced = await repo(session, ref).complete(
            ref.document_id,
            ref.job_id,
            worker_id=WORKER,
            result=result("first page", "second page"),
            searchable_pdf_key="b" * 32,
        )
    assert saved and replaced == "a" * 32
    job, document, pages = await load(sessions, ref)
    assert job.status == document.status == "completed"
    assert job.progress == 100 and job.worker_id is None and job.lease_expires_at is None
    assert document.page_count == 2 and document.searchable_pdf_storage_key == "b" * 32
    assert [(p.ocr_text, p.corrected_text, p.revision) for p in pages] == [
        ("first page", "user correction", 2),
        ("second page", None, 1),
    ]
    assert pages[0].language == "eng" and pages[0].confidence == 0.5


async def test_complete_by_another_worker_writes_nothing(sessions, add_job):
    ref = add_job()
    await claim(sessions, ref)
    async with sessions.begin() as session:
        outcome = await repo(session, ref).complete(
            ref.document_id,
            ref.job_id,
            worker_id="other",
            result=result("text"),
            searchable_pdf_key=None,
        )
    assert outcome == (False, None)
    job, _, pages = await load(sessions, ref)
    assert job.status == "processing" and pages == []


async def test_fail_uses_fixed_message(sessions, add_job):
    ref = add_job()
    await claim(sessions, ref)
    async with sessions.begin() as session:
        assert await repo(session, ref).fail(
            ref.document_id, ref.job_id, worker_id=WORKER, code="ocr_failed"
        )
    job, document, _ = await load(sessions, ref)
    assert job.status == document.status == "failed" and job.progress is None
    assert (job.error_code, job.error_message) == ("ocr_failed", ERROR_MESSAGES["ocr_failed"])
    assert job.worker_id is None and job.lease_expires_at is None


async def test_release_requeues_without_counting_the_claim(sessions, add_job):
    ref = add_job()
    await claim(sessions, ref)
    async with sessions.begin() as session:
        assert await repo(session, ref).release(ref.document_id, ref.job_id, worker_id=WORKER)
        assert not await repo(session, ref).release(ref.document_id, ref.job_id, worker_id=WORKER)
    job, document, _ = await load(sessions, ref)
    assert job.status == document.status == "queued"
    assert job.claim_count == 0 and job.started_at is None and job.progress is None
    assert job.submitted_at is not None  # Still in the queue.
    assert await claim(sessions, ref) is not None


async def test_recover_requeues_expired_lease_then_fails_crash_loops(sessions, add_job):
    ref = add_job()

    async def recover():
        async with sessions.begin() as session:
            return await repo(session, ref).recover(ref.document_id, ref.job_id, max_claims=2)

    await claim(sessions, ref, lease_seconds=60)
    assert await recover() is None  # Lease still valid.
    await claim(sessions, ref, worker_id="other")  # Already processing: no change.
    async with sessions.begin() as session:
        await session.execute(
            update(ProcessingJob).values(lease_expires_at=func.now() - timedelta(seconds=1))
        )
    assert await recover() == "requeued"
    job, document, _ = await load(sessions, ref)
    assert job.status == document.status == "queued" and job.claim_count == 1

    await claim(sessions, ref, lease_seconds=-1)  # Second claim, expired at once.
    assert await recover() == "failed"
    job, document, _ = await load(sessions, ref)
    assert job.status == document.status == "failed"
    assert job.error_code == "processing_failed" and job.claim_count == 2


async def test_external_processing_requires_a_lease(add_job, pg_engine):
    add_job()
    with pytest.raises(IntegrityError, match="lease_while_processing"):
        with pg_engine.begin() as connection:
            connection.execute(
                update(ProcessingJob).values(status="processing", started_at=func.now())
            )


async def test_complete_refuses_a_result_with_fewer_pages(sessions, add_job, pg_engine):
    ref = add_job(page_count=2)
    with pg_engine.begin() as connection:
        for number in (1, 2):
            connection.execute(
                DocumentPage.__table__.insert().values(
                    workspace_id=ref.workspace_id,
                    document_id=ref.document_id,
                    page_number=number,
                    ocr_text=f"page {number}",
                    corrected_text="kept" if number == 2 else None,
                )
            )
    await claim(sessions, ref)
    with pytest.raises(PageCountMismatch):
        async with sessions.begin() as session:
            await repo(session, ref).complete(
                ref.document_id,
                ref.job_id,
                worker_id=WORKER,
                result=result("only page"),
                searchable_pdf_key=None,
            )
    job, document, pages = await load(sessions, ref)
    assert job.status == "processing" and document.page_count == 2
    assert [(p.ocr_text, p.corrected_text) for p in pages] == [("page 1", None), ("page 2", "kept")]
