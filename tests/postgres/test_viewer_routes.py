from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import pytest
from api_helpers import make_pdf, sign_up, upload, wait_until_done
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.models import Document

pytestmark = pytest.mark.postgres


def test_original_streams_exact_bytes_with_safe_headers(make_app):
    content = make_pdf()
    with TestClient(make_app()) as client:
        headers = sign_up(client, "owner@example.com")
        filename = "Umowa najmu Zażółć.pdf"
        accepted = upload(client, headers, content, filename=filename)
        assert accepted.status_code == 202, accepted.text
        document_id = accepted.json()["document_id"]

        response = client.get(f"/api/v1/documents/{document_id}/original", headers=headers)
        assert response.status_code == 200
        assert response.content == content
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["content-length"] == str(len(content))
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
        disposition = response.headers["content-disposition"]
        assert disposition.startswith('inline; filename="Umowa najmu Za____.pdf"')
        assert f"filename*=UTF-8''{quote(filename, safe='')}" in disposition

        attachment = client.get(
            f"/api/v1/documents/{document_id}/original?download=true", headers=headers
        )
        assert attachment.headers["content-disposition"].startswith("attachment;")
        assert attachment.content == content


def test_pages_are_listed_in_order_and_read_individually(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "reader@example.com")
        accepted = upload(client, headers, make_pdf(pages=3))
        job = wait_until_done(client, headers, accepted.headers["location"])
        assert job["status"] == "completed", job
        document_id = accepted.json()["document_id"]

        pages = client.get(f"/api/v1/documents/{document_id}/pages", headers=headers).json()
        assert pages["total"] == 3
        assert [page["page_number"] for page in pages["items"]] == [1, 2, 3]
        first = pages["items"][0]
        assert first["effective_text"].startswith("DEVELOPMENT FAKE")
        assert first["confidence"] is None and first["corrected_text"] is None
        assert "storage_key" not in first and "workspace_id" not in first

        window = client.get(
            f"/api/v1/documents/{document_id}/pages?limit=1&offset=1", headers=headers
        ).json()
        assert window["total"] == 3 and [p["page_number"] for p in window["items"]] == [2]

        page = client.get(f"/api/v1/documents/{document_id}/pages/2", headers=headers)
        assert page.status_code == 200 and page.json()["page_number"] == 2
        assert "Page 2 of 3" in page.json()["ocr_text"]
        missing = client.get(f"/api/v1/documents/{document_id}/pages/4", headers=headers)
        assert missing.status_code == 404
        invalid = client.get(f"/api/v1/documents/{document_id}/pages/0", headers=headers)
        assert invalid.status_code == 422


def test_other_users_cannot_read_originals_or_pages_by_id(make_app):
    with TestClient(make_app()) as client:
        owner = sign_up(client, "alice@example.com")
        accepted = upload(client, owner, make_pdf())
        wait_until_done(client, owner, accepted.headers["location"])
        document_id = accepted.json()["document_id"]

        client.cookies.clear()
        intruder = sign_up(client, "mallory@example.com")
        paths = (
            f"/api/v1/documents/{document_id}/original",
            f"/api/v1/documents/{document_id}/pages",
            f"/api/v1/documents/{document_id}/pages/1",
        )
        for path in paths:
            # Own workspace: the document does not exist there.
            assert client.get(path, headers=intruder).status_code == 404
            # Victim's workspace ID: membership is checked before any lookup.
            stolen = {"X-Workspace-ID": owner["X-Workspace-ID"]}
            assert client.get(path, headers=stolen).status_code == 403
        client.cookies.clear()
        for path in paths:
            assert client.get(path, headers=owner).status_code == 401


def test_trashed_documents_hide_original_and_pages(make_app, pg_engine):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "trash@example.com")
        accepted = upload(client, headers, make_pdf())
        wait_until_done(client, headers, accepted.headers["location"])
        document_id = accepted.json()["document_id"]
        now = datetime.now(UTC)
        with pg_engine.begin() as connection:
            connection.execute(
                update(Document).values(deleted_at=now, restore_until=now + timedelta(days=30))
            )
        for suffix in ("original", "pages", "pages/1"):
            response = client.get(f"/api/v1/documents/{document_id}/{suffix}", headers=headers)
            assert response.status_code == 404, suffix


