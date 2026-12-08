"""Public sample data for OpenAPI; no example is returned by a live endpoint."""

from app.schemas.chat import ChatReply
from app.schemas.documents import DocumentRead, UploadAccepted
from app.schemas.jobs import JobRead
from app.schemas.pages import PageRead

DOCUMENT_ID = "11111111-1111-4111-8111-111111111111"
JOB_ID = "22222222-2222-4222-8222-222222222222"
WORKSPACE_ID = "33333333-3333-4333-8333-333333333333"
CONVERSATION_ID = "44444444-4444-4444-8444-444444444444"
CREATED_AT = "2026-11-09T10:00:00Z"

UPLOAD_EXAMPLE = UploadAccepted(document_id=DOCUMENT_ID, job_id=JOB_ID).model_dump(mode="json")
DOCUMENT_EXAMPLE = DocumentRead(
    id=DOCUMENT_ID,
    workspace_id=WORKSPACE_ID,
    original_filename="invoice.pdf",
    media_type="application/pdf",
    size_bytes=204800,
    status="queued",
    created_at=CREATED_AT,
    updated_at=CREATED_AT,
).model_dump(mode="json")

_job = {
    "id": JOB_ID,
    "workspace_id": WORKSPACE_ID,
    "document_id": DOCUMENT_ID,
    "created_at": CREATED_AT,
}
JOB_EXAMPLES = {
    "queued": JobRead(**_job, status="queued", progress=0),
    "processing": JobRead(
        **_job, status="processing", progress=42, started_at="2026-11-09T10:00:01Z"
    ),
    "completed": JobRead(
        **_job,
        status="completed",
        progress=100,
        started_at="2026-11-09T10:00:01Z",
        finished_at="2026-11-09T10:00:15Z",
    ),
    "failed": JobRead(
        **_job,
        status="failed",
        finished_at="2026-11-09T10:00:02Z",
        error={"code": "invalid_document", "message": "The PDF could not be opened."},
    ),
}
JOB_EXAMPLES = {
    name: {"summary": name.capitalize(), "value": job.model_dump(mode="json")}
    for name, job in JOB_EXAMPLES.items()
}

PAGE_EXAMPLE = PageRead(
    document_id=DOCUMENT_ID,
    page_number=1,
    ocr_text="Invoice total: EUR 42.00",
    language="eng",
    confidence=0.96,
    revision=1,
    updated_at="2026-11-09T10:00:15Z",
).model_dump(mode="json")

CHAT_EXAMPLE = ChatReply(
    user_message={
        "id": "55555555-5555-4555-8555-555555555555",
        "conversation_id": CONVERSATION_ID,
        "role": "user",
        "content": "What is the invoice total?",
        "created_at": "2026-11-09T10:01:00Z",
    },
    assistant_message={
        "id": "66666666-6666-4666-8666-666666666666",
        "conversation_id": CONVERSATION_ID,
        "role": "assistant",
        "content": "The invoice total is EUR 42.00.",
        "created_at": "2026-11-09T10:01:03Z",
        "citations": [
            {
                "document_id": DOCUMENT_ID,
                "document_title": "invoice.pdf",
                "page_number": 1,
                "quote": "Invoice total: EUR 42.00",
            }
        ],
    },
).model_dump(mode="json")


def json_example(value: dict) -> dict:
    return {"content": {"application/json": {"example": value}}}
