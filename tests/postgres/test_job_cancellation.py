"""Cancellation removes an upload permanently, including a racing completed result."""

import io
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.models import Document, DocumentPage, ProcessingJob
from app.services.postgres_queue import PostgresQueue
from tests.postgres.api_helpers import make_pdf, sign_up, upload, wait_until_done

pytestmark = pytest.mark.postgres
API = "/api/v1"


@pytest.mark.parametrize("completed", [False, True])
def test_cancel_removes_records_and_files_and_allows_upload_again(make_app, pg_engine, completed):
    app = make_app(fake=completed)
    if not completed:
        app.state.queue = PostgresQueue()  # Acknowledged, but no worker to claim the job.
    with TestClient(app) as client:
        headers = sign_up(client, "cancel@example.com")
        content = make_pdf(marker="cancelled-upload")
        accepted = upload(client, headers, content)
        assert accepted.status_code == 202
        document_id, job_id = accepted.json()["document_id"], accepted.json()["job_id"]
        if completed:
            assert (
                wait_until_done(client, headers, accepted.headers["location"])["status"]
                == "completed"
            )
        pdf_key = None
        if completed:
            pdf_key = app.state.storage.save(io.BytesIO(b"generated pdf"), max_bytes=100).key
            with pg_engine.begin() as connection:
                connection.execute(
                    update(Document)
                    .where(Document.id == UUID(document_id))
                    .values(searchable_pdf_storage_key=pdf_key)
                )
        with pg_engine.connect() as connection:
            original_key = connection.scalar(
                select(Document.original_storage_key).where(Document.id == UUID(document_id))
            )

        endpoint = f"{API}/jobs/{job_id}/cancel"
        assert client.post(endpoint, headers=headers).status_code == 204
        assert client.post(endpoint, headers=headers).status_code == 404
        assert client.get(f"{API}/documents/{document_id}", headers=headers).status_code == 404
        assert client.get(f"{API}/jobs/{job_id}", headers=headers).status_code == 404
        assert (
            client.get(f"{API}/documents", headers=headers, params={"in_trash": True}).json()[
                "total"
            ]
            == 0
        )
        with pg_engine.connect() as connection:
            assert (
                connection.scalar(select(Document.id).where(Document.id == UUID(document_id)))
                is None
            )
            assert (
                connection.scalar(select(ProcessingJob.id).where(ProcessingJob.id == UUID(job_id)))
                is None
            )
            assert (
                connection.scalar(
                    select(DocumentPage.page_number).where(
                        DocumentPage.document_id == UUID(document_id)
                    )
                )
                is None
            )
        for key in (original_key, pdf_key):
            if key:
                with pytest.raises(FileNotFoundError):
                    app.state.storage.open(key)
        repeated = upload(client, headers, content)
        assert repeated.status_code == 202
        assert repeated.json()["document_id"] != document_id


def test_cancel_requires_csrf_and_cannot_delete_another_workspace_upload(make_app):
    app = make_app(fake=False)
    app.state.queue = PostgresQueue()
    with TestClient(app) as client:
        headers = sign_up(client, "cancel-owner@example.com")
        accepted = upload(client, headers, make_pdf())
        endpoint = f"{API}/jobs/{accepted.json()['job_id']}/cancel"
        assert (
            client.post(endpoint, headers={"X-Workspace-ID": headers["X-Workspace-ID"]}).status_code
            == 422
        )
        assert client.get(accepted.headers["location"], headers=headers).status_code == 200
        client.cookies.clear()
        other = sign_up(client, "cancel-other@example.com")
        assert client.post(endpoint, headers=other).status_code == 404
        assert (
            client.post(
                endpoint, headers={**other, "X-Workspace-ID": headers["X-Workspace-ID"]}
            ).status_code
            == 403
        )
