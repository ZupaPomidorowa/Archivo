import asyncio
import logging
from dataclasses import dataclass
from typing import BinaryIO
from uuid import uuid4

from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.context import WorkspaceContext
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, FolderRepository, JobRepository
from app.schemas.documents import MAX_UPLOAD_BYTES, DocumentMediaType
from app.services.exceptions import ArtifactUnavailable, Conflict, DuplicateDocument, NotFound
from app.services.storage import FileStorage
from app.services.tasks import finish_before_cancel
from app.services.upload_validation import tiff_to_jpeg

logger = logging.getLogger("ocr.storage")


class StorageRecoveryRequired(Exception):
    """Keep the file until the database outcome can be checked by an operator."""


@dataclass(frozen=True)
class StoredDocumentFile:
    """Public download metadata; never includes the storage key or path."""

    filename: str
    media_type: str
    size_bytes: int | None


class DocumentService:
    def __init__(self, session_factory, storage: FileStorage):
        self.sessions = session_factory
        self.storage = storage

    async def save(
        self,
        context: WorkspaceContext,
        source: BinaryIO,
        *,
        filename: str,
        media_type: DocumentMediaType,
        max_bytes=MAX_UPLOAD_BYTES,
        folder_id=None,
        page_count=None,
        job_id=None,
        ocr_languages=(),
        processing_mode="external",
        ocr_mode="auto",
        ocr_models=(),
        ocr_preprocess=True,
        llm_models=(),
        created_by=None,
    ):
        return await finish_before_cancel(
            self._save(
                context,
                source,
                filename=filename,
                media_type=media_type,
                max_bytes=max_bytes,
                folder_id=folder_id,
                page_count=page_count,
                job_id=job_id,
                ocr_languages=ocr_languages,
                processing_mode=processing_mode,
                ocr_mode=ocr_mode,
                ocr_models=ocr_models,
                ocr_preprocess=ocr_preprocess,
                llm_models=llm_models,
                created_by=created_by,
            )
        )

    async def _save(
        self,
        context,
        source,
        *,
        filename,
        media_type,
        max_bytes,
        folder_id,
        page_count,
        job_id,
        ocr_languages,
        processing_mode,
        ocr_mode="auto",
        ocr_models=(),
        ocr_preprocess=True,
        llm_models=(),
        created_by=None,
    ):
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            if folder_id is not None:
                await FolderRepository(session, context).get(folder_id)
        stored = await asyncio.to_thread(self.storage.save, source, max_bytes=max_bytes)
        identifier = uuid4()
        committing = False
        try:
            async with self.sessions.begin() as session:
                await WorkspaceRepository(session).require_access(
                    context.user_id, context.workspace_id
                )
                repository = DocumentRepository(session, context)
                existing = await repository.by_hash(stored.content_hash)
                if existing:
                    raise DuplicateDocument(existing.id, in_trash=existing.deleted_at is not None)
                document = await repository.create(
                    document_id=identifier,
                    filename=filename,
                    media_type=media_type,
                    stored_file=stored,
                    folder_id=folder_id,
                    page_count=page_count,
                )
                if job_id is not None:
                    await JobRepository(session, context).create(
                        document.id,
                        job_id=job_id,
                        ocr_languages=ocr_languages,
                        processing_mode=processing_mode,
                        ocr_mode=ocr_mode,
                        ocr_models=ocr_models,
                        ocr_preprocess=ocr_preprocess,
                        llm_models=llm_models,
                        created_by=created_by,
                    )
                committing = True
            return document
        except Exception as error:
            # A connection can fail after COMMIT reaches PostgreSQL. Reconcile before deleting.
            if (
                committing
                and isinstance(error, DBAPIError)
                and not isinstance(error, IntegrityError)
            ):
                # The server may still be completing COMMIT; a fresh SELECT returning no row
                # would not prove rollback. Retain the bytes for reconciliation after recovery.
                logger.error(
                    "upload_commit_unknown storage_key=%s document_id=%s", stored.key, identifier
                )
                raise StorageRecoveryRequired() from error
            try:
                async with self.sessions() as session:
                    repository = DocumentRepository(session, context)
                    try:
                        await repository.get(identifier, include_trash=True)
                    except NotFound:
                        committed = False
                    else:
                        committed = True
                    duplicate = await repository.by_hash(stored.content_hash)
            except Exception:
                logger.error("upload_outcome_unknown storage_key=%s", stored.key)
                raise StorageRecoveryRequired() from error
            if committed:
                raise StorageRecoveryRequired() from error
            try:
                await asyncio.to_thread(self.storage.delete, stored.key)
            except Exception:
                logger.error("upload_cleanup_failed storage_key=%s", stored.key)
                raise StorageRecoveryRequired() from error
            if isinstance(error, IntegrityError) and duplicate:
                raise DuplicateDocument(
                    duplicate.id, in_trash=duplicate.deleted_at is not None
                ) from error
            raise

    async def open_original(self, context: WorkspaceContext, document_id):
        return (await self._open(context, document_id, searchable=False))[1]

    async def open_original_file(
        self, context: WorkspaceContext, document_id
    ) -> tuple["StoredDocumentFile", BinaryIO]:
        """Return validated download metadata with the stream; the caller must close it."""
        return await self._open(context, document_id, searchable=False)

    async def open_jpeg_preview(self, context: WorkspaceContext, document_id) -> bytes:
        """The first page of a TIFF as JPEG, for browsers that cannot show TIFF. The stored
        original is untouched; other media types have no preview (Conflict)."""
        original, stream = await self._open(context, document_id, searchable=False)
        try:
            if original.media_type != "image/tiff":
                raise Conflict()
            data = await asyncio.to_thread(stream.read, MAX_UPLOAD_BYTES + 1)
        finally:
            await asyncio.to_thread(stream.close)
        return await asyncio.to_thread(tiff_to_jpeg, data)

    async def open_searchable_pdf(self, context: WorkspaceContext, document_id):
        return (await self._open(context, document_id, searchable=True))[1]

    async def open_searchable(self, context: WorkspaceContext, document_id):
        """Like open_original_file, for the generated PDF; ArtifactUnavailable if missing."""
        try:
            return await self._open(context, document_id, searchable=True)
        except Conflict:
            raise ArtifactUnavailable() from None

    async def _open(self, context, document_id, *, searchable):
        async with self.sessions() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            document = await DocumentRepository(session, context).get(document_id)
            key = (
                document.searchable_pdf_storage_key if searchable else document.original_storage_key
            )
            if not key:
                raise Conflict()
            metadata = StoredDocumentFile(
                filename=document.original_filename,
                media_type="application/pdf" if searchable else document.media_type,
                size_bytes=None if searchable else document.size_bytes,
            )
        # Caller owns the stream; cancellation before delivery must close it here.
        task = asyncio.create_task(asyncio.to_thread(self.storage.open, key))
        cancelled = False
        while True:
            try:
                stream = await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
                cancelled = True
            except Exception:
                if cancelled:
                    raise asyncio.CancelledError() from None
                raise
        if cancelled:
            stream.close()
            raise asyncio.CancelledError()
        return metadata, stream
