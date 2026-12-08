import asyncio
import re
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.contracts.common import ERRORS
from app.api.contracts.examples import (
    DOCUMENT_EXAMPLE,
    DOCUMENT_ID,
    JOB_EXAMPLES,
    JOB_ID,
    PAGE_EXAMPLE,
    UPLOAD_EXAMPLE,
    json_example,
)
from app.api.dependencies import get_queue, get_storage, require_csrf, require_workspace
from app.core.context import WorkspaceContext
from app.core.database import get_session
from app.schemas.common import LanguageCode, PaginatedResponse, PaginationParams
from app.schemas.documents import (
    MAX_UPLOAD_BYTES,
    DocumentListParams,
    DocumentRead,
    DocumentUpdate,
    ReprocessRequest,
    UploadAccepted,
)
from app.schemas.errors import DuplicateDocumentResponse, QueueSubmissionResponse
from app.schemas.jobs import JobListParams, JobRead
from app.schemas.ocr import ModelId
from app.schemas.pages import PageCorrection, PageRead
from app.services.archive_reads import ArchiveReadService
from app.services.documents import DocumentService
from app.services.edits import DocumentEditService
from app.services.exports import ExportService
from app.services.jobs import JobSubmissionService
from app.services.ports import JobQueue
from app.services.reprocess import ReprocessService
from app.services.storage import FileStorage
from app.services.trash import TrashPurgeService
from app.services.uploads import UploadService

UPLOAD_FIELDS = {
    "file",
    "folder_id",
    "ocr_languages",
    "ocr_mode",
    "ocr_models",
    "ocr_preprocess",
}


class DocumentRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        if self.methods != {"POST"} or not self.path.endswith("/documents"):
            return original

        async def limited_multipart(request):
            async with request.form(max_files=1, max_fields=40, max_part_size=4096) as form:
                if set(form) - UPLOAD_FIELDS or len(form.getlist("folder_id")) > 1:
                    raise HTTPException(422)
                return await original(request)

        return limited_multipart


router = APIRouter(
    tags=["Documents"],
    route_class=DocumentRoute,
    dependencies=[Depends(require_workspace)],
    responses={code: ERRORS[code] for code in (401, 403, 404, 422, 500)},
)
Context = Annotated[WorkspaceContext, Depends(require_workspace)]
Session = Annotated[AsyncSession, Depends(get_session)]
Queue = Annotated[JobQueue, Depends(get_queue)]
Storage = Annotated[FileStorage, Depends(get_storage)]
CSRF = [Depends(require_csrf)]
ACCEPTED = {
    **json_example(UPLOAD_EXAMPLE),
    "headers": {
        "Location": {
            "description": "Job polling URL.",
            "schema": {"type": "string"},
            "example": f"/api/v1/jobs/{JOB_ID}",
        }
    },
}
PagePath = Annotated[int, Path(ge=1, description="Page number, starting at 1.")]
STREAM_CHUNK_BYTES = 256 * 1024
QUEUE_ERROR = {
    "model": QueueSubmissionResponse,
    "description": "The original and job are saved; retry submission using the returned URL.",
}


