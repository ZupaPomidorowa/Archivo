"""Reprocessing with corrections, trash purge by the worker, and orphaned files."""

import asyncio
import io
import logging
import os
import time
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, update

from app.models import Document, DocumentPage, ProcessingJob
from app.services.processing_results import DocumentResult, PageResult
from app.services.storage_sweep import StorageSweepService
from app.services.trash import TrashPurgeService
from app.worker.maintenance import maintenance_cycle, run_maintenance
from app.worker.runner import Worker

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]


class Pages:
    """A processor that returns fixed page texts and a searchable PDF."""

    def __init__(self, *texts):
        self.texts = texts

    async def process(self, job, source, workdir, report):
        pdf = workdir / "searchable.pdf"
        pdf.write_bytes(b"%PDF-1.7 " + uuid4().bytes)
        pages = tuple(PageResult(n, text, "eng", 0.9) for n, text in enumerate(self.texts, 1))
        return DocumentResult(pages, pdf)


@pytest.fixture
def run_job(settings, sessions, worker_storage):
    settings.worker_poll_seconds = 0.05
    settings.worker_shutdown_grace_seconds = 0

    async def run(processor, ref):
        stop = asyncio.Event()
        task = asyncio.create_task(Worker(settings, sessions, worker_storage, processor).run(stop))
        try:
            for _ in range(400):
                async with sessions() as session:
                    job = await session.get(ProcessingJob, ref.job_id)
                if job.status in {"completed", "failed"}:
                    return job
                await asyncio.sleep(0.05)
            raise AssertionError("job did not finish")
        finally:
            stop.set()
            await asyncio.wait_for(task, 10)

    return run


def new_job(pg_engine, ref):
    """A second processing run for the same document (what a reprocess would create)."""
    with pg_engine.begin() as connection:
        job_id = connection.execute(
            insert(ProcessingJob)
            .values(
                workspace_id=ref.workspace_id,
                document_id=ref.document_id,
                submitted_at=func.now(),
            )
            .returning(ProcessingJob.id)
        ).scalar_one()
    return type(ref)(workspace_id=ref.workspace_id, document_id=ref.document_id, job_id=job_id)


async def pages_of(sessions, ref):
    async with sessions() as session:
        return (
            await session.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == ref.document_id)
                .order_by(DocumentPage.page_number)
            )
        ).all()


async def document_of(sessions, ref):
    async with sessions() as session:
        return await session.get(Document, ref.document_id)


def correct(pg_engine, ref, page, text_):
    with pg_engine.begin() as connection:
        connection.execute(
            update(DocumentPage)
            .where(DocumentPage.document_id == ref.document_id, DocumentPage.page_number == page)
            .values(corrected_text=text_, revision=DocumentPage.revision + 1)
        )


async def test_reprocessing_keeps_corrections_and_replaces_the_pdf(
    run_job, add_job, pg_engine, sessions, worker_storage
):
    ref = add_job(page_count=2)
    assert (await run_job(Pages("first scan", "second scan"), ref)).status == "completed"
    first_pdf = (await document_of(sessions, ref)).searchable_pdf_storage_key
    correct(pg_engine, ref, 1, "corrected by the user")

    second = new_job(pg_engine, ref)
    assert (await run_job(Pages("rescanned one", "rescanned two"), second)).status == "completed"

    pages = await pages_of(sessions, ref)
    assert [(p.ocr_text, p.corrected_text, p.revision) for p in pages] == [
        ("rescanned one", "corrected by the user", 3),
        ("rescanned two", None, 2),
    ]
    document = await document_of(sessions, ref)
    assert document.searchable_pdf_storage_key not in {None, first_pdf}
    with pytest.raises(FileNotFoundError):
        worker_storage.open(first_pdf)  # The replaced PDF is deleted.
    with pg_engine.connect() as connection:  # Search still uses the correction.
        hits = connection.scalars(
            select(DocumentPage.page_number).where(
                DocumentPage.document_id == ref.document_id,
                DocumentPage.search_vector.op("@@")(func.plainto_tsquery("simple", "corrected")),
            )
        ).all()
    assert hits == [1]


