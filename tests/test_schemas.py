from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.contracts.examples import (
    CHAT_EXAMPLE,
    DOCUMENT_EXAMPLE,
    DOCUMENT_ID,
    JOB_EXAMPLES,
    PAGE_EXAMPLE,
    UPLOAD_EXAMPLE,
)
from app.schemas.chat import ChatReply, Citation, MessageCreate
from app.schemas.common import PaginationParams
from app.schemas.documents import DocumentListParams, DocumentRead, DocumentUpdate, UploadAccepted
from app.schemas.folders import FolderCreate
from app.schemas.jobs import JobRead
from app.schemas.pages import PageCorrection, PageRead
from app.schemas.search import SearchParams
from app.schemas.tags import TagCreate
from app.schemas.users import RegisterRequest, UserRead


@pytest.mark.parametrize(
    ("schema", "payload"),
    [
        (DocumentRead, DOCUMENT_EXAMPLE),
        (UploadAccepted, UPLOAD_EXAMPLE),
        (PageRead, PAGE_EXAMPLE),
        (ChatReply, CHAT_EXAMPLE),
        *((JobRead, example["value"]) for example in JOB_EXAMPLES.values()),
    ],
)
def test_public_examples_round_trip(schema, payload):
    assert schema.model_validate(payload).model_dump(mode="json") == payload


def test_public_responses_filter_private_fields_from_dicts_and_database_objects():
    user = SimpleNamespace(
        id=DOCUMENT_ID,
        email="reader@example.com",
        created_at="2026-11-09T10:00:00Z",
        password_hash="private-hash",
        reset_token="private-token",
    )
    assert set(UserRead.model_validate(user).model_dump()) == {
        "id",
        "email",
        "display_name",
        "created_at",
    }
    document = DocumentRead.model_validate(
        {
            **DOCUMENT_EXAMPLE,
            "storage_key": "/private/original.pdf",
            "content_hash": "private-content-hash",
            "provider_response": {"api_key": "private-provider-key"},
        }
    )
    assert "private-" not in document.model_dump_json()


def test_registration_keeps_password_whitespace_and_redacts_representations():
    request = RegisterRequest(email="reader@example.com", password="  secret with spaces  ")
    assert request.password.get_secret_value() == "  secret with spaces  "
    assert "secret with spaces" not in repr(request)
    assert "secret with spaces" not in request.model_dump_json()


@pytest.mark.parametrize(
    ("schema", "payload"),
    [
        (RegisterRequest, {"email": "invalid", "password": "long-enough-password"}),
        (RegisterRequest, {"email": "reader@example.com", "password": "short"}),
        (FolderCreate, {"name": "   "}),
        (TagCreate, {"name": "x" * 101}),
        (PaginationParams, {"limit": 0}),
        (PaginationParams, {"limit": 101}),
        (PaginationParams, {"offset": -1}),
        (DocumentUpdate, {}),
        (DocumentUpdate, {"tag_ids": None}),
        (DocumentUpdate, {"owner_id": DOCUMENT_ID}),
        (DocumentUpdate, {"workspace_id": DOCUMENT_ID}),
        (DocumentUpdate, {"status": "completed"}),
        (DocumentUpdate, {"storage_key": "private/file.pdf"}),
        (PageCorrection, {"corrected_text": "text", "expected_revision": 0}),
        (PageCorrection, {"expected_revision": 1}),
        (PageCorrection, {"corrected_text": "text", "expected_revision": 1, "ocr_text": "fake"}),
        (MessageCreate, {"content": "  "}),
        (MessageCreate, {"content": "hello", "role": "assistant"}),
        (SearchParams, {"q": "   "}),
        (SearchParams, {"q": "text", "in_trash": True}),
        (DocumentListParams, {"sort_by": "storage_key"}),
        (DocumentListParams, {"uploaded_from": "2026-11-09T10:00:00"}),
        (
            DocumentListParams,
            {
                "uploaded_from": "2026-11-10T10:00:00Z",
                "uploaded_to": "2026-11-09T10:00:00Z",
            },
        ),
        (
            DocumentListParams,
            {
                "document_date_from": "2026-11-10",
                "document_date_to": "2026-11-09",
            },
        ),
    ],
)
def test_invalid_or_privileged_request_fields_are_rejected(schema, payload):
    with pytest.raises(ValidationError):
        schema.model_validate(payload)


def test_patch_distinguishes_omitted_null_and_empty_list():
    assert DocumentUpdate(title=None).model_dump(exclude_unset=True) == {"title": None}
    assert DocumentUpdate(tag_ids=[]).model_dump(exclude_unset=True) == {"tag_ids": []}
    assert DocumentUpdate(title="  Invoice  ").model_dump(exclude_unset=True) == {
        "title": "Invoice"
    }


@pytest.mark.parametrize("correction", [None, "", "  corrected text\n"])
def test_effective_text_preserves_deliberate_empty_and_whitespace_corrections(correction):
    page = PageRead.model_validate({**PAGE_EXAMPLE, "corrected_text": correction})
    expected = PAGE_EXAMPLE["ocr_text"] if correction is None else correction
    assert page.effective_text == expected
    assert page.model_dump()["effective_text"] == expected


@pytest.mark.parametrize(
    "changes",
    [
        {"page_number": 0},
        {"confidence": -0.1},
        {"confidence": 1.1},
        {"confidence": float("nan")},
    ],
)
def test_page_boundaries(changes):
    with pytest.raises(ValidationError):
        PageRead.model_validate({**PAGE_EXAMPLE, **changes})


def test_timestamps_normalize_to_utc_and_document_dates_remain_dates():
    params = DocumentListParams(
        uploaded_from="2026-11-09T12:00:00+02:00", document_date_from="2026-11-08"
    )
    assert params.uploaded_from == datetime(2026, 11, 9, 10, tzinfo=UTC)
    assert params.model_dump(mode="json")["uploaded_from"] == "2026-11-09T10:00:00Z"
    assert params.model_dump(mode="json")["document_date_from"] == "2026-11-08"


@pytest.mark.parametrize(
    ("example", "changes"),
    [
        ("queued", {"progress": 101}),
        ("queued", {"finished_at": "2026-11-09T10:00:30Z"}),
        ("completed", {"progress": 99}),
        ("completed", {"finished_at": None}),
        ("failed", {"error": None}),
        ("processing", {"started_at": "2026-11-08T10:00:00Z"}),
    ],
)
def test_inconsistent_job_results_are_rejected(example, changes):
    with pytest.raises(ValidationError):
        JobRead.model_validate({**JOB_EXAMPLES[example]["value"], **changes})


def test_citation_url_is_derived_from_ids_not_provider_supplied_urls():
    citation = Citation(
        document_id=DOCUMENT_ID,
        document_title="Invoice",
        page_number=2,
        source_url="https://untrusted.example/fake",
    )
    assert citation.source_url == f"/api/v1/documents/{DOCUMENT_ID}/pages/2"