@router.post(
    "/documents",
    response_model=UploadAccepted,
    status_code=202,
    dependencies=CSRF,
    summary="Upload a document for background processing",
    openapi_extra={"x-max-file-size": MAX_UPLOAD_BYTES},
    responses={
        202: ACCEPTED,
        400: ERRORS[400],
        413: ERRORS[413],
        415: ERRORS[415],
        503: QUEUE_ERROR,
        409: {
            "model": DuplicateDocumentResponse,
            "description": "The document already exists in this workspace, including trash.",
            **json_example(
                {
                    "error": {
                        "code": "duplicate_document",
                        "message": "This document already exists.",
                        "request_id": "a60614ef613f49a58ba68c2d1dd4ca04",
                        "details": [],
                        "existing_document_id": DOCUMENT_ID,
                        "in_trash": False,
                    }
                }
            ),
        },
    },
)
async def upload_document(
    request: Request,
    response: Response,
    context: Context,
    storage: Storage,
    queue: Queue,
    file: Annotated[
        UploadFile,
        File(description="One PDF, JPEG, PNG, TIFF, or WebP; configured limit up to 50 MiB."),
    ],
    ocr_languages: Annotated[list[LanguageCode], Form(default_factory=list, max_length=8)],
    ocr_models: Annotated[
        list[ModelId],
        Form(
            default_factory=list,
            max_length=16,
            description="Models for this upload (OCR model and LLM model ids from "
            "GET /ocr/models). Omit to use the account's saved choice.",
        ),
    ],
    folder_id: Annotated[UUID | None, Form()] = None,
    ocr_mode: Annotated[
        Literal["auto", "printed", "handwritten", "llm", "mix"],
        Form(
            description="What the pages contain; auto detects printed or handwritten text. "
            '"llm" reads with the account\'s Auto-LLM model; "mix" reads locally, then that model '
            "corrects the text."
        ),
    ] = "auto",
    ocr_preprocess: Annotated[
        bool | None,
        Form(description="Automatic preprocessing for this upload; omit to use the saved choice."),
    ] = None,
):
    """Validate contents, save the original and job, then submit for background processing.

    Omit languages for auto-detection; selected languages must be configured on the server.
    `ocr_mode` picks the text recognizer: auto (default) decides per page, printed or handwritten
    forces one. `ocr_models`, `ocr_languages` and `ocr_preprocess` override the account's
    saved choices (Settings) for this upload only.
    Queue errors retain the document/job and return a recovery URL. Poll Location for job status.
    """
    service = UploadService(
        request.app.state.session_factory, storage, queue, request.app.state.settings
    )
    document_id, job_id = await service.upload(
        context,
        file.file,
        filename=file.filename,
        folder_id=folder_id,
        ocr_languages=ocr_languages,
        ocr_mode=ocr_mode,
        ocr_models=ocr_models,
        ocr_preprocess=ocr_preprocess,
    )
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return UploadAccepted(document_id=document_id, job_id=job_id)


@router.get("/documents", response_model=PaginatedResponse[DocumentRead], summary="List documents")
async def list_documents(
    context: Context, session: Session, params: Annotated[DocumentListParams, Query()]
):
    """Filter the archive; in_trash=true lists trash. Dates are inclusive; match all tags."""
    return await ArchiveReadService(session, context).list_documents(params)


@router.get(
    "/documents/{document_id}",
    response_model=DocumentRead,
    summary="Read document metadata",
    responses={200: json_example(DOCUMENT_EXAMPLE)},
)
async def read_document(document_id: UUID, context: Context, session: Session):
    return await ArchiveReadService(session, context).document(document_id)


def content_disposition(kind: str, filename: str) -> str:
    """RFC 6266 header with an ASCII fallback; the name was validated at upload."""
    fallback = re.sub(r"[^A-Za-z0-9._ ()-]", "_", filename) or "document"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


async def read_chunks(stream):
    """Read off the event loop and always close the file, including on client disconnect."""
    try:
        while chunk := await asyncio.to_thread(stream.read, STREAM_CHUNK_BYTES):
            yield chunk
    finally:
        await asyncio.to_thread(stream.close)


@router.get(
    "/documents/{document_id}/original",
    response_class=StreamingResponse,
    summary="Download the original",
    responses={
        200: {
            "description": "The uploaded file with its validated media type.",
            "content": {
                media_type: {"schema": {"type": "string", "format": "binary"}}
                for media_type in (
                    "application/pdf",
                    "image/jpeg",
                    "image/png",
                    "image/tiff",
                    "image/webp",
                )
            },
        }
    },
)
async def original_file(
    document_id: UUID,
    request: Request,
    context: Context,
    storage: Storage,
    download: Annotated[
        bool, Query(description="Send as an attachment instead of for inline display.")
    ] = False,
):
    """Check workspace access on every request; an ID alone never grants access.

    Clients send X-Workspace-ID, so browsers fetch the file and display it from a blob URL.
    Trashed documents return 404.
    """
    service = DocumentService(request.app.state.session_factory, storage)
    original, stream = await service.open_original_file(context, document_id)
    return StreamingResponse(
        read_chunks(stream),
        media_type=original.media_type,
        headers={
            "Content-Length": str(original.size_bytes),
            "Content-Disposition": content_disposition(
                "attachment" if download else "inline", original.filename
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/documents/{document_id}/preview",
    response_class=Response,
    summary="Preview a TIFF as JPEG",
    responses={
        200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}},
        409: ERRORS[409],
    },
)
async def preview_file(document_id: UUID, request: Request, context: Context, storage: Storage):
    """First page of a TIFF original as JPEG, because browsers cannot display TIFF.

    The original is still downloaded as the TIFF from `/original`. Other types return 409.
    """
    service = DocumentService(request.app.state.session_factory, storage)
    jpeg = await service.open_jpeg_preview(context, document_id)
    return Response(
        jpeg,
        media_type="image/jpeg",
        headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"},
    )


