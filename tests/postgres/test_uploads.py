import asyncio
import io
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import func, select, update

from app.main import create_app
from app.models import Document, DocumentPage, Folder, ProcessingJob

pytestmark = pytest.mark.postgres


class RecordingQueue:
    processing_mode, available = "external", True

    def has_job(self, job_id):
        return False

    def __init__(self):
        self.submissions = []
        self.fail = False
        self.block = False

    async def submit(self, **identifiers):
        self.submissions.append(identifiers)
        if self.block:
            await asyncio.sleep(10)
        if self.fail:
            raise RuntimeError("private broker credentials and provider details")


@pytest.fixture
def pdf():
    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.add_blank_page(width=72, height=72)
    writer.write(output)
    return output.getvalue()


@pytest.fixture
def build_app(settings, async_engine_factory, monkeypatch):
    settings.public_base_url = "http://testserver"
    monkeypatch.setattr("app.main.create_database_engine", lambda _: async_engine_factory())

    def build(queue=None, *, fake=False):
        settings.processing_backend = "development_fake" if fake else "unavailable"
        return create_app(settings, queue=queue)

    return build


def authenticate(client, email="uploader@example.com"):
    def csrf():
        return {"X-CSRF-Token": client.get("/api/v1/auth/csrf").json()["csrf_token"]}

    body = {"email": email, "password": "a long upload test password"}
    response = client.post("/api/v1/auth/register", json=body, headers=csrf())
    assert response.status_code == 201, response.text
    response = client.post("/api/v1/auth/login", json=body, headers=csrf())
    assert response.status_code == 200, response.text
    workspace = client.get("/api/v1/workspaces").json()["items"][0]["id"]
    return {"X-Workspace-ID": workspace, **csrf()}


@pytest.fixture
def upload_context(build_app):
    queue = RecordingQueue()
    app = build_app(queue)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app, queue=queue, headers=authenticate(client))


def upload(context, content, *, filename="invoice.pdf", data=None):
    return context.client.post(
        "/api/v1/documents",
        headers=context.headers,
        files={"file": (filename, content, "application/octet-stream")},
        data=data or {},
    )


def test_ocr_mode_is_saved_with_the_job_and_validated(upload_context, pdf, pg_engine):
    context = upload_context
    first = upload(context, pdf)
    assert first.status_code == 202
    other = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(other)
    second = upload(
        context, other.getvalue(), filename="note.pdf", data={"ocr_mode": "handwritten"}
    )
    assert second.status_code == 202, second.text
    assert upload(context, pdf, filename="x.pdf", data={"ocr_mode": "cursive"}).status_code == 422
    with pg_engine.connect() as connection:
        modes = dict(connection.execute(select(ProcessingJob.id, ProcessingJob.ocr_mode)).all())
    assert modes[UUID(first.json()["job_id"])] == "auto"
    assert modes[UUID(second.json()["job_id"])] == "handwritten"
    jobs = context.client.get("/api/v1/jobs", headers=context.headers).json()["items"]
    assert {job["ocr_mode"] for job in jobs} == {"auto", "handwritten"}


def test_upload_persists_original_job_and_public_projections(
    upload_context, pdf, pg_engine, settings
):
    context = upload_context
    response = upload(context, pdf, filename="../../invoice.pdf", data={"ocr_languages": ["eng"]})
    assert response.status_code == 202, response.text
    result = response.json()
    assert result["status"] == "queued"
    assert response.headers["location"] == f"/api/v1/jobs/{result['job_id']}"
    assert len(context.queue.submissions) == 1
    assert str(context.queue.submissions[0]["job_id"]) == result["job_id"]
    with pg_engine.connect() as connection:
        row = connection.execute(select(Document.__table__)).one()
        assert row.original_filename == "invoice.pdf"
        assert row.page_count == 2 and row.media_type == "application/pdf"
        assert (settings.storage_path / row.original_storage_key).read_bytes() == pdf
        job = connection.execute(select(ProcessingJob.__table__)).one()
        assert job.document_id == row.id and job.submitted_at is not None
        assert job.ocr_languages == ["eng"] and job.attempt_count == 1
    documents = context.client.get("/api/v1/documents", headers=context.headers).json()
    assert documents["total"] == 1 and documents["items"][0]["id"] == result["document_id"]
    document = context.client.get(
        f"/api/v1/documents/{result['document_id']}", headers=context.headers
    )
    assert document.status_code == 200
    assert document.json()["metadata"] is None
    assert not {"original_storage_key", "content_hash", "uploaded_by"} & document.json().keys()
    job = context.client.get(response.headers["location"], headers=context.headers)
    assert job.json()["status"] == "queued" and job.json()["can_resubmit"] is False
    assert job.headers["cache-control"] == "no-store"
    assert context.client.get("/api/v1/jobs", headers=context.headers).json()["total"] == 1


