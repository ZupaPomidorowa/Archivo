"""A real OCR job from claim to completed pages (markers `postgres` and `ocr`)."""

import asyncio
import io

import pytest
from pypdf import PdfReader
from sqlalchemy import select

from app.models import Document, DocumentPage, ProcessingJob
from app.worker.ocr import OcrProcessor
from app.worker.retry import RetryingProcessor
from app.worker.runner import Worker
from tests.ocr_fixtures import ENGLISH, GERMAN, image_bytes, render_page

pytestmark = [pytest.mark.postgres, pytest.mark.ocr, pytest.mark.anyio]


async def run_until_done(settings, sessions, storage, refs):
    settings.supported_ocr_languages = ["eng", "deu", "pol"]
    settings.worker_poll_seconds = 0.05
    settings.worker_shutdown_grace_seconds = 0
    worker = Worker(settings, sessions, storage, RetryingProcessor(OcrProcessor(settings)))
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        for _ in range(1200):
            async with sessions() as session:
                jobs = [await session.get(ProcessingJob, ref.job_id) for ref in refs]
            if all(job.status in {"completed", "failed"} for job in jobs):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("jobs did not finish")
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=30)


async def test_uploaded_scan_gets_pages_and_a_searchable_pdf(
    settings, sessions, worker_storage, add_job
):
    frames = [render_page(ENGLISH), render_page(GERMAN)]
    tiff = io.BytesIO()
    frames[0].save(tiff, "TIFF", save_all=True, append_images=frames[1:], dpi=(150, 150))
    ref = add_job(page_count=2, content=tiff.getvalue())

    await run_until_done(settings, sessions, worker_storage, [ref])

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
    assert (job.status, job.progress, document.status) == ("completed", 100, "completed")
    assert [page.language for page in pages] == ["eng", "deu"]
    assert all(page.confidence > 0.8 for page in pages)
    assert "invoice" in pages[0].ocr_text and "Rechnung" in pages[1].ocr_text
    with worker_storage.open(document.searchable_pdf_storage_key) as stored:
        assert len(PdfReader(stored).pages) == 2


async def test_corrupt_upload_fails_while_others_complete(
    settings, sessions, worker_storage, add_job
):
    scan = image_bytes(render_page(ENGLISH), "PNG", dpi=(150, 150))
    good = add_job(content=scan)
    corrupt = add_job(content=scan[: len(scan) // 2])
    await run_until_done(settings, sessions, worker_storage, [good, corrupt])
    async with sessions() as session:
        ok = await session.get(ProcessingJob, good.job_id)
        bad = await session.get(ProcessingJob, corrupt.job_id)
        document = await session.get(Document, corrupt.document_id)
    assert ok.status == "completed"
    assert (bad.status, bad.error_code, document.status) == ("failed", "invalid_document", "failed")
