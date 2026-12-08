import asyncio
import time
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select, update

from app.core.context import WorkspaceContext
from app.models import Document, DocumentPage, ProcessingJob
from app.repositories.processing import ProcessingRepository
from app.services.processing_results import ERROR_MESSAGES, DocumentResult, PageResult
from app.services.trash import TrashPurgeService
from app.worker.errors import PermanentError, TransientError
from app.worker.runner import Worker

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]


class FakeProcessor:
    """Deterministic stand-in for the OCR pipeline; records what the worker asked it to do."""

    def __init__(self, *, delay=0.0, failures=None, pdf=False):
        self.delay, self.failures, self.pdf = delay, failures or {}, pdf
        self.release = asyncio.Event()
        self.release.set()
        self.started, self.cancelled = [], []
        self.running = self.max_running = 0

    async def process(self, job, source, workdir, report):
        self.started.append(job.job_id)
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        try:
            assert source.read_bytes().startswith(b"original ")  # A private copy.
            report(50)
            await self.release.wait()
            await asyncio.sleep(self.delay)
            if job.document_id in self.failures:
                raise self.failures[job.document_id]
            pdf = None
            if self.pdf:
                pdf = workdir / "searchable.pdf"
                pdf.write_bytes(b"%PDF-1.7 searchable")
            pages = tuple(
                PageResult(number, f"Page {number}", "eng", 0.8)
                for number in range(1, (job.page_count or 1) + 1)
            )
            return DocumentResult(pages, pdf)
        except asyncio.CancelledError:
            self.cancelled.append(job.job_id)
            raise
        finally:
            self.running -= 1


@pytest.fixture
def make_worker(settings, sessions, worker_storage):
    settings.worker_poll_seconds = 0.05
    settings.worker_lease_seconds = 1.5  # Heartbeat every 0.5 s.
    settings.worker_shutdown_grace_seconds = 0
    settings.worker_concurrency = 2

    def make(processor, **options):
        return Worker(settings, sessions, worker_storage, processor, **options)

    return make


@asynccontextmanager
async def running(*workers):
    stop = asyncio.Event()
    tasks = [asyncio.create_task(worker.run(stop)) for worker in workers]
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)


async def job_row(sessions, ref):
    async with sessions() as session:
        return await session.get(ProcessingJob, ref.job_id)


async def until(check, seconds=10):
    deadline = time.monotonic() + seconds
    while not await check():
        assert time.monotonic() < deadline, "condition not reached in time"
        await asyncio.sleep(0.05)


def statuses(sessions, refs, wanted):
    async def check():
        for ref in refs:
            if (await job_row(sessions, ref)).status not in wanted:
                return False
        return True

    return check


def trash(pg_engine, ref):
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document)
            .where(Document.id == ref.document_id)
            .values(deleted_at=func.now(), restore_until=func.now() + timedelta(hours=720))
        )


async def test_documents_are_processed_concurrently(make_worker, add_job, archive, sessions):
    refs = [add_job(page_count=2) for _ in range(2)]
    refs += [add_job(workspace_id=archive.workspace_b) for _ in range(2)]
    processor = FakeProcessor(delay=0.2)
    async with running(make_worker(processor)):
        await until(statuses(sessions, refs, {"completed"}))
    assert processor.max_running == 2 and sorted(processor.started) == sorted(
        r.job_id for r in refs
    )
    async with sessions() as session:
        for ref in refs:
            job = await session.get(ProcessingJob, ref.job_id)
            document = await session.get(Document, ref.document_id)
            assert job.progress == 100 and job.claim_count == 1 and job.worker_id is None
            assert document.status == "completed"
        pages = (
            await session.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == refs[0].document_id)
                .order_by(DocumentPage.page_number)
            )
        ).all()
        assert [(p.page_number, p.ocr_text, p.confidence) for p in pages] == [
            (1, "Page 1", 0.8),
            (2, "Page 2", 0.8),
        ]


async def test_one_failure_does_not_stop_other_documents(make_worker, add_job, sessions):
    invalid, crashing, fine = add_job(), add_job(), add_job()
    processor = FakeProcessor(
        failures={
            invalid.document_id: PermanentError("invalid_document"),
            crashing.document_id: RuntimeError("secret /srv/path and document text"),
        }
    )
    async with running(make_worker(processor)):
        await until(statuses(sessions, [invalid, crashing, fine], {"completed", "failed"}))
    assert (await job_row(sessions, fine)).status == "completed"
    first, second = await job_row(sessions, invalid), await job_row(sessions, crashing)
    assert (first.error_code, first.error_message) == (
        "invalid_document",
        ERROR_MESSAGES["invalid_document"],
    )
    assert second.error_code == "processing_failed" and "secret" not in second.error_message


async def test_exhausted_retries_fail_with_processing_failed(
    make_worker, add_job, sessions, caplog
):
    ref = add_job()
    processor = FakeProcessor(failures={ref.document_id: TransientError()})
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"failed"}))
    job = await job_row(sessions, ref)
    assert (job.error_code, job.error_message) == (
        "processing_failed",
        ERROR_MESSAGES["processing_failed"],
    )
    assert "job_retries_exhausted" in caplog.text