@pytest.mark.parametrize(
    "format,expected",
    [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("TIFF", "image/tiff"), ("WEBP", "image/webp")],
)
def test_upload_identifies_real_image_content(upload_context, format, expected):
    image = io.BytesIO()
    Image.new("RGB", (10, 10)).save(image, format=format)
    response = upload(upload_context, image.getvalue(), filename="wrong-extension.pdf")
    assert response.status_code == 202, response.text
    doc = upload_context.client.get(
        f"/api/v1/documents/{response.json()['document_id']}", headers=upload_context.headers
    )
    assert doc.json()["media_type"] == expected


@pytest.mark.parametrize(
    "data,status",
    [
        (b"", 400),
        (b"%PDF-1.7\nbroken", 400),
        (b"\x89PNG\r\n\x1a\nbroken", 400),
        (b"plain text", 415),
    ],
)
def test_invalid_content_creates_no_records_or_files(
    upload_context, settings, pg_engine, data, status
):
    response = upload(upload_context, data)
    assert response.status_code == status, response.text
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    with pg_engine.connect() as connection:
        for model in (Document, ProcessingJob):
            assert connection.scalar(select(func.count()).select_from(model)) == 0
    assert list(settings.storage_path.iterdir()) == []
    assert upload_context.queue.submissions == []


def test_duplicate_returns_reference_but_trashed_copy_does_not_block_reupload(
    upload_context, pdf, settings, pg_engine
):
    first = upload(upload_context, pdf).json()
    duplicate = upload(upload_context, pdf)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["existing_document_id"] == first["document_id"]
    assert duplicate.json()["error"]["in_trash"] is False
    now = datetime.now(UTC)
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document).values(deleted_at=now, restore_until=now + timedelta(days=30))
        )
    again = upload(upload_context, pdf)
    assert again.status_code == 202, again.text
    assert again.json()["document_id"] != first["document_id"]
    assert len(list(settings.storage_path.iterdir())) == 2
    assert len(upload_context.queue.submissions) == 2
    restore = upload_context.client.post(
        f"/api/v1/documents/{first['document_id']}/restore", headers=upload_context.headers
    )
    assert restore.status_code == 409 and restore.json()["error"]["code"] == "restore_conflict"


def test_queue_failure_is_visible_and_retry_reuses_job(
    upload_context, pdf, pg_engine, settings, caplog
):
    context = upload_context
    context.queue.fail = True
    response = upload(context, pdf)
    assert response.status_code == 503, response.text
    error = response.json()["error"]
    job_id, doc_id = error["job_id"], error["document_id"]
    job = context.client.get(f"/api/v1/jobs/{job_id}", headers=context.headers)
    assert job.status_code == 200
    assert job.json()["status"] == "failed" and job.json()["can_resubmit"] is True
    assert job.json()["error"]["code"] == "queue_unavailable"
    assert "private broker" not in response.text + job.text + caplog.text
    context.queue.fail = False
    retry = context.client.post(error["retry_url"], headers=context.headers)
    assert retry.status_code == 202, retry.text
    assert retry.json()["job_id"] == job_id and retry.json()["document_id"] == doc_id
    assert context.client.post(error["retry_url"], headers=context.headers).status_code == 202
    assert len(context.queue.submissions) == 2  # Third POST was an acknowledged-job no-op.
    with pg_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(Document)) == 1
        assert connection.scalar(select(func.count()).select_from(ProcessingJob)) == 1
        assert connection.scalar(select(ProcessingJob.attempt_count)) == 2
    assert len(list(settings.storage_path.iterdir())) == 1


def test_submission_timeout_keeps_recoverable_job(upload_context, pdf, settings):
    settings.queue_submission_timeout_seconds = 0.02
    upload_context.queue.block = True
    response = upload(upload_context, pdf)
    assert response.status_code == 503
    job = upload_context.client.get(
        response.headers["location"], headers=upload_context.headers
    ).json()
    assert job["can_resubmit"] is True and job["status"] == "failed"


