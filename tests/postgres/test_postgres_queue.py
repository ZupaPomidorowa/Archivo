import asyncio
from datetime import timedelta

import pytest
from api_helpers import make_pdf, sign_up, upload
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from app.core.database import create_session_factory
from app.main import create_app
from app.models import Document, ProcessingJob
from app.services.postgres_queue import PostgresQueue, QueuedJob, claimable_jobs

pytestmark = pytest.mark.postgres


@pytest.fixture
def worker_api(settings, async_engine_factory, monkeypatch):
    """The API configured exactly as in deployment: `OCR_PROCESSING_BACKEND=worker`."""
    settings.public_base_url = "http://testserver"
    settings.processing_backend = "worker"
    monkeypatch.setattr("app.main.create_database_engine", lambda _: async_engine_factory())
    app = create_app(settings)
    assert isinstance(app.state.queue, PostgresQueue)
    with TestClient(app) as client:
        yield client, sign_up(client, "worker@example.com")


def fetch_claimable(async_engine_factory, limit=10):
    """Run the worker's claim query in its own short transaction, as a worker would."""

    async def run():
        engine = async_engine_factory()
        try:
            async with create_session_factory(engine).begin() as session:
                return await claimable_jobs(session, limit=limit)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_upload_creates_claimable_external_job(worker_api, pg_engine, async_engine_factory):
    client, headers = worker_api
    response = upload(client, headers, make_pdf(2, "claimable"))
    assert response.status_code == 202, response.text
    accepted = response.json()

    job = client.get(response.headers["location"], headers=headers).json()
    assert job["status"] == "queued"
    assert job["processing_mode"] == "external"
    assert job["can_resubmit"] is False
    with pg_engine.connect() as connection:
        row = connection.execute(select(ProcessingJob.__table__)).one()
        assert row.submitted_at is not None and row.attempt_count == 1

    claimable = fetch_claimable(async_engine_factory)
    assert [(str(item.document_id), str(item.job_id)) for item in claimable] == [
        (accepted["document_id"], accepted["job_id"])
    ]


def test_failed_dispatch_is_resubmitted_with_the_same_job_id(
    worker_api, pg_engine, async_engine_factory
):
    client, headers = worker_api
    accepted = upload(client, headers, make_pdf(1, "resubmit")).json()
    # Put the job into the state the API leaves after a failed or timed-out dispatch.
    with pg_engine.begin() as connection:
        connection.execute(
            update(ProcessingJob).values(
                status="failed",
                finished_at=func.now(),
                submitted_at=None,
                error_code="queue_unavailable",
                error_message="Processing could not be queued. Retry submission.",
            )
        )
        connection.execute(update(Document).values(status="failed"))
    assert fetch_claimable(async_engine_factory) == []

    retry = client.post(f"/api/v1/jobs/{accepted['job_id']}/resubmit", headers=headers)
    assert retry.status_code == 202, retry.text
    assert retry.json()["job_id"] == accepted["job_id"]
    assert retry.json()["document_id"] == accepted["document_id"]

    # Resubmitting an acknowledged job is a no-op, not a second run.
    again = client.post(f"/api/v1/jobs/{accepted['job_id']}/resubmit", headers=headers)
    assert again.status_code == 202, again.text
    with pg_engine.connect() as connection:
        job = connection.execute(select(ProcessingJob.__table__)).one()
        assert job.status == "queued" and job.submitted_at is not None
        assert job.attempt_count == 2
        assert connection.scalar(select(func.count()).select_from(ProcessingJob)) == 1
    assert [str(item.job_id) for item in fetch_claimable(async_engine_factory)] == [
        accepted["job_id"]
    ]


@pytest.fixture
def queued_jobs(pg_engine, archive, document_values):
    """One claimable job in each workspace, plus jobs that must never be claimed."""

    def add(workspace_id, *, document=None, **job):
        document = document or document_values(workspace_id)
        with pg_engine.begin() as connection:
            connection.execute(insert(Document).values(document))
            return connection.execute(
                insert(ProcessingJob)
                .values(workspace_id=workspace_id, document_id=document["id"], **job)
                .returning(ProcessingJob.id)
            ).scalar_one()

    later = func.now() + timedelta(seconds=5)
    jobs = {
        "older": add(archive.workspace_b, submitted_at=func.now()),
        "newer": add(archive.workspace_a, submitted_at=later),
    }
    add(archive.workspace_a)  # Queued, but dispatch was never acknowledged.
    add(archive.workspace_a, submitted_at=func.now(), processing_mode="development_fake")
    add(
        archive.workspace_a,
        submitted_at=func.now(),
        status="processing",
        started_at=later,
        worker_id="another-worker",
        lease_expires_at=later,
    )
    add(
        archive.workspace_a,
        submitted_at=func.now(),
        status="completed",
        progress=100,
        finished_at=later,
    )
    add(
        archive.workspace_a,
        document=document_values(
            archive.workspace_a,
            deleted_at=func.now(),
            restore_until=func.now() + timedelta(hours=720),
        ),
        submitted_at=func.now(),
    )
    return jobs


def test_only_acknowledged_external_jobs_of_live_documents_are_claimable(
    queued_jobs, async_engine_factory
):
    claimable = fetch_claimable(async_engine_factory)
    assert [item.job_id for item in claimable] == [queued_jobs["older"], queued_jobs["newer"]]
    assert all(isinstance(item, QueuedJob) for item in claimable)
    assert [item.job_id for item in fetch_claimable(async_engine_factory, limit=1)] == [
        queued_jobs["older"]
    ]


@pytest.mark.anyio
async def test_concurrent_workers_skip_documents_locked_by_another_worker(queued_jobs, sessions):
    async with sessions.begin() as first:
        taken = await claimable_jobs(first, limit=1)
        assert [item.job_id for item in taken] == [queued_jobs["older"]]

        # While the first transaction holds its document lock, a second worker must neither
        # block nor receive the same job.
        async with sessions.begin() as second:
            others = await asyncio.wait_for(claimable_jobs(second, limit=10), timeout=5)
            assert [item.job_id for item in others] == [queued_jobs["newer"]]

    async with sessions.begin() as later:
        # Locks are released at commit; nothing was claimed, so both jobs are still available.
        assert len(await claimable_jobs(later, limit=10)) == 2
