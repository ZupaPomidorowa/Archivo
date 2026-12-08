import hashlib
import hmac
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete
from sqlalchemy.dialects.postgresql import insert

from app.models import RateLimitBucket


class Throttled(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after


class AuthThrottle:
    """Atomic PostgreSQL buckets shared by all API processes; no raw email/IP storage."""

    def __init__(self, sessions, secret: str):
        self.sessions = sessions
        self.secret = secret.encode()

    async def check(self, action: str, ip: str, identity: str):
        limits = {
            "login": (30, 10),
            "reset": (20, 5),
            "register": (10, 5),
            "confirm": (30, 10),
            # Password checks for account changes by a signed-in user (identity = user ID).
            "account": (30, 10),
        }
        now = datetime.now(UTC)
        expires = now + timedelta(minutes=15)
        blocked = False
        async with self.sessions.begin() as session:
            await session.execute(delete(RateLimitBucket).where(RateLimitBucket.expires_at <= now))
            for kind, value, limit in (
                ("ip", ip, limits[action][0]),
                ("identity", identity.lower().strip(), limits[action][1]),
            ):
                key = hmac.new(
                    self.secret, f"{action}:{kind}:{value}".encode(), hashlib.sha256
                ).hexdigest()
                expired = RateLimitBucket.expires_at <= now
                query = (
                    insert(RateLimitBucket)
                    .values(key=key, attempts=1, expires_at=expires)
                    .on_conflict_do_update(
                        index_elements=[RateLimitBucket.key],
                        set_={
                            "attempts": case((expired, 1), else_=RateLimitBucket.attempts + 1),
                            "expires_at": case(
                                (expired, expires), else_=RateLimitBucket.expires_at
                            ),
                        },
                    )
                    .returning(RateLimitBucket.attempts)
                )
                blocked |= (await session.scalar(query)) > limit
        if blocked:
            raise Throttled(900)
