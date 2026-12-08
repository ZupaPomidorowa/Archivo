"""Folder trees and flat tags, with workspace-scoped, case-insensitive names."""

from sqlalchemy.exc import IntegrityError

from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, FolderRepository, TagRepository
from app.schemas.common import PaginatedResponse
from app.schemas.folders import FolderRead, FolderTrashed
from app.schemas.tags import TagRead
from app.services.edits import RESTORE_WINDOW
from app.services.exceptions import Conflict, InvalidFolderMove, InvalidReference, NotFound

UNIQUE_NAME_CONSTRAINTS = {"uq_folders_workspace_parent_name_ci", "uq_tags_workspace_name_ci"}


class NamedResourceService:
    """Shared create/list/rename/delete behaviour; subclasses choose the repository and schema."""

    repository = FolderRepository
    read_model = FolderRead

    def __init__(self, sessions, context):
        self.sessions, self.context = sessions, context

    async def _write(self, operation):
        try:
            async with self.sessions.begin() as session:
                await WorkspaceRepository(session).require_access(
                    self.context.user_id, self.context.workspace_id
                )
                result = await operation(self.repository(session, self.context))
                return self.read_model.model_validate(result) if result is not None else None
        except IntegrityError as error:
            constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
            if constraint in UNIQUE_NAME_CONSTRAINTS:
                raise Conflict() from error
            raise

    async def _decorate(self, session, items):
        """Hook for subclasses to add computed fields to read models."""
        return [self.read_model.model_validate(item) for item in items]

    async def list(self, params):
        async with self.sessions() as session:
            page = await self.repository(session, self.context).list(
                limit=params.limit, offset=params.offset
            )
            return PaginatedResponse[self.read_model](
                items=await self._decorate(session, page.items),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    async def create(self, name):
        return await self._write(lambda repository: repository.create(name))

    async def rename(self, identifier, name):
        return await self._write(lambda repository: repository.rename(identifier, name))

    async def delete(self, identifier):
        # Folder: documents stay and lose their folder. Tag: assignments go, documents stay.
        # Both rules are enforced by the foreign keys' ON DELETE actions.
        await self._write(lambda repository: repository.delete(identifier))


class FolderService(NamedResourceService):
    repository = FolderRepository
    read_model = FolderRead

    async def _decorate(self, session, items):
        repository = FolderRepository(session, self.context)
        ids = [item.id for item in items]
        stats = await repository.stats(ids)
        children = await repository.child_counts(ids)
        result = []
        for item in items:
            count, latest = stats.get(item.id, (0, None))
            read = FolderRead.model_validate(item)
            result.append(
                read.model_copy(
                    update={
                        "document_count": count,
                        "last_added_at": latest,
                        "folder_count": children.get(item.id, 0),
                    }
                )
            )
        return result

    @staticmethod
    async def _require_parent(repository, parent_id):
        try:
            await repository.get(parent_id)
        except NotFound:
            raise InvalidReference("parent_id") from None

    async def create(self, name, color="olive", parent_id=None):
        async def operation(repository):
            if parent_id is not None:
                await self._require_parent(repository, parent_id)
            return await repository.create(name, color, parent_id)

        folder = await self._write(operation)
        async with self.sessions() as session:
            return (await self._decorate(session, [folder]))[0]

    async def update(self, identifier, changes):
        moving = "parent_id" in changes.model_fields_set

        async def operation(repository):
            if moving:
                await repository.lock_tree()
                await repository.get(identifier)  # 404 for a missing or foreign folder first
                if changes.parent_id is not None:
                    await self._require_parent(repository, changes.parent_id)
                    # The new parent must not be the folder itself or inside it.
                    if changes.parent_id in await repository.subtree_ids(identifier):
                        raise InvalidFolderMove()
            return await repository.update(
                identifier,
                name=changes.name,
                color=changes.color,
                parent=moving,
                parent_id=changes.parent_id,
            )

        folder = await self._write(operation)
        async with self.sessions() as session:
            return (await self._decorate(session, [folder]))[0]

    async def trash(self, identifier) -> FolderTrashed:
        """Trash every document in the folder and its subfolders, then remove those folders.

        Documents stay restorable for 30 days and come back at the top level, because their
        folders no longer exist.
        """
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(
                self.context.user_id, self.context.workspace_id
            )
            repository = FolderRepository(session, self.context)
            await repository.lock_tree()
            await repository.get(identifier)
            folder_ids = await repository.subtree_ids(identifier)
            documents_trashed = await DocumentRepository(session, self.context).trash_in_folders(
                folder_ids, restore_window=RESTORE_WINDOW
            )
            await repository.delete(identifier)  # Subfolders go with it (ON DELETE CASCADE).
            return FolderTrashed(
                documents_trashed=documents_trashed, folders_removed=len(folder_ids)
            )

    async def document_types(self):
        async with self.sessions() as session:
            return await FolderRepository(session, self.context).document_types()


class TagService(NamedResourceService):
    repository = TagRepository
    read_model = TagRead
