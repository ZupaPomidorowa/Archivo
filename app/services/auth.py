import asyncio
import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pwdlib import PasswordHash
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.repositories.accounts import UserRepository, WorkspaceRepository
from app.repositories.auth import AuthRepository
from app.schemas.users import UserRead
from app.services.exceptions import (
    Conflict,
    InvalidCredentials,
    InvalidResetToken,
    RegistrationClosed,
)

logger = logging.getLogger("ocr.auth")
password_hasher = PasswordHash.recommended()
# Held for the length of a registration transaction, so two sign-ups cannot both take the last slot.
REGISTRATION_LOCK = 7_204_001
# Generated lazily once, in a worker thread, so absent users incur a real Argon2 check.
_dummy_hash: str | None = None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_password(password, hashed):
    global _dummy_hash
    if hashed is None:
        if _dummy_hash is None:
            _dummy_hash = password_hasher.hash(secrets.token_urlsafe(32))
        hashed = _dummy_hash
    return password_hasher.verify_and_update(password, hashed)


@dataclass(frozen=True)
class Principal:
    user: UserRead
    session_id: UUID


class AuthService:
    def __init__(self, sessions, settings, mailer):
        self.sessions, self.settings, self.mailer = sessions, settings, mailer

    async def register(self, email, password, *, permanent=False):
        """Create an account and its personal workspace.

        Emails on the permanent list (`OCR_PERMANENT_EMAILS`) cannot be registered here, only with
        `permanent=True` (the `create-account` command); otherwise anyone could claim them. Other
        accounts are temporary and are refused once `OCR_TEMPORARY_ACCOUNT_LIMIT` exist.
        """
        reserved = self.settings.permanent_emails
        is_permanent = email.strip().lower() in reserved
        if is_permanent != permanent:
            raise Conflict()  # Looks the same as an address that is already taken.
        hashed = await asyncio.to_thread(password_hasher.hash, password)
        try:
            async with self.sessions.begin() as session:
                limit = self.settings.temporary_account_limit
                if limit and not is_permanent:
                    await session.execute(select(func.pg_advisory_xact_lock(REGISTRATION_LOCK)))
                    if await UserRepository(session).count_temporary(reserved) >= limit:
                        raise RegistrationClosed()
                user = await UserRepository(session).create(email, hashed)
                await WorkspaceRepository(session).create_personal(user.id)
                result = UserRead.model_validate(user)
            return result
        except IntegrityError as error:
            if (
                getattr(getattr(error.orig, "diag", None), "constraint_name", None)
                == "uq_users_email_ci"
            ):
                raise Conflict() from error
            raise

    async def login(self, email, password, previous_token=None):
        async with self.sessions.begin() as session:
            # The same user lock serializes login with reset confirmation.
            user = await UserRepository(session).by_email(email, lock=True)
            valid, replacement = await asyncio.to_thread(
                check_password, password, user.password_hash if user else None
            )
            if not valid or user is None or not user.is_active:
                raise InvalidCredentials()
            if replacement:
                user.password_hash = replacement
            repo = AuthRepository(session)
            if previous_token:
                previous = await repo.resolve(hash_token(previous_token))
                if previous:
                    await repo.revoke(previous[1].id, previous[0].id)
            raw = secrets.token_urlsafe(32)
            expires = datetime.now(UTC) + timedelta(seconds=self.settings.session_lifetime_seconds)
            await repo.create_session(user.id, hash_token(raw), expires)
            result = UserRead.model_validate(user)
        return result, raw, expires

    async def resolve(self, token):
        if not token or len(token) > 128:
            return None
        async with self.sessions() as session:
            row = await AuthRepository(session).resolve(hash_token(token))
            return Principal(UserRead.model_validate(row[0]), row[1].id) if row else None

    async def logout(self, principal):
        async with self.sessions.begin() as session:
            await AuthRepository(session).revoke(principal.session_id, principal.user.id)

    async def request_reset(self, email):
        """Run after the generic HTTP response, without exposing account lookup/delivery timing."""
        try:
            raw = secrets.token_urlsafe(32)
            async with self.sessions.begin() as session:
                user = await UserRepository(session).by_email(email, lock=True)
                if user is None or not user.is_active:
                    return
                await AuthRepository(session).create_reset(
                    user.id,
                    hash_token(raw),
                    datetime.now(UTC) + timedelta(seconds=self.settings.reset_lifetime_seconds),
                )
                recipient = user.email
            await asyncio.to_thread(self.mailer.send_reset, recipient, raw)
        except Exception:
            logger.error("password_reset_delivery_failed")

    async def confirm_reset(self, token, password):
        hashed = await asyncio.to_thread(password_hasher.hash, password)
        async with self.sessions.begin() as session:
            repo = AuthRepository(session)
            user_id = await repo.reset_candidate(hash_token(token))
            if user_id is None:
                raise InvalidResetToken()
            user = await UserRepository(session).get(user_id, lock=True)
            record = await repo.valid_reset(hash_token(token))
            if record is None or not user.is_active:
                raise InvalidResetToken()
            user.password_hash = hashed
            await repo.consume_resets(user.id)
            await repo.revoke_all(user.id)