async def test_searchable_pdf_is_stored(make_worker, add_job, sessions, worker_storage):
    ref = add_job()
    async with running(make_worker(FakeProcessor(pdf=True))):
        await until(statuses(sessions, [ref], {"completed"}))
    async with sessions() as session:
        key = (await session.get(Document, ref.document_id)).searchable_pdf_storage_key
    with worker_storage.open(key) as stored:
        assert stored.read() == b"%PDF-1.7 searchable"


async def test_duplicate_workers_process_each_job_once(make_worker, add_job, sessions):
    refs = [add_job() for _ in range(5)]
    processor = FakeProcessor(delay=0.1)
    async with running(make_worker(processor), make_worker(processor)):
        await until(statuses(sessions, refs, {"completed"}))
    assert sorted(processor.started) == sorted(ref.job_id for ref in refs)


async def test_crashed_workers_job_is_recovered(make_worker, add_job, sessions):
    ref = add_job()
    async with sessions.begin() as session:  # A worker claimed it, then died.
        await ProcessingRepository(session, ref.workspace_id).claim(
            ref.document_id, ref.job_id, worker_id="crashed", lease_seconds=-1
        )
    async with running(make_worker(FakeProcessor())):
        await until(statuses(sessions, [ref], {"completed"}))
    assert (await job_row(sessions, ref)).claim_count == 2


async def test_crash_loop_fails_after_max_claims(make_worker, add_job, sessions, settings):
    ref = add_job(claim_count=settings.worker_max_claims - 1)
    async with sessions.begin() as session:
        await ProcessingRepository(session, ref.workspace_id).claim(
            ref.document_id, ref.job_id, worker_id="crashed", lease_seconds=-1
        )
    processor = FakeProcessor()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"failed"}))
    assert (await job_row(sessions, ref)).error_code == "processing_failed"
    assert processor.started == []


async def test_trashed_document_is_released_and_resumes_after_restore(
    make_worker, add_job, sessions, pg_engine
):
    ref = add_job()
    processor = FakeProcessor()
    processor.release.clear()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"processing"}))
        trash(pg_engine, ref)
        await until(statuses(sessions, [ref], {"queued"}))
        assert processor.cancelled == [ref.job_id]
        assert (await job_row(sessions, ref)).claim_count == 0
        processor.release.set()
        with pg_engine.begin() as connection:
            connection.execute(update(Document).values(deleted_at=None, restore_until=None))
        await until(statuses(sessions, [ref], {"completed"}))


async def test_cancel_deletes_original_and_stops_running_processor(
    make_worker, add_job, sessions, archive, worker_storage
):
    ref = add_job()
    processor = FakeProcessor()
    processor.release.clear()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"processing"}))
        async with sessions() as session:
            original_key = (await session.get(Document, ref.document_id)).original_storage_key
        await TrashPurgeService(sessions, worker_storage).cancel_job(
            WorkspaceContext(archive.workspace_a, archive.user_a), ref.job_id
        )

        async def stopped():
            return processor.cancelled == [ref.job_id]

        await until(stopped)
        assert await job_row(sessions, ref) is None
        async with sessions() as session:
            assert await session.get(Document, ref.document_id) is None
            assert not (
                await session.scalars(
                    select(DocumentPage.page_number).where(
                        DocumentPage.document_id == ref.document_id
                    )
                )
            ).all()
        with pytest.raises(FileNotFoundError):
            worker_storage.open(original_key)


async def test_lost_lease_writes_nothing(make_worker, add_job, sessions, pg_engine):
    ref = add_job()
    processor = FakeProcessor()
    processor.release.clear()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"processing"}))
        with pg_engine.begin() as connection:  # Another worker took the job over.
            connection.execute(
                update(ProcessingJob).values(
                    worker_id="other", lease_expires_at=func.now() + timedelta(hours=1)
                )
            )

        async def cancelled():
            return processor.cancelled == [ref.job_id]

        await until(cancelled)
    job = await job_row(sessions, ref)
    assert job.status == "processing" and job.worker_id == "other"


async def test_purged_document_is_dropped(make_worker, add_job, sessions, pg_engine):
    ref = add_job()
    processor = FakeProcessor()
    processor.release.clear()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"processing"}))
        with pg_engine.begin() as connection:
            connection.execute(delete(Document).where(Document.id == ref.document_id))

        async def cancelled():
            return processor.cancelled == [ref.job_id]

        await until(cancelled)
    assert await job_row(sessions, ref) is None


async def test_shutdown_releases_in_flight_jobs(make_worker, add_job, sessions):
    ref = add_job()
    processor = FakeProcessor()
    processor.release.clear()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"processing"}))
    job = await job_row(sessions, ref)
    assert job.status == "queued" and job.claim_count == 0 and job.worker_id is None
    assert processor.cancelled == [ref.job_id]


async def test_job_timeout_fails_the_job(make_worker, add_job, sessions, settings):
    settings.worker_job_timeout_seconds = 0.3
    ref = add_job()
    processor = FakeProcessor()
    processor.release.clear()
    async with running(make_worker(processor)):
        await until(statuses(sessions, [ref], {"failed"}))
    assert (await job_row(sessions, ref)).error_code == "processing_failed"
