"""Permanent deletion: expired trash, explicit "delete forever", and cancelled uploads."""

import asyncio
import logging

from sqlalchemy import delete, func, select

from app.models import Document
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, JobRepository
from app.services.exceptions import NotFound, NotInTrash
from app.services.tasks import finish_before_cancel

logger = logging.getLogger("ocr.trash")


class TrashPurgeService:
    """Delete database rows first, then files.

    Rows go in one transaction, cascading to pages, jobs, tag links, and citations. Files are
    removed only after the commit: a failed file deletion leaves an unreferenced file (logged
    by key for cleanup), never a document whose original is missing. Rows are locked with SKIP
    LOCKED, so concurrent sweeps and a worker holding the document lock do not block each other.
    """

    def __init__(self, sessions, storage):
        self.sessions, self.storage = sessions, storage

    async def cancel_job(self, context, job_id) -> None:
        """Permanently remove an upload, even if its worker finished during cancellation."""
        await finish_before_cancel(self._cancel_job(context, job_id))

    async def _cancel_job(self, context, job_id):
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            jobs = JobRepository(session, context)
            candidate = await jobs.get(job_id)
            documents = DocumentRepository(session, context)
            # Match the worker's lock order. Deleting the document cascades to its jobs;
            # the worker then loses its lease and cannot publish any late results.
            await documents.get(candidate.document_id, lock=True)
            await jobs.get(job_id, lock=True)
            document = await documents.delete(candidate.document_id)
        await self._delete_files([document])

    async def purge_expired(self, *, limit=100) -> int:
        """Remove documents whose restore window has ended (database clock). Returns the count."""
        async with self.sessions.begin() as session:
            rows = (
                await session.execute(
                    select(
                        Document.id,
                        Document.original_storage_key,
                        Document.searchable_pdf_storage_key,
                    )
                    .where(Document.deleted_at.is_not(None), Document.restore_until <= func.now())
                    .order_by(Document.restore_until)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if rows:
                await session.execute(delete(Document).where(Document.id.in_([r.id for r in rows])))
        await self._delete_files(rows)
        if rows:
            logger.info("trash_purged count=%s", len(rows))
        return len(rows)

    async def purge_all_expired(self, *, batch=100) -> int:
        total = 0
        while count := await self.purge_expired(limit=batch):
            total += count
            if count < batch:
                break
        return total

    async def delete_forever(self, context, document_id=None) -> int:
        """Delete one trashed document, or the whole trash when document_id is None."""
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            query = select(
                Document.id,
                Document.deleted_at,
                Document.original_storage_key,
                Document.searchable_pdf_storage_key,
            ).where(Document.workspace_id == context.workspace_id)
            if document_id is None:
                query = query.where(Document.deleted_at.is_not(None))
            else:
                query = query.where(Document.id == document_id)
            rows = (await session.execute(query.with_for_update())).all()
            if document_id is not None:
                if not rows:
                    raise NotFound()
                if rows[0].deleted_at is None:
                    raise NotInTrash()
            if rows:
                await session.execute(
                    delete(Document).where(
                        Document.workspace_id == context.workspace_id,
                        Document.id.in_([row.id for row in rows]),
                    )
                )
        await self._delete_files(rows)
        return len(rows)

    async def _delete_files(self, rows):
        for row in rows:
            for key in (row.original_storage_key, row.searchable_pdf_storage_key):
                if not key:
                    continue
                try:
                    await asyncio.to_thread(self.storage.delete, key)
                except Exception:
                    logger.error("trash_file_cleanup_failed storage_key=%s", key)


async def purge_periodically(service: TrashPurgeService, interval: float):
    """In-process schedule for single-server installs; errors are logged and retried later."""
    while True:
        try:
            await service.purge_all_expired()
        except Exception as error:
            # Exception text can include SQL details; log only the type, like other services.
            logger.error("trash_purge_failed error_type=%s", type(error).__name__)
        await asyncio.sleep(interval)
