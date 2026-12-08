"""Read a stored document again with different settings (the viewer's "Redo OCR")."""

from uuid import uuid4

from sqlalchemy import select

from app.models import ProcessingJob
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, JobRepository
from app.services.exceptions import Conflict, InvalidUploadOptions
from app.services.jobs import JobSubmissionService
from app.services.ocr_models import OcrModelService


class ReprocessService:
    """Creates a new job for an existing document and submits it.

    The options follow the rules of an upload (`UploadService`). The worker then replaces the
    pages' OCR text with a new revision; corrections people made are never overwritten.
    """

    def __init__(self, sessions, queue, settings):
        self.sessions, self.settings = sessions, settings
        self.processing_mode = queue.processing_mode
        self.models = OcrModelService(sessions, settings)
        self.jobs = JobSubmissionService(
            sessions, queue, timeout=settings.queue_submission_timeout_seconds
        )

    async def reprocess(
        self,
        context,
        document_id,
        *,
        ocr_languages=(),
        ocr_mode="auto",
        ocr_models=(),
        ocr_preprocess=None,
    ):
        if len(ocr_languages) > 8 or not set(ocr_languages) <= set(
            self.settings.supported_ocr_languages
        ):
            raise InvalidUploadOptions()
        if not ocr_languages:
            ocr_languages = await self.models.job_languages(context.user_id)
        models, llm_models = await self.models.for_upload(context.user_id, ocr_models, ocr_mode)
        if ocr_preprocess is None:
            ocr_preprocess = await self.models.preprocess(context.user_id)
        job_id = uuid4()
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            document = await DocumentRepository(session, context).get(document_id, lock=True)
            busy = await session.scalar(
                select(ProcessingJob.id)
                .where(
                    ProcessingJob.workspace_id == context.workspace_id,
                    ProcessingJob.document_id == document.id,
                    ProcessingJob.status.in_(("queued", "processing")),
                )
                .limit(1)
            )
            if busy is not None or not document.original_storage_key:
                raise Conflict()  # Wait for the running job, or cancel it, first.
            await JobRepository(session, context).create(
                document.id,
                job_id=job_id,
                ocr_languages=list(dict.fromkeys(ocr_languages)),
                processing_mode=self.processing_mode,
                ocr_mode=ocr_mode,
                ocr_models=models,
                ocr_preprocess=ocr_preprocess,
                llm_models=llm_models,
                created_by=context.user_id,
            )
        await self.jobs.submit(context, job_id)
        return job_id
