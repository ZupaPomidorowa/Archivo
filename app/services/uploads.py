import asyncio
from uuid import uuid4

from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import FolderRepository
from app.services.documents import DocumentService
from app.services.exceptions import InvalidUploadOptions
from app.services.jobs import JobSubmissionService
from app.services.ocr_models import OcrModelService
from app.services.tasks import finish_before_cancel
from app.services.upload_validation import inspect_upload, upload_filename


class UploadService:
    def __init__(self, sessions, storage, queue, settings):
        self.sessions, self.settings = sessions, settings
        self.documents = DocumentService(sessions, storage)
        self.jobs = JobSubmissionService(
            sessions, queue, timeout=settings.queue_submission_timeout_seconds
        )
        self.processing_mode = queue.processing_mode
        self.models = OcrModelService(sessions, settings)

    async def upload(
        self,
        context,
        source,
        *,
        filename,
        folder_id=None,
        ocr_languages=(),
        ocr_mode="auto",
        ocr_models=(),
        ocr_preprocess=None,
    ):
        filename = upload_filename(filename)
        if len(ocr_languages) > 8 or not set(ocr_languages) <= set(
            self.settings.supported_ocr_languages
        ):
            raise InvalidUploadOptions()
        if not ocr_languages:  # "Auto-detect": the languages the user chose in Settings.
            ocr_languages = await self.models.job_languages(context.user_id)
        models, llm_models = await self.models.for_upload(context.user_id, ocr_models, ocr_mode)
        if ocr_preprocess is None:
            ocr_preprocess = await self.models.preprocess(context.user_id)
        async with self.sessions() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            if folder_id is not None:
                await FolderRepository(session, context).get(folder_id)
        inspected = await finish_before_cancel(
            asyncio.to_thread(inspect_upload, source, self.settings)
        )
        job_id = uuid4()
        document = await self.documents.save(
            context,
            source,
            filename=filename,
            media_type=inspected.media_type,
            page_count=inspected.page_count,
            folder_id=folder_id,
            job_id=job_id,
            ocr_languages=list(dict.fromkeys(ocr_languages)),
            max_bytes=self.settings.max_upload_bytes,
            processing_mode=self.processing_mode,
            ocr_mode=ocr_mode,
            ocr_models=models,
            ocr_preprocess=ocr_preprocess,
            llm_models=llm_models,
            created_by=context.user_id,
        )
        await self.jobs.submit(context, job_id)
        return document.id, job_id