def test_upload_options_and_workspace_isolation(upload_context, pdf, pg_engine):
    context = upload_context
    assert upload(context, pdf, data={"ocr_languages": ["pol"]}).status_code == 422
    assert upload(context, pdf, data={"uploaded_by": str(uuid4())}).status_code == 422
    alice = upload(context, pdf).json()
    alice_headers = context.headers
    bob_headers = authenticate(context.client, "bob@example.com")
    context.headers = bob_headers
    assert context.client.get("/api/v1/documents", headers=bob_headers).json()["total"] == 0
    assert context.client.get("/api/v1/jobs", headers=bob_headers).json()["total"] == 0
    for path in (f"/api/v1/documents/{alice['document_id']}", f"/api/v1/jobs/{alice['job_id']}"):
        assert context.client.get(path, headers=bob_headers).status_code == 404
    assert (
        context.client.post(
            f"/api/v1/jobs/{alice['job_id']}/resubmit", headers=bob_headers
        ).status_code
        == 404
    )
    assert (
        context.client.get(
            "/api/v1/jobs", headers=bob_headers, params={"document_id": alice["document_id"]}
        ).status_code
        == 404
    )
    assert (
        context.client.get(
            "/api/v1/documents",
            headers={**bob_headers, "X-Workspace-ID": alice_headers["X-Workspace-ID"]},
        ).status_code
        == 403
    )
    folder_id = uuid4()
    with pg_engine.begin() as connection:
        connection.execute(
            Folder.__table__.insert().values(
                id=folder_id, workspace_id=UUID(alice_headers["X-Workspace-ID"]), name="Private"
            )
        )
    assert upload(context, pdf, data={"folder_id": str(folder_id)}).status_code == 404
    assert (
        upload(context, pdf).status_code == 202
    )  # Same bytes in a different workspace are allowed.


def test_file_and_request_limits_and_one_file_per_request(upload_context, pdf, settings):
    context = upload_context
    settings.max_upload_bytes = len(pdf) - 1
    assert upload(context, pdf).status_code == 413
    settings.max_upload_bytes = 1024
    huge = context.client.post(
        "/api/v1/documents", headers=context.headers, files={"file": ("a.pdf", b"x" * 100000)}
    )
    assert huge.status_code == 413
    assert (
        context.client.post(
            "/api/v1/documents",
            headers=context.headers,
            files=[("file", ("a.pdf", pdf)), ("file", ("b.pdf", pdf))],
        ).status_code
        == 400
    )
    assert list(settings.storage_path.iterdir()) == []


