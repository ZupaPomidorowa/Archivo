"""The signed-in user's own account: profile, password change, and account deletion."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete, func, select, update

from app.models import AuthSession, Document, User, Workspace
from app.repositories.accounts import UserRepository
from app.repositories.auth import AuthRepository
from app.schemas.users import UserRead
from app.services.auth import check_password, password_hasher
from app.services.exceptions import IncorrectPassword

logger = logging.getLogger("ocr.account")


class AccountService:
    def __init__(self, sessions, storage):
        self.sessions, self.storage = sessions, storage

    async def update_profile(self, principal, changes) -> UserRead:
        async with self.sessions.begin() as session:
            user = await UserRepository(session).get(principal.user.id, lock=True)
            if "display_name" in changes.model_fields_set:
                user.display_name = changes.display_name
            await session.flush()
            await session.refresh(user)
            return UserRead.model_validate(user)

    async def _verify(self, user, password):
        valid, _ = await asyncio.to_thread(check_password, password, user.password_hash)
        if not valid:
            raise IncorrectPassword()

    async def change_password(self, principal, current, new):
        """Replace the password; keep this session, revoke all others and pending reset links."""
        hashed = await asyncio.to_thread(password_hasher.hash, new)
        async with self.sessions.begin() as session:
            # The user lock serializes this with login and reset confirmation.
            user = await UserRepository(session).get(principal.user.id, lock=True)
            await self._verify(user, current)
            user.password_hash = hashed
            await AuthRepository(session).consume_resets(user.id)
            await session.execute(
                update(AuthSession)
                .where(
                    AuthSession.user_id == user.id,
                    AuthSession.id != principal.session_id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=func.clock_timestamp())
            )

    async def delete_account(self, principal, password) -> int:
        """Delete the user, their personal workspace and everything in it, then the files.

        Rows go first in one transaction (workspace deletion cascades to documents, pages, jobs,
        folders, tags, conversations, and memberships; the user cascades to sessions and reset
        tokens). Files are removed after the commit, so a failure leaves only unreferenced files.
        Returns the number of documents deleted.
        """
        async with self.sessions.begin() as session:
            user = await UserRepository(session).get(principal.user.id, lock=True)
            await self._verify(user, password)
            files = await self._remove_rows(session, user.id)
        await self._delete_files(files)
        logger.info("account_deleted documents=%s", len(files))
        return len(files)

    async def purge_expired_temporary(self, *, max_age_seconds, permanent_emails, batch=50) -> int:
        """Delete temporary accounts older than `max_age_seconds`, with their files.

        Accounts on the permanent list are skipped. Rows are claimed with SKIP LOCKED, so several
        workers or a scheduled command can run this at the same time. Returns the accounts deleted.
        """
        deleted = documents = 0
        while True:
            async with self.sessions.begin() as session:
                query = (
                    select(User.id)
                    .where(User.created_at < func.now() - timedelta(seconds=max_age_seconds))
                    .order_by(User.created_at)
                    .limit(batch)
                    .with_for_update(skip_locked=True)
                )
                if permanent_emails:
                    query = query.where(func.lower(User.email).not_in(permanent_emails))
                user_ids = (await session.scalars(query)).all()
                files = []
                for user_id in user_ids:
                    files += await self._remove_rows(session, user_id)
            await self._delete_files(files)
            deleted += len(user_ids)
            documents += len(files)
            if len(user_ids) < batch:
                if deleted:
                    logger.info(
                        "temporary_accounts_deleted accounts=%s documents=%s", deleted, documents
                    )
                return deleted

    async def _remove_rows(self, session, user_id) -> list:
        """Delete one user and their personal workspaces; return the stored files to remove."""
        workspace_ids = (
            await session.scalars(
                select(Workspace.id).where(Workspace.personal_owner_id == user_id)
            )
        ).all()
        files = (
            await session.execute(
                select(Document.original_storage_key, Document.searchable_pdf_storage_key)
                .where(Document.workspace_id.in_(workspace_ids))
                .with_for_update()
            )
        ).all()
        await session.execute(delete(Workspace).where(Workspace.id.in_(workspace_ids)))
        await session.execute(delete(User).where(User.id == user_id))
        return files

    async def _delete_files(self, files) -> None:
        for keys in files:
            for key in keys:
                if not key:
                    continue
                try:
                    await asyncio.to_thread(self.storage.delete, key)
                except Exception:
                    logger.error("account_file_cleanup_failed storage_key=%s", key)