def test_original_is_available_before_any_page_text_exists(make_app):
    content = make_pdf(marker="unqueued")
    with TestClient(make_app(fake=False)) as client:
        headers = sign_up(client, "early@example.com")
        response = upload(client, headers, content)
        assert response.status_code == 503  # Saved, but no processing backend is configured.
        document_id = response.json()["error"]["document_id"]
        pages = client.get(f"/api/v1/documents/{document_id}/pages", headers=headers)
        assert pages.status_code == 200 and pages.json()["total"] == 0
        original = client.get(f"/api/v1/documents/{document_id}/original", headers=headers)
        assert original.status_code == 200 and original.content == content


def test_tiff_previews_as_jpeg_while_the_original_stays_a_tiff(make_app):
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(buffer, format="TIFF")
    tiff = buffer.getvalue()
    with TestClient(make_app()) as client:
        headers = sign_up(client, "tiff@example.com")
        accepted = upload(client, headers, tiff, filename="scan.tiff")
        assert accepted.status_code == 202, accepted.text
        document_id = accepted.json()["document_id"]

        preview = client.get(f"/api/v1/documents/{document_id}/preview", headers=headers)
        assert preview.status_code == 200
        assert preview.headers["content-type"] == "image/jpeg"
        assert Image.open(io.BytesIO(preview.content)).format == "JPEG"

        original = client.get(f"/api/v1/documents/{document_id}/original", headers=headers)
        assert original.content == tiff and original.headers["content-type"] == "image/tiff"

        pdf = upload(client, headers, make_pdf(), filename="a.pdf")
        other = client.get(
            f"/api/v1/documents/{pdf.json()['document_id']}/preview", headers=headers
        )
        assert other.status_code == 409


def test_reprocess_runs_a_new_job_and_bumps_the_page_revision(make_app):
    with TestClient(make_app()) as client:
        headers = sign_up(client, "redo@example.com")
        accepted = upload(client, headers, make_pdf(pages=2))
        job = wait_until_done(client, headers, accepted.headers["location"])
        assert job["status"] == "completed", job
        document_id = accepted.json()["document_id"]
        before = client.get(f"/api/v1/documents/{document_id}/pages/1", headers=headers).json()

        redo = client.post(
            f"/api/v1/documents/{document_id}/reprocess",
            headers=headers,
            json={"ocr_mode": "printed", "ocr_preprocess": False},
        )
        assert redo.status_code == 202, redo.text
        new_job = redo.json()["job_id"]
        assert new_job != accepted.json()["job_id"]
        job = wait_until_done(client, headers, redo.headers["location"])
        assert job["status"] == "completed", job
        after = client.get(f"/api/v1/documents/{document_id}/pages/1", headers=headers).json()
        assert after["revision"] == before["revision"] + 1

        # Mix needs an LLM model, which needs a saved key.
        mix = client.post(
            f"/api/v1/documents/{document_id}/reprocess", headers=headers, json={"ocr_mode": "mix"}
        )
        assert mix.status_code == 422, mix.text
        unknown = client.post(
            "/api/v1/documents/00000000-0000-0000-0000-000000000000/reprocess",
            headers=headers,
            json={},
        )
        assert unknown.status_code == 404


def test_text_and_pdf_with_text_downloads(make_app):
    import io

    from pypdf import PdfReader

    with TestClient(make_app()) as client:
        headers = sign_up(client, "export@example.com")
        accepted = upload(client, headers, make_pdf(pages=2))
        job = wait_until_done(client, headers, accepted.headers["location"])
        assert job["status"] == "completed", job
        document_id = accepted.json()["document_id"]
        page = client.get(f"/api/v1/documents/{document_id}/pages/1", headers=headers).json()
        fixed = client.patch(
            f"/api/v1/documents/{document_id}/pages/1",
            headers=headers,
            json={"corrected_text": "Corrected first page", "expected_revision": page["revision"]},
        )
        assert fixed.status_code == 200, fixed.text

        text = client.get(f"/api/v1/documents/{document_id}/text", headers=headers)
        assert text.status_code == 200
        assert text.headers["content-type"].startswith("text/plain")
        assert "attachment" in text.headers["content-disposition"]
        assert ".txt" in text.headers["content-disposition"]
        assert "--- Page 1 ---\nCorrected first page" in text.text
        assert "--- Page 2 ---" in text.text

        both = client.get(f"/api/v1/documents/{document_id}/pdf-with-text", headers=headers)
        assert both.status_code == 200
        assert both.headers["content-type"] == "application/pdf"
        pages = PdfReader(io.BytesIO(both.content)).pages
        assert len(pages) == 4  # Each original page, then its text.
        assert "Corrected first page" in pages[1].extract_text()

        other = sign_up(client, "someone@example.com")
        assert client.get(f"/api/v1/documents/{document_id}/text", headers=other).status_code == 404