def test_chunked_body_limit_closes_partial_spool(upload_context, settings, monkeypatch):
    from tempfile import SpooledTemporaryFile

    files = []

    def spool(*args, **kwargs):
        value = SpooledTemporaryFile(*args, **kwargs)
        files.append(value)
        return value

    monkeypatch.setattr("starlette.formparsers.SpooledTemporaryFile", spool)
    settings.max_upload_bytes = 10
    boundary = "upload-test-boundary"

    def chunks():
        yield (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            'filename="large.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
        ).encode()
        for _ in range(100):
            yield b"x" * 1024
        yield f"\r\n--{boundary}--\r\n".encode()

    response = upload_context.client.request(
        "POST",
        "/api/v1/documents",
        headers={
            **upload_context.headers,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        content=chunks(),
    )
    assert response.status_code == 413, response.text
    assert all(value.closed for value in files)
    assert list(settings.storage_path.iterdir()) == []


def test_no_session_or_csrf_rejected_before_upload(upload_context, pdf):
    context = upload_context
    response = context.client.post(
        "/api/v1/documents",
        headers={"X-Workspace-ID": context.headers["X-Workspace-ID"]},
        files={"file": ("a.pdf", pdf)},
    )
    assert response.status_code == 403
    context.client.cookies.clear()
    assert upload(context, pdf).status_code == 401
    assert context.queue.submissions == []


def test_fake_upload_completes_with_labeled_pages_and_shutdown_is_clean(
    build_app, pdf, pg_engine, settings
):
    settings.fake_processing_delay_seconds = 0.2
    app = build_app(fake=True)
    with TestClient(app) as client:
        context = SimpleNamespace(client=client, headers=authenticate(client))
        response = upload(context, pdf)
        assert response.status_code == 202, response.text
        # Other API calls remain responsive while the fake worker is waiting.
        assert client.get("/health").status_code == 200
        deadline = time.monotonic() + 5
        statuses = set()
        while time.monotonic() < deadline:
            job = client.get(response.headers["location"], headers=context.headers).json()
            statuses.add(job["status"])
            if job["status"] in {"completed", "failed"}:
                break
            time.sleep(0.02)
        assert job["status"] == "completed", job
        assert "processing" in statuses
        assert job["progress"] == 100 and job["processing_mode"] == "development_fake"
        assert job["can_resubmit"] is False
        with pg_engine.connect() as connection:
            pages = connection.execute(
                select(DocumentPage.__table__).order_by(DocumentPage.page_number)
            ).all()
            assert len(pages) == 2
            assert all(
                "DEVELOPMENT FAKE" in page.ocr_text and page.confidence is None for page in pages
            )
        assert (
            client.post(f"/api/v1/jobs/{job['id']}/resubmit", headers=context.headers).status_code
            == 409
        )
    assert all(task.done() for task in app.state.queue.workers)


def test_fake_shutdown_marks_job_retryable_and_restart_resumes_it(
    build_app, pdf, pg_engine, settings
):
    settings.fake_processing_delay_seconds = 5
    app = build_app(fake=True)
    with TestClient(app) as client:
        context = SimpleNamespace(client=client, headers=authenticate(client))
        result = upload(context, pdf).json()
        cookies = dict(client.cookies)
    with pg_engine.connect() as connection:
        row = connection.execute(select(ProcessingJob.__table__)).one()
        assert row.status == "failed" and row.error_code == "queue_unavailable"
    settings.fake_processing_delay_seconds = 0
    with TestClient(build_app(fake=True), cookies=cookies) as client:
        response = client.post(f"/api/v1/jobs/{result['job_id']}/resubmit", headers=context.headers)
        assert response.status_code == 202, response.text
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = client.get(response.headers["location"], headers=context.headers).json()
            if job["status"] == "completed":
                break
            time.sleep(0.02)
        assert job["status"] == "completed"


def test_one_failed_fake_job_does_not_stop_other_jobs(
    build_app, pdf, pg_engine, settings, monkeypatch
):
    from app.repositories.processing import ProcessingRepository

    original = ProcessingRepository.complete_fake

    async def fail_one(self, document_id, job_id):
        document, _ = await self.lock(document_id, job_id)
        if document.original_filename == "fail.pdf":
            raise RuntimeError("internal fake failure")
        return await original(self, document_id, job_id)

    monkeypatch.setattr(ProcessingRepository, "complete_fake", fail_one)
    settings.fake_processing_delay_seconds = 0.01
    with TestClient(build_app(fake=True)) as client:
        context = SimpleNamespace(client=client, headers=authenticate(client))
        first = upload(context, pdf, filename="fail.pdf").json()
        source = io.BytesIO()
        Image.new("RGB", (20, 10)).save(source, format="PNG")
        second = upload(context, source.getvalue(), filename="success.png").json()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            jobs = client.get("/api/v1/jobs", headers=context.headers).json()["items"]
            states = {job["id"]: job for job in jobs}
            if all(job["status"] in {"failed", "completed"} for job in jobs):
                break
            time.sleep(0.02)
        assert states[first["job_id"]]["status"] == "failed"
        assert states[first["job_id"]]["error"]["code"] == "processing_failed"
        assert states[second["job_id"]]["status"] == "completed"
        assert (
            client.post(
                f"/api/v1/jobs/{first['job_id']}/resubmit", headers=context.headers
            ).status_code
            == 409
        )


def test_default_unavailable_queue_preserves_upload_for_later_submission(build_app, pdf):
    with TestClient(build_app()) as client:
        context = SimpleNamespace(client=client, headers=authenticate(client))
        response = upload(context, pdf)
        assert response.status_code == 503
        job = client.get(response.headers["location"], headers=context.headers).json()
        assert job["can_resubmit"] is True and job["processing_mode"] == "external"


def test_ocr_models_are_listed_saved_and_copied_onto_new_jobs(build_app, settings, pdf, pg_engine):
    settings.installed_models = ["tesseract", "trocr"]  # Makes TrOCR "available".
    queue = RecordingQueue()
    with TestClient(build_app(queue)) as client:
        headers = authenticate(client)
        context = SimpleNamespace(client=client, headers=headers)
        listed = client.get("/api/v1/ocr/models").json()["items"]
        assert [m["id"] for m in listed] == ["tesseract", "trocr", "doctr", "easyocr"]
        assert {m["id"] for m in listed if m["available"]} == {"tesseract", "trocr"}
        assert all(m["enabled"] == m["available"] for m in listed)

        assert upload(context, pdf).status_code == 202  # Never chose: no limit on the job.

        saved = client.put("/api/v1/ocr/models", json={"enabled": ["trocr"]}, headers=headers)
        assert saved.status_code == 200, saved.text
        assert {m["id"]: m["enabled"] for m in saved.json()["items"]} == {
            "tesseract": False,
            "trocr": True,
            "doctr": False,
            "easyocr": False,
        }
        assert client.get("/api/v1/ocr/models").json()["items"][1]["enabled"] is True
        other = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=90, height=90)
        writer.write(other)
        assert upload(context, other.getvalue(), filename="b.pdf").status_code == 202

        assert client.get("/api/v1/ocr/models").json()["preprocess"] is True
        off = client.put(
            "/api/v1/ocr/models", json={"enabled": ["trocr"], "preprocess": False}, headers=headers
        )
        assert off.status_code == 200 and off.json()["preprocess"] is False
        assert upload(context, pdf + b"\n%c", filename="c.pdf").status_code == 202

        for bad in ([], ["nope"], ["tesseract", "gpt"]):
            response = client.put("/api/v1/ocr/models", json={"enabled": bad}, headers=headers)
            assert response.status_code == 422
        assert (
            client.put("/api/v1/ocr/models", json={"enabled": ["trocr"]}).status_code == 422
        )  # No CSRF token
    with pg_engine.connect() as connection:
        rows = connection.execute(
            select(ProcessingJob.ocr_models).order_by(ProcessingJob.created_at)
        ).all()
    assert [row[0] for row in rows] == [[], ["trocr"], ["trocr"]]
    with pg_engine.connect() as connection:
        flags = connection.execute(
            select(ProcessingJob.ocr_preprocess).order_by(ProcessingJob.created_at)
        ).all()
    assert [row[0] for row in flags] == [True, True, False]