@router.patch(
    "/documents/{document_id}",
    response_model=DocumentRead,
    dependencies=CSRF,
    summary="Update document metadata",
)
async def update_document(
    document_id: UUID, body: DocumentUpdate, request: Request, context: Context
):
    """Omitted fields stay unchanged; null clears nullable values; [] clears tags.

    Folder and tag IDs must belong to the active workspace, otherwise 422 points at the field.
    `metadata` holds user-confirmed values; AI suggestions are never applied implicitly.
    """
    return await DocumentEditService(request.app.state.session_factory, context).update(
        document_id, body
    )


@router.delete(
    "/documents/{document_id}",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    summary="Move a document to trash",
)
async def trash_document(document_id: UUID, request: Request, context: Context):
    """Soft-delete for 30 days (720 hours, database clock). Repeating the call is a no-op.

    Trashed documents disappear from lists, search, page/original routes, and chat retrieval.
    A job still queued or running is not cancelled: the worker discards results for trashed
    documents, and a queued job continues if the document is restored.
    """
    await DocumentEditService(request.app.state.session_factory, context).trash(document_id)


@router.post(
    "/documents/{document_id}/restore",
    response_model=DocumentRead,
    dependencies=CSRF,
    responses={409: ERRORS[409]},
    summary="Restore a document from trash",
)
async def restore_document(document_id: UUID, request: Request, context: Context):
    """Restore while now < restore_until; 409 restore_window_expired afterwards,
    409 restore_conflict if an active copy with the same content exists, 404 if purged.

    Restoring a document that is not in trash returns it unchanged.
    """
    return await DocumentEditService(request.app.state.session_factory, context).restore(
        document_id
    )


@router.get(
    "/documents/{document_id}/searchable-pdf",
    response_class=StreamingResponse,
    summary="Download a searchable PDF",
    responses={
        200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}},
        409: ERRORS[409],
    },
)
async def searchable_pdf(document_id: UUID, request: Request, context: Context, storage: Storage):
    """Download the worker-generated PDF, or 409 artifact_unavailable while none exists.

    Its text layer holds OCR output; `searchable_pdf_outdated` on the document reports when
    corrected page text is not reflected in it.
    """
    service = DocumentService(request.app.state.session_factory, storage)
    original, stream = await service.open_searchable(context, document_id)
    stem = original.filename.rsplit(".", 1)[0] or "document"
    return StreamingResponse(
        read_chunks(stream),
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition("attachment", f"{stem} (searchable).pdf"),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/documents/{document_id}/text",
    response_class=Response,
    summary="Download the text",
    responses={
        200: {"content": {"text/plain": {"schema": {"type": "string"}}}},
        409: ERRORS[409],
    },
)
async def download_text(document_id: UUID, request: Request, context: Context, storage: Storage):
    """The text of every page as a UTF-8 file, using corrected text where there is any.

    Several pages are separated by a "--- Page N ---" line. 409 while no text exists yet.
    """
    service = ExportService(request.app.state.session_factory, storage)
    filename, text = await service.text(context, document_id)
    stem = filename.rsplit(".", 1)[0] or "document"
    return Response(
        text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": content_disposition("attachment", f"{stem}.txt"),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/documents/{document_id}/pdf-with-text",
    response_class=Response,
    summary="Download a PDF of the original pages and their text",
    responses={
        200: {"content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}},
    },
)
async def download_pdf_with_text(
    document_id: UUID, request: Request, context: Context, storage: Storage
):
    """Each original page followed by a page with its text (selectable and searchable).

    Built on request from the stored original and the current text, so corrections are
    included. Unlike the searchable PDF, it exists for handwriting and LLM readings too.
    """
    service = ExportService(request.app.state.session_factory, storage)
    filename, pdf = await service.combined(context, document_id)
    stem = filename.rsplit(".", 1)[0] or "document"
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition("attachment", f"{stem} (with text).pdf"),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/documents/{document_id}/pages",
    response_model=PaginatedResponse[PageRead],
    summary="List extracted pages",
    tags=["Pages"],
)
async def list_pages(
    document_id: UUID,
    context: Context,
    session: Session,
    params: Annotated[PaginationParams, Query()],
):
    """List available pages by page_number ascending. Processing may yield an incomplete list."""
    return await ArchiveReadService(session, context).list_pages(document_id, params)


