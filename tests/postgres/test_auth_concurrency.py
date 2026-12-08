import asyncio

import pytest
from sqlalchemy import func, select

from app.models import User, Workspace, WorkspaceMembership
from app.services.auth import AuthService
from app.services.exceptions import Conflict, InvalidCredentials, InvalidResetToken

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]


class Mailbox:
    def send_reset(self, email, token):
        self.token = token


async def test_concurrent_registration_creates_one_complete_account(sessions, settings):
    service = AuthService(sessions, settings, Mailbox())
    results = await asyncio.gather(
        *(service.register("same@example.com", "a long password") for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, Conflict) for result in results) == 1
    async with sessions() as session:
        for model in (User, Workspace, WorkspaceMembership):
            assert await session.scalar(select(func.count()).select_from(model)) == 1


async def test_concurrent_reset_confirmation_consumes_token_once(sessions, settings):
    mailbox = Mailbox()
    service = AuthService(sessions, settings, mailbox)
    await service.register("same@example.com", "original password")
    _, raw, _ = await service.login("same@example.com", "original password")
    await service.request_reset("same@example.com")
    results = await asyncio.gather(
        *(service.confirm_reset(mailbox.token, "new long password") for _ in range(2)),
        return_exceptions=True,
    )
    assert results.count(None) == 1
    assert sum(isinstance(result, InvalidResetToken) for result in results) == 1
    assert await service.resolve(raw) is None
    with pytest.raises(InvalidCredentials):
        await service.login("same@example.com", "original password")
    assert (await service.login("same@example.com", "new long password"))[
        0
    ].email == "same@example.com"