def test_unavailable_models_cannot_be_chosen(upload_context):
    client, headers = upload_context.client, upload_context.headers
    listed = {m["id"]: m for m in client.get("/api/v1/ocr/models").json()["items"]}
    assert listed["trocr"]["available"] is False and listed["trocr"]["unavailable_reason"]
    assert listed["trocr"]["enabled"] is False and listed["tesseract"]["enabled"] is True
    response = client.put("/api/v1/ocr/models", json={"enabled": ["trocr"]}, headers=headers)
    assert response.status_code == 422


def test_default_languages_are_saved_and_used_when_an_upload_names_none(
    build_app, settings, pdf, pg_engine
):
    settings.supported_ocr_languages = ["eng", "deu", "pol"]
    with TestClient(build_app(RecordingQueue())) as client:
        headers = authenticate(client)
        context = SimpleNamespace(client=client, headers=headers)
        assert client.get("/api/v1/ocr/models").json()["languages"] == ["eng"]
        assert upload(context, pdf).status_code == 202
        saved = client.put(
            "/api/v1/ocr/models",
            json={"enabled": ["tesseract"], "languages": ["pol", "eng"]},
            headers=headers,
        )
        assert saved.status_code == 200 and saved.json()["languages"] == ["eng", "pol"]
        for bad in ([], ["xxx"], ["fra"]):
            response = client.put(
                "/api/v1/ocr/models",
                json={"enabled": ["tesseract"], "languages": bad},
                headers=headers,
            )
            assert response.status_code == 422
        other = pdf + b"\n%x"
        assert upload(context, other, filename="b.pdf").status_code == 202
        third = pdf + b"\n%y"
        assert (
            upload(context, third, filename="c.pdf", data={"ocr_languages": "deu"}).status_code
            == 202
        )
    with pg_engine.connect() as connection:
        rows = connection.execute(
            select(ProcessingJob.ocr_languages).order_by(ProcessingJob.created_at)
        ).all()
    assert [row[0] for row in rows] == [["eng"], ["eng", "pol"], ["deu"]]


