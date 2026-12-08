from sqlalchemy import func, select, update

from app.models import AuthSession, PasswordResetToken, User


class AuthRepository:
    def __init__(self, session):
        self.session = session

    async def create_session(self, user_id, token_hash, expires_at):
        record = AuthSession(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
        self.session.add(record)
        await self.session.flush()
        return record

    async def resolve(self, token_hash):
        return (
            await self.session.execute(
                select(User, AuthSession)
                .join(AuthSession, User.id == AuthSession.user_id)
                .where(
                    AuthSession.token_hash == token_hash,
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > func.clock_timestamp(),
                    User.is_active.is_(True),
                )
            )
        ).one_or_none()

    async def revoke(self, session_id, user_id):
        await self.session.execute(
            update(AuthSession)
            .where(
                AuthSession.id == session_id,
                AuthSession.user_id == user_id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=func.clock_timestamp())
        )

    async def revoke_all(self, user_id):
        await self.session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=func.clock_timestamp())
        )

    async def create_reset(self, user_id, token_hash, expires_at):
        self.session.add(
            PasswordResetToken(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
        )
        await self.session.flush()

    async def reset_candidate(self, token_hash):
        return await self.session.scalar(
            select(PasswordResetToken.user_id).where(PasswordResetToken.token_hash == token_hash)
        )

    async def valid_reset(self, token_hash):
        return await self.session.scalar(
            select(PasswordResetToken)
            .where(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.consumed_at.is_(None),
                PasswordResetToken.expires_at > func.clock_timestamp(),
            )
            .with_for_update()
        )

    async def consume_resets(self, user_id):
        await self.session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.consumed_at.is_(None))
            .values(consumed_at=func.clock_timestamp())
        )
