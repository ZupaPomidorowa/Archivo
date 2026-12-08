import re
from datetime import UTC, datetime, timedelta
from pathlib import PurePath

from sqlalchemy import func, select

from app.models import Document, DocumentPage, LlmUsage, ProcessingJob, Tag, User
from app.schemas.documents import DocumentSuggestions
from app.services.exceptions import NotFound
from app.services.job_states import QUEUE_UNAVAILABLE, state_of
from app.services.processing_results import (
    ERROR_MESSAGES,
    ClaimedJob,
    DocumentResult,
    HeartbeatResult,
    PageCountMismatch,
    WorkerErrorCode,
)


def fake_suggestions(filename: str) -> DocumentSuggestions:
    """Deterministic, clearly labelled suggestions so the accept controls can be demonstrated."""
    stem = re.sub(r"[_\s]+", " ", PurePath(filename).stem).strip() or "Untitled document"
    return DocumentSuggestions(
        title=stem[:1].upper() + stem[1:255],
        summary="DEVELOPMENT FAKE: no AI was used. This placeholder demonstrates suggestions.",
        tags=["development-fake"],
    )


class ProcessingRepository:
    """Worker-side persistence for verified queue IDs; no HTTP/client context is accepted."""

    def __init__(self, session, workspace_id):
        self.session, self.workspace_id = session, workspace_id

    async def lock(self, document_id, job_id):
        document = await self.session.scalar(
            select(Document)
            .where(
                Document.workspace_id == self.workspace_id,
                Document.id == document_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        job = await self.session.scalar(
            select(ProcessingJob)
            .where(
                ProcessingJob.workspace_id == self.workspace_id,
                ProcessingJob.document_id == document_id,
                ProcessingJob.id == job_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if document is None or job is None:
            raise NotFound()
        return document, job

    async def start_fake(self, document_id, job_id):
        document, job = await self.lock(document_id, job_id)
        if (
            document.deleted_at is not None
            or job.status != "queued"
            or job.submitted_at is None
            or job.processing_mode != "development_fake"
        ):
            return False
        state_of(job).start(document, job, datetime.now(UTC), progress=10)
        await self.session.flush()
        return True

    async def complete_fake(self, document_id, job_id):
        document, job = await self.lock(document_id, job_id)
        if (
            document.deleted_at is not None
            or job.status != "processing"
            or job.processing_mode != "development_fake"
        ):
            return
        existing = {
            page.page_number: page
            for page in (
                await self.session.scalars(
                    select(DocumentPage)
                    .where(
                        DocumentPage.workspace_id == self.workspace_id,
                        DocumentPage.document_id == document_id,
                    )
                    .with_for_update()
                )
            ).all()
        }
        count = document.page_count or 1
        for number in range(1, count + 1):
            page = existing.get(number)
            if page is None:
                page = DocumentPage(
                    workspace_id=self.workspace_id, document_id=document_id, page_number=number
                )
                self.session.add(page)
            else:
                page.revision += 1
            page.ocr_text = (
                "DEVELOPMENT FAKE: no OCR was performed.\n"
                f"Document: {document.original_filename}\nPage {number} of {count}."
            )
            page.language = job.ocr_languages[0] if job.ocr_languages else None
            page.confidence = None
        state_of(job).complete(document, job, datetime.now(UTC))
        document.page_count = count
        document.ai_suggestions = fake_suggestions(document.original_filename).model_dump(
            mode="json", exclude_none=True
        )
        await self.session.flush()

    async def fail_fake(self, document_id, job_id, *, interrupted=False):
        document, job = await self.lock(document_id, job_id)
        if job.processing_mode != "development_fake" or job.status not in {"queued", "processing"}:
            return
        # An interrupted demo job never finished: like a queue failure, it can be resubmitted.
        code, message = (
            (QUEUE_UNAVAILABLE, "Development processing was interrupted. Retry submission.")
            if interrupted
            else ("processing_failed", "Development processing failed.")
        )
        state_of(job).fail(document, job, datetime.now(UTC), code, message)
        await self.session.flush()

    async def save_suggestions(self, document_id, suggestions) -> bool:
        """Store AI suggestions for a document (the worker's AI metadata step calls this).

        Validates against the public schema and writes only ``ai_suggestions``: confirmed title,
        type, folder, tags, metadata, and corrected text are never changed here. Returns False
        for a document in trash so a late AI result does not touch it.
        """
        validated = DocumentSuggestions.model_validate(suggestions)
        document = await self.session.scalar(
            select(Document)
            .where(Document.workspace_id == self.workspace_id, Document.id == document_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if document is None:
            raise NotFound()
        if document.deleted_at is not None:
            return False
        document.ai_suggestions = validated.model_dump(mode="json", exclude_none=True) or None
        await self.session.flush()
        return True

    # Reads for the AI metadata step; no locks, workspace-scoped.

    async def effective_pages(self, document_id) -> list[tuple[int, str]] | None:
        """Page numbers and effective text (corrected when present) of a non-trashed document.

        None when the document is in trash or gone, so no AI work is spent on it.
        """
        deleted = await self.session.scalar(
            select(Document.deleted_at.is_not(None)).where(
                Document.workspace_id == self.workspace_id, Document.id == document_id
            )
        )
        if deleted is None or deleted:
            return None
        rows = await self.session.execute(
            select(
                DocumentPage.page_number,
                func.coalesce(DocumentPage.corrected_text, DocumentPage.ocr_text, ""),
            )
            .where(
                DocumentPage.workspace_id == self.workspace_id,
                DocumentPage.document_id == document_id,
            )
            .order_by(DocumentPage.page_number)
        )
        return [(number, text) for number, text in rows]

    async def vocabulary(self, limit: int) -> tuple[list[str], list[str]]:
        """The workspace's tag names and document types in use, alphabetically, `limit` each."""
        tags = await self.session.scalars(
            select(Tag.name)
            .where(Tag.workspace_id == self.workspace_id)
            .order_by(func.lower(Tag.name))
            .limit(limit)
        )
        kinds = await self.session.scalars(
            select(Document.document_type)
            .where(
                Document.workspace_id == self.workspace_id,
                Document.document_type.is_not(None),
                Document.deleted_at.is_(None),
            )
            .group_by(Document.document_type)
            .order_by(func.lower(Document.document_type))
            .limit(limit)
        )
        return list(tags), list(kinds)

    # Real worker. Every method locks the document, then the job, through
    # `lock()`, and reads the time from the database so leases do not depend on host clocks.
    # Claim, heartbeat and finish rules for worker jobs.

    async def _now(self) -> datetime:
        return await self.session.scalar(select(func.now()))

    @staticmethod
    def _holds(job, worker_id) -> bool:
        return (
            job.status == "processing"
            and job.processing_mode == "external"
            and job.worker_id == worker_id
        )

    async def claim(self, document_id, job_id, *, worker_id, lease_seconds) -> ClaimedJob | None:
        """Start a queued external job; None if it is not claimable (skip it quietly)."""
        document, job = await self.lock(document_id, job_id)
        if (
            document.deleted_at is not None
            or job.status != "queued"
            or job.submitted_at is None
            or job.processing_mode != "external"
        ):
            return None
        now = await self._now()
        lease_until = now + timedelta(seconds=lease_seconds)
        state_of(job).start(
            document, job, now, progress=5, worker_id=worker_id, lease_until=lease_until
        )
        job.claim_count += 1
        await self.session.flush()
        llm_key = ""
        if job.llm_models and job.created_by is not None:
            llm_key = await self.session.scalar(
                select(User.openrouter_key).where(User.id == job.created_by)
            )
        return ClaimedJob(
            workspace_id=self.workspace_id,
            document_id=document.id,
            job_id=job.id,
            original_storage_key=document.original_storage_key,
            media_type=document.media_type,
            page_count=document.page_count,
            ocr_languages=tuple(job.ocr_languages or ()),
            ocr_mode=job.ocr_mode,
            ocr_models=tuple(job.ocr_models or ()),
            ocr_preprocess=job.ocr_preprocess,
            llm_models=tuple(job.llm_models or ()),
            llm_key=llm_key or "",
            created_by=job.created_by,
        )

    async def heartbeat(
        self, document_id, job_id, *, worker_id, progress, lease_seconds
    ) -> HeartbeatResult:
        """Extend the lease and record progress (never decreasing, below 100).

        "trashed" means the document went to trash: stop and `release()` the job.
        "lost" means the job is no longer this worker's: stop and write nothing.
        """
        document, job = await self.lock(document_id, job_id)
        if not self._holds(job, worker_id):
            return "lost"
        if document.deleted_at is not None:
            return "trashed"
        job.progress = max(job.progress or 0, min(int(progress), 99))
        job.lease_expires_at = await self._now() + timedelta(seconds=lease_seconds)
        await self.session.flush()
        return "ok"

    async def record_llm_usage(self, job: ClaimedJob, calls) -> None:
        """Store the usage of the language model calls made while processing `job`."""
        self.session.add_all(
            LlmUsage(
                workspace_id=self.workspace_id,
                user_id=job.created_by,
                job_id=job.job_id,
                provider="openrouter",
                model=call.model[:100],
                purpose=call.purpose or "ocr",
                input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,
                cost_usd=call.cost_usd,
            )
            for call in calls
        )
        await self.session.flush()

    async def complete(
        self, document_id, job_id, *, worker_id, result: DocumentResult, searchable_pdf_key
    ) -> tuple[bool, str | None]:
        """Write pages and finish the job in the caller's transaction.

        Returns (saved, replaced_key). When saved is False nothing was written and the caller
        deletes the PDF it stored. A replaced_key is the previous searchable PDF, to delete
        after commit. Existing pages get a new revision; `corrected_text` is never touched.
        Raises `PageCountMismatch` (writing nothing) if stored pages go beyond the result:
        removing them would discard user corrections.
        """
        document, job = await self.lock(document_id, job_id)
        if not self._holds(job, worker_id) or document.deleted_at is not None:
            return False, None
        existing = {
            page.page_number: page
            for page in (
                await self.session.scalars(
                    select(DocumentPage)
                    .where(
                        DocumentPage.workspace_id == self.workspace_id,
                        DocumentPage.document_id == document_id,
                    )
                    .order_by(DocumentPage.page_number)
                    .with_for_update()
                )
            ).all()
        }
        if existing and max(existing) > len(result.pages):
            raise PageCountMismatch()
        for result_page in result.pages:
            page = existing.get(result_page.page_number)
            if page is None:
                page = DocumentPage(
                    workspace_id=self.workspace_id,
                    document_id=document_id,
                    page_number=result_page.page_number,
                )
                self.session.add(page)
            else:
                page.revision += 1
            page.ocr_text = result_page.text
            page.language = result_page.language
            page.confidence = result_page.confidence
            page.ocr_model = result_page.ocr_model
        replaced = document.searchable_pdf_storage_key
        if replaced == searchable_pdf_key:
            replaced = None
        document.page_count = len(result.pages)
        document.searchable_pdf_storage_key = searchable_pdf_key
        state_of(job).complete(document, job, await self._now())
        await self.session.flush()
        return True, replaced

    async def fail(self, document_id, job_id, *, worker_id, code: WorkerErrorCode) -> bool:
        """Fail a job this worker holds, with the fixed message for `code`."""
        message = ERROR_MESSAGES[code]
        document, job = await self.lock(document_id, job_id)
        if not self._holds(job, worker_id):
            return False
        state_of(job).fail(document, job, await self._now(), code, message)
        await self.session.flush()
        return True

    async def release(self, document_id, job_id, *, worker_id) -> bool:
        """Put an unfinished job back in the queue (shutdown, or document trashed).

        The claim is not counted, so releases never push a job towards `max_claims`.
        """
        document, job = await self.lock(document_id, job_id)
        if not self._holds(job, worker_id):
            return False
        state_of(job).requeue(document, job)
        job.claim_count = max(job.claim_count - 1, 0)
        await self.session.flush()
        return True

    async def recover(self, document_id, job_id, *, max_claims) -> str | None:
        """Handle a job whose lease expired: "requeued", "failed", or None if not expired."""
        document, job = await self.lock(document_id, job_id)
        now = await self._now()
        if (
            job.status != "processing"
            or job.processing_mode != "external"
            or job.lease_expires_at is None
            or job.lease_expires_at > now
        ):
            return None
        if job.claim_count >= max_claims:
            code = "processing_failed"
            state_of(job).fail(document, job, now, code, ERROR_MESSAGES[code])
            await self.session.flush()
            return "failed"
        state_of(job).requeue(document, job)
        await self.session.flush()
        return "requeued"
