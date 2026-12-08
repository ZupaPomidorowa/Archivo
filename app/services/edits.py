"""User changes to documents: metadata, organization, page corrections, trash and restore."""

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import Document
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import (
    DocumentRepository,
    FolderRepository,
    PageRepository,
    TagRepository,
)
from app.schemas.documents import DocumentUpdate
from app.schemas.pages import PageCorrection, PageRead
from app.services.archive_reads import ArchiveReadService
from app.services.exceptions import (
    InvalidReference,
    NotFound,
    RestoreConflict,
    RestoreWindowExpired,
)

# Must match the database's trash_window constraint (720 hours = 30 days, independent of DST).
RESTORE_WINDOW = text("interval '720 hours'")


class DocumentEditService:
    def __init__(self, sessions, context):
        self.sessions, self.context = sessions, context

    async def _check_references(self, session, changes: DocumentUpdate):
        # Report a foreign or deleted folder/tag as a field error rather than a missing document.
        if "folder_id" in changes.model_fields_set and changes.folder_id is not None:
            try:
                await FolderRepository(session, self.context).get(changes.folder_id)
            except NotFound:
                raise InvalidReference("folder_id") from None
        if "tag_ids" in changes.model_fields_set:
            for tag_id in set(changes.tag_ids):
                try:
                    await TagRepository(session, self.context).get(tag_id)
                except NotFound:
                    raise InvalidReference("tag_ids") from None

    async def update(self, document_id, changes: DocumentUpdate):
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(
                self.context.user_id, self.context.workspace_id
            )
            await self._check_references(session, changes)
            await DocumentRepository(session, self.context).update(document_id, changes)
            return await ArchiveReadService(session, self.context).document(document_id)

    async def correct_page(self, document_id, page_number, body: PageCorrection) -> PageRead:
        """Save a correction if the client saw the latest revision; OCR text is kept unchanged.

        Locks the document before the page, the same order the worker uses, so a correction and
        a reprocessing result cannot interleave. The generated search vector updates in the
        same transaction, and the incremented revision invalidates revision-keyed AI caches.
        """
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(
                self.context.user_id, self.context.workspace_id
            )
            await DocumentRepository(session, self.context).get(document_id, lock=True)
            page = await PageRepository(session, self.context).correct(
                document_id, page_number, text=body.corrected_text, revision=body.expected_revision
            )
            await session.refresh(page)
            return PageRead.model_validate(page)

    async def trash(self, document_id):
        """Move to trash; repeating the call for a trashed document changes nothing."""
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(
                self.context.user_id, self.context.workspace_id
            )
            document = await DocumentRepository(session, self.context).get(
                document_id, include_trash=True, lock=True
            )
            if document.deleted_at is not None:
                return
            # One statement and the transaction clock give exactly the constraint's interval.
            await session.execute(
                update(Document)
                .where(
                    Document.workspace_id == self.context.workspace_id,
                    Document.id == document_id,
                )
                .values(deleted_at=func.now(), restore_until=func.now() + RESTORE_WINDOW)
                .execution_options(synchronize_session=False)
            )

    async def restore(self, document_id):
        """Restore while now < restore_until (database clock); afterwards the window is closed."""
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(
                self.context.user_id, self.context.workspace_id
            )
            document = await DocumentRepository(session, self.context).get(
                document_id, include_trash=True, lock=True
            )
            if document.deleted_at is not None:
                open_window = await session.scalar(select(func.now() < document.restore_until))
                if not open_window:
                    raise RestoreWindowExpired()
                if await DocumentRepository(session, self.context).by_hash(document.content_hash):
                    raise RestoreConflict()
                document.deleted_at = None
                document.restore_until = None
                try:
                    await session.flush()
                except IntegrityError as error:  # An upload of the same bytes won the race.
                    raise RestoreConflict() from error
            return await ArchiveReadService(session, self.context).document(document_id)
