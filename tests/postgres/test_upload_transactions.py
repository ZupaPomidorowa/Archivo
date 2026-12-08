import asyncio
import io
from uuid import uuid4

import pytest
from pypdf import PdfWriter
from sqlalchemy import func, select

from app.core.context import WorkspaceContext
from app.models import Document, ProcessingJob
from app.repositories.archive import JobRepository
from app.services.documents import DocumentService
from app.services.exceptions import DuplicateDocument
from app.services.jobs import JobSubmissionService
from app.services.storage import LocalFileStorage
from app.services.uploads import UploadService

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]


class Queue:
    processing_mode, available = "external", True

    def has_job(self, job_id):
        return False

    def __init__(self):
        self.jobs = []

    async def submit(self, **identifiers):
        self.jobs.append(identifiers)
        await asyncio.sleep(0.01)


def pdf_bytes():
    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(output)
    return output.getvalue()


async def test_simultaneous_uploads_create_one_document_job_and_submission(
    sessions, archive, tmp_path, settings
):
    queue = Queue()
    service = UploadService(sessions, LocalFileStorage(tmp_path), queue, settings)
    context = WorkspaceContext(archive.workspace_a, archive.user_a)
    results = await asyncio.gather(
        *(service.upload(context, io.BytesIO(pdf_bytes()), filename="same.pdf") for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, tuple) for result in results) == 1
    assert sum(isinstance(result, DuplicateDocument) for result in results) == 1
    assert len(list(tmp_path.iterdir())) == 1 and len(queue.jobs) == 1
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ProcessingJob)) == 1


async def test_job_failure_rolls_back_document_and_removes_file(
    sessions, archive, tmp_path, settings, monkeypatch
):
    async def fail(*args, **kwargs):
        raise RuntimeError("job insert failed")

    monkeypatch.setattr(JobRepository, "create", fail)
    queue = Queue()
    service = UploadService(sessions, LocalFileStorage(tmp_path), queue, settings)
    with pytest.raises(RuntimeError):
        await service.upload(
            WorkspaceContext(archive.workspace_a, archive.user_a),
            io.BytesIO(pdf_bytes()),
            filename="a.pdf",
        )
    async with sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(Document)) == 2
        )  # Seed records only.
        assert await session.scalar(select(func.count()).select_from(ProcessingJob)) == 0
    assert list(tmp_path.iterdir()) == [] and queue.jobs == []


async def test_pending_job_after_interruption_can_be_submitted_concurrently(
    sessions, archive, tmp_path
):
    context = WorkspaceContext(archive.workspace_a, archive.user_a)
    job_id = uuid4()
    document = await DocumentService(sessions, LocalFileStorage(tmp_path)).save(
        context,
        io.BytesIO(pdf_bytes()),
        filename="saved.pdf",
        media_type="application/pdf",
        job_id=job_id,
    )
    queue = Queue()
    service = JobSubmissionService(sessions, queue)
    results = await asyncio.gather(service.submit(context, job_id), service.submit(context, job_id))
    assert results == [document.id, document.id]
    assert len(queue.jobs) == 1
    async with sessions() as session:
        job = await JobRepository(session, context).get(job_id)
        assert job.attempt_count == 1 and job.submitted_at is not None