def test_openrouter_key_is_stored_encrypted_never_returned_and_removable(
    build_app, settings, pdf, pg_engine, caplog
):
    from app.models import User
    from app.services.secrets import SecretBox

    key = "sk-or-v1-" + "a1b2c3d4" * 6
    with TestClient(build_app(RecordingQueue())) as client:
        headers = authenticate(client)
        context = SimpleNamespace(client=client, headers=headers)
        assert client.get("/api/v1/ai/openrouter").json()["configured"] is False
        for bad in ("xq7", "has a space " * 3, "é" * 20):
            response = client.put("/api/v1/ai/openrouter", json={"api_key": bad}, headers=headers)
            assert response.status_code == 422 and bad not in response.text
        assert client.put("/api/v1/ai/openrouter", json={"api_key": key}).status_code == 422

        saved = client.put("/api/v1/ai/openrouter", json={"api_key": key}, headers=headers)
        assert saved.status_code == 200 and saved.json()["configured"] is True
        assert key not in client.get("/api/v1/ai/openrouter").text
        listing = client.get("/api/v1/ocr/models")
        assert listing.json()["openrouter_configured"] is True and key not in listing.text

        # LLM models are picked like languages; an unknown one is refused.
        body = {"enabled": ["tesseract"], "llm_models": ["or_gemini_flash"]}
        assert client.put("/api/v1/ocr/models", json=body, headers=headers).status_code == 200
        picked = [m["id"] for m in listing.json()["llm_models"]]
        assert "or_gemini_flash" in picked
        bad_body = {"enabled": ["tesseract"], "llm_models": ["nope"]}
        assert client.put("/api/v1/ocr/models", json=bad_body, headers=headers).status_code == 422

        assert upload(context, pdf).status_code == 202  # With a key: the pick is on the job.
        with pg_engine.connect() as connection:
            stored = connection.execute(select(User.openrouter_key)).scalar_one()
            job = connection.execute(
                select(ProcessingJob.llm_models, ProcessingJob.created_by)
            ).one()
        assert stored and key not in stored
        assert SecretBox(settings).decrypt(stored) == key
        assert job.llm_models == ["or_gemini_flash"] and job.created_by is not None

        removed = client.delete("/api/v1/ai/openrouter", headers=headers)
        assert removed.json()["configured"] is False
        with pg_engine.connect() as connection:
            assert connection.execute(select(User.openrouter_key)).scalar_one() is None
        other = pdf + b"\n%k"  # Without a key the picks are not used.
        assert upload(context, other, filename="k.pdf").status_code == 202
    with pg_engine.connect() as connection:
        rows = connection.execute(
            select(ProcessingJob.llm_models).order_by(ProcessingJob.created_at)
        ).all()
    assert [row[0] for row in rows] == [["or_gemini_flash"], []]
    assert key not in caplog.text


def test_llm_spending_counts_towards_the_monthly_usage(build_app, pg_engine):
    from decimal import Decimal

    from app.models import LlmUsage, Workspace

    with TestClient(build_app(RecordingQueue())) as client:
        headers = authenticate(client)
        before = client.get("/api/v1/usage", headers=headers).json()["ai_this_month"]
        assert before["ocr_requests"] == 0 and before["cost_usd"] is None
        with pg_engine.begin() as connection:
            workspace_id = connection.execute(select(Workspace.id)).scalar_one()
            for tokens, cost in ((1000, Decimal("0.0003")), (500, None)):
                connection.execute(
                    LlmUsage.__table__.insert().values(
                        workspace_id=workspace_id,
                        provider="openrouter",
                        model="google/gemini-2.5-flash",
                        purpose="ocr",
                        input_tokens=tokens,
                        output_tokens=10,
                        cost_usd=cost,
                    )
                )
        after = client.get("/api/v1/usage", headers=headers).json()["ai_this_month"]
    assert after["ocr_requests"] == 2
    assert after["input_tokens"] == 1500 and after["output_tokens"] == 20
    assert Decimal(after["cost_usd"]) == Decimal("0.0003")