@router.get(
    "/documents/{document_id}/pages/{page_number}",
    response_model=PageRead,
    summary="Read extracted page text",
    tags=["Pages"],
    responses={200: json_example(PAGE_EXAMPLE)},
)
async def read_page(document_id: UUID, page_number: PagePath, context: Context, session: Session):
    """Confidence is normalized to 0–1, or null if unavailable. Text is plain text, never HTML."""
    return await ArchiveReadService(session, context).page(document_id, page_number)


@router.patch(
    "/documents/{document_id}/pages/{page_number}",
    response_model=PageRead,
    dependencies=CSRF,
    summary="Correct a page's text",
    tags=["Pages"],
    responses={409: ERRORS[409]},
)
async def correct_page(
    document_id: UUID,
    page_number: PagePath,
    body: PageCorrection,
    request: Request,
    context: Context,
):
    """Preserve OCR text; null removes the correction, while an empty string is a valid correction.

    expected_revision must equal the page's current revision; a stale edit returns 409 and the
    client should reload the page. Search uses the new effective text immediately; the bumped
    revision invalidates AI caches keyed by revision.
    """
    return await DocumentEditService(request.app.state.session_factory, context).correct_page(
        document_id, page_number, body
    )


@router.get(
    "/jobs",
    response_model=PaginatedResponse[JobRead],
    tags=["Jobs"],
    summary="List processing jobs",
)
async def list_jobs(context: Context, session: Session, params: Annotated[JobListParams, Query()]):
    """Newest first by default, ID ascending for ties. Exclude jobs whose document is in trash."""
    return await ArchiveReadService(session, context).list_jobs(params)


@router.get(
    "/jobs/{job_id}",
    response_model=JobRead,
    tags=["Jobs"],
    summary="Poll a processing job",
    responses={200: {"content": {"application/json": {"examples": JOB_EXAMPLES}}}},
)
async def read_job(job_id: UUID, context: Context, session: Session):
    """Poll approximately every two seconds. A failed job is HTTP 200 with a safe error object.

    Stop polling at completed/failed. processing_mode labels development fake results.
    can_resubmit indicates a recoverable dispatch or a development job that can be resumed.
    """
    return await ArchiveReadService(session, context).job(job_id)


@router.post(
    "/jobs/{job_id}/cancel",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    tags=["Jobs"],
    summary="Cancel processing and permanently delete the uploaded document",
)
async def cancel_job(job_id: UUID, request: Request, context: Context, storage: Storage):
    """Delete the original, generated files, document, and jobs. This cannot be undone.

    The worker stops when its next lease check sees that the job is gone; late results are
    discarded. A completion racing this request is also deleted. Upload again to restart.
    Missing jobs, including previously cancelled jobs, return 404.
    """
    await TrashPurgeService(request.app.state.session_factory, storage).cancel_job(context, job_id)


@router.post(
    "/documents/{document_id}/reprocess",
    response_model=UploadAccepted,
    status_code=202,
    dependencies=CSRF,
    summary="Read a stored document again with different settings",
    responses={
        202: ACCEPTED,
        422: ERRORS[422],
        404: ERRORS[404],
        409: ERRORS[409],
        503: QUEUE_ERROR,
    },
)
async def reprocess_document(
    document_id: UUID,
    body: ReprocessRequest,
    request: Request,
    response: Response,
    context: Context,
    queue: Queue,
):
    """Create a new OCR job for the stored original; the options work as they do for an upload.

    The pages get a new revision with the new text; corrections stay as they are. Returns 409
    while the document has a queued or running job.
    """
    service = ReprocessService(request.app.state.session_factory, queue, request.app.state.settings)
    job_id = await service.reprocess(context, document_id, **body.model_dump())
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return UploadAccepted(document_id=document_id, job_id=job_id)


@router.post(
    "/jobs/{job_id}/resubmit",
    response_model=UploadAccepted,
    status_code=202,
    dependencies=CSRF,
    tags=["Jobs"],
    summary="Retry job submission",
    responses={202: ACCEPTED, 409: ERRORS[409], 503: QUEUE_ERROR},
)
async def resubmit_job(
    job_id: UUID, request: Request, response: Response, context: Context, queue: Queue
):
    """Reuse the same job ID after a missing/failed dispatch; acknowledged active jobs are a no-op.

    Completed jobs and OCR failures return 409. This endpoint never creates a second document.
    """
    service = JobSubmissionService(
        request.app.state.session_factory,
        queue,
        timeout=request.app.state.settings.queue_submission_timeout_seconds,
    )
    document_id = await service.submit(context, job_id)
    response.headers["Location"] = f"/api/v1/jobs/{job_id}"
    return UploadAccepted(document_id=document_id, job_id=job_id)