async def test_shorter_result_never_drops_corrected_pages(
    run_job, add_job, pg_engine, sessions, worker_storage, caplog
):
    ref = add_job(page_count=2)
    await run_job(Pages("one", "two"), ref)
    correct(pg_engine, ref, 2, "precious correction")
    before = (await document_of(sessions, ref)).searchable_pdf_storage_key
    stored = {entry.name for entry in worker_storage.entries()}

    job = await run_job(Pages("only one page"), new_job(pg_engine, ref))
    assert (job.status, job.error_code) == ("failed", "processing_failed")
    assert "page_count_mismatch" in caplog.text
    pages = await pages_of(sessions, ref)
    assert [(p.ocr_text, p.corrected_text) for p in pages] == [
        ("one", None),
        ("two", "precious correction"),
    ]
    document = await document_of(sessions, ref)
    assert document.page_count == 2 and document.searchable_pdf_storage_key == before
    assert {entry.name for entry in worker_storage.entries()} == stored  # New PDF removed.


def age(storage, name, hours):
    path = storage.root / name
    old = time.time() - hours * 3600
    os.utime(path, (old, old))


def expire(pg_engine, ref):
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document)
            .where(Document.id == ref.document_id)
            .values(
                deleted_at=func.now() - timedelta(days=31),
                restore_until=func.now() - timedelta(days=1),
            )
        )


async def test_maintenance_purges_expired_trash_and_only_reports_orphans(
    add_job, pg_engine, sessions, worker_storage, caplog
):
    kept, expired = add_job(), add_job()
    expire(pg_engine, expired)
    async with sessions() as session:
        expired_key = (await session.get(Document, expired.document_id)).original_storage_key
        kept_key = (await session.get(Document, kept.document_id)).original_storage_key
    orphan = worker_storage.save(io.BytesIO(b"left behind"), max_bytes=100).key
    recent = worker_storage.save(io.BytesIO(b"upload in flight"), max_bytes=100).key
    for name in (orphan, kept_key):
        age(worker_storage, name, 48)

    caplog.set_level(logging.INFO)
    purge, sweep = (
        TrashPurgeService(sessions, worker_storage),
        StorageSweepService(sessions, worker_storage),
    )
    await maintenance_cycle(purge, sweep)

    assert await document_of(sessions, expired) is None
    names = {entry.name for entry in worker_storage.entries()}
    assert expired_key not in names  # Purged with its document.
    assert {orphan, recent, kept_key} <= names  # Orphans are reported, never deleted here.
    assert "storage_orphans_found count=1" in caplog.text


async def test_orphan_sweep_deletes_only_old_unreferenced_files(add_job, sessions, worker_storage):
    ref = add_job()
    async with sessions() as session:
        referenced = (await session.get(Document, ref.document_id)).original_storage_key
    orphan = worker_storage.save(io.BytesIO(b"orphan"), max_bytes=100).key
    recent = worker_storage.save(io.BytesIO(b"recent"), max_bytes=100).key
    partial = f".{uuid4().hex}.part"
    (worker_storage.root / partial).write_bytes(b"half an upload")
    (worker_storage.root / "README").write_text("not ours")
    for name in (referenced, orphan, partial, "README"):
        age(worker_storage, name, 30)

    sweep = StorageSweepService(sessions, worker_storage)
    report = await sweep.find_orphans()
    assert {entry.name for entry in report.files} == {orphan, partial}
    assert report.size_bytes == len(b"orphan") + len(b"half an upload")

    assert await sweep.delete_orphans(report) == 2
    remaining = {path.name for path in worker_storage.root.iterdir()}
    assert {referenced, recent, "README"} <= remaining
    assert not {orphan, partial} & remaining


async def test_maintenance_loop_stops_and_can_be_turned_off(settings, sessions, worker_storage):
    settings.worker_maintenance_interval_seconds = 0
    await asyncio.wait_for(run_maintenance(settings, sessions, worker_storage, asyncio.Event()), 1)

    settings.worker_maintenance_interval_seconds = 3600
    stop = asyncio.Event()
    task = asyncio.create_task(run_maintenance(settings, sessions, worker_storage, stop))
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(task, 5)