def test_an_upload_can_override_models_languages_and_preprocessing(
    build_app, settings, pdf, pg_engine
):
    settings.installed_models = ["tesseract", "trocr"]
    settings.supported_ocr_languages = ["eng", "deu", "pol"]
    key = "sk-or-v1-" + "z9y8x7w6" * 6
    with TestClient(build_app(RecordingQueue())) as client:
        headers = authenticate(client)
        context = SimpleNamespace(client=client, headers=headers)

        def send(content, name, **data):
            return upload(context, content, filename=name, data=data)

        # No key yet: an LLM model is refused, unknown and unavailable ones too.
        assert send(pdf, "a.pdf", ocr_models="or_gemini_flash").status_code == 422
        assert send(pdf, "a.pdf", ocr_models="nope").status_code == 422
        assert send(pdf, "a.pdf", ocr_models="doctr").status_code == 422  # Not installed.
        client.put("/api/v1/ai/openrouter", json={"api_key": key}, headers=headers)

        assert send(pdf, "b.pdf").status_code == 202  # Saved choice.
        both = {"ocr_models": ["trocr", "or_gemini_flash"], "ocr_preprocess": "false"}
        assert send(pdf + b"\n%1", "c.pdf", ocr_languages="deu", **both).status_code == 202
        only_llm = send(pdf + b"\n%2", "d.pdf", ocr_models="or_claude_haiku", ocr_preprocess="true")
        assert only_llm.status_code == 202
        everything = ["tesseract", "trocr"]
        assert send(pdf + b"\n%3", "e.pdf", ocr_models=everything).status_code == 202
    with pg_engine.connect() as connection:
        rows = connection.execute(
            select(
                ProcessingJob.ocr_models,
                ProcessingJob.llm_models,
                ProcessingJob.ocr_preprocess,
                ProcessingJob.ocr_languages,
            ).order_by(ProcessingJob.created_at)
        ).all()
    # Uploads that name no language use the account's languages: English only by default.
    assert [tuple(row) for row in rows] == [
        ([], [], True, ["eng"]),
        (["trocr"], ["or_gemini_flash"], False, ["deu"]),
        (["llm_only"], ["or_claude_haiku"], True, ["eng"]),
        ([], [], True, ["eng"]),
    ]


def test_auto_llm_model_is_chosen_in_settings_and_used_by_the_llm_mode(build_app, pdf, pg_engine):
    key = "sk-or-v1-" + "q1w2e3r4" * 6
    with TestClient(build_app(RecordingQueue())) as client:
        headers = authenticate(client)
        context = SimpleNamespace(client=client, headers=headers)

        def send(content, name, **data):
            return upload(context, content, filename=name, data=data)

        assert send(pdf, "a.pdf", ocr_mode="llm").status_code == 422  # No key, no model.
        client.put("/api/v1/ai/openrouter", json={"api_key": key}, headers=headers)
        assert send(pdf, "a.pdf", ocr_mode="llm").status_code == 422  # No model picked.
        body = {"enabled": ["tesseract"], "llm_models": ["or_gpt4o", "or_claude_haiku"]}
        assert client.put("/api/v1/ocr/models", json=body, headers=headers).status_code == 200
        assert client.get("/api/v1/ocr/models").json()["auto_llm_model"] == "or_gpt4o"  # First.
        bad = {"enabled": ["tesseract"], "auto_llm_model": "or_gemini_flash"}
        assert client.put("/api/v1/ocr/models", json=bad, headers=headers).status_code == 422
        good = {"enabled": ["tesseract"], "auto_llm_model": "or_claude_haiku"}
        saved = client.put("/api/v1/ocr/models", json=good, headers=headers)
        assert saved.status_code == 200 and saved.json()["auto_llm_model"] == "or_claude_haiku"

        assert send(pdf, "b.pdf", ocr_mode="llm").status_code == 202
        picked = send(pdf + b"\n%1", "c.pdf", ocr_mode="llm", ocr_models="or_gpt4o")
        assert picked.status_code == 202  # This upload's own pick wins over the saved model.
        assert (
            send(pdf + b"\n%2", "d.pdf", ocr_mode="llm", ocr_models="tesseract").status_code == 422
        )
    with pg_engine.connect() as connection:
        rows = connection.execute(
            select(
                ProcessingJob.ocr_mode, ProcessingJob.ocr_models, ProcessingJob.llm_models
            ).order_by(ProcessingJob.created_at)
        ).all()
    assert [tuple(row) for row in rows] == [
        ("llm", ["llm_only"], ["or_claude_haiku"]),
        ("llm", ["llm_only"], ["or_gpt4o"]),
    ]
