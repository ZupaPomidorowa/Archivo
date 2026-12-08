"""Public demo mode: a limit on temporary accounts, and their deletion with their files."""

import asyncio

import pytest
from api_helpers import processed_document, sign_up
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.models import User
from app.services.account import AccountService
from app.services.auth import AuthService
from app.services.exceptions import Conflict, RegistrationClosed

pytestmark = pytest.mark.postgres
API = "/api/v1"
PASSWORD = "a long api test password"
ONE_HOUR = 3600


def register(client, email):
    token = client.get(f"{API}/auth/csrf").json()["csrf_token"]
    return client.post(
        f"{API}/auth/register",
        json={"email": email, "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )


def stored_files(settings):
    return [path for path in settings.storage_path.rglob("*") if path.is_file()]


def make_old(pg_engine, email, hours=2):
    with pg_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE users SET created_at = now() - make_interval(hours => :h) WHERE email = :e"
            ),
            {"h": hours, "e": email},
        )


def test_registration_stops_at_the_limit_and_resumes_when_accounts_expire(
    make_app, settings, pg_engine
):
    settings.temporary_account_limit = 2
    settings.temporary_account_lifetime_seconds = ONE_HOUR
    with TestClient(make_app()) as client:
        assert register(client, "one@example.com").status_code == 201
        assert register(client, "two@example.com").status_code == 201
        full = register(client, "three@example.com")
        assert full.status_code == 503
        assert full.json()["error"]["code"] == "registration_closed"

        make_old(pg_engine, "one@example.com")
        accounts = AccountService(client.app.state.session_factory, client.app.state.storage)
        assert (
            client.portal.call(
                lambda: accounts.purge_expired_temporary(
                    max_age_seconds=ONE_HOUR, permanent_emails=[]
                )
            )
            == 1
        )
        assert register(client, "three@example.com").status_code == 201


def test_no_limit_by_default(make_app):
    with TestClient(make_app()) as client:
        for number in range(5):
            assert register(client, f"user{number}@example.com").status_code == 201


def test_expired_account_is_deleted_with_its_documents_and_files(make_app, settings, pg_engine):
    settings.temporary_account_limit = 20
    settings.temporary_account_lifetime_seconds = ONE_HOUR
    with TestClient(make_app()) as client:
        headers = sign_up(client, "guest@example.com")
        processed_document(client, headers, marker="guest")
        assert stored_files(settings)

        accounts = AccountService(client.app.state.session_factory, client.app.state.storage)

        def purge():
            return client.portal.call(
                lambda: accounts.purge_expired_temporary(
                    max_age_seconds=ONE_HOUR, permanent_emails=settings.permanent_emails
                )
            )

        assert purge() == 0  # Too young: nothing happens.
        assert stored_files(settings)

        make_old(pg_engine, "guest@example.com")
        assert purge() == 1
        assert not stored_files(settings)
        with pg_engine.connect() as connection:
            assert connection.scalar(text("SELECT count(*) FROM users")) == 0
            assert connection.scalar(text("SELECT count(*) FROM documents")) == 0
            assert connection.scalar(text("SELECT count(*) FROM workspaces")) == 0


def test_permanent_accounts_are_not_counted_and_never_deleted(make_app, settings, pg_engine):
    settings.permanent_emails = ["test1@example.com", "test2@example.com"]
    settings.temporary_account_limit = 1
    settings.temporary_account_lifetime_seconds = ONE_HOUR
    with TestClient(make_app()) as client:
        auth = client.app.state.auth
        for email in settings.permanent_emails:
            client.portal.call(lambda email=email: auth.register(email, PASSWORD, permanent=True))
        assert register(client, "guest@example.com").status_code == 201
        assert register(client, "other@example.com").status_code == 503  # The limit counts 1.

        # The public form cannot claim a reserved address, and cannot tell it from a taken one.
        assert register(client, "Test1@Example.com").status_code == 409

        for email in (*settings.permanent_emails, "guest@example.com"):
            make_old(pg_engine, email, hours=48)
        accounts = AccountService(client.app.state.session_factory, client.app.state.storage)
        deleted = client.portal.call(
            lambda: accounts.purge_expired_temporary(
                max_age_seconds=ONE_HOUR, permanent_emails=settings.permanent_emails
            )
        )
        assert deleted == 1
        with pg_engine.connect() as connection:
            emails = set(connection.scalars(text("SELECT email FROM users")))
        assert emails == set(settings.permanent_emails)


def test_permanent_registration_needs_a_listed_email(make_app, settings):
    settings.permanent_emails = ["test1@example.com"]
    with TestClient(make_app()) as client:
        auth = client.app.state.auth
        with pytest.raises(Conflict):
            client.portal.call(
                lambda: auth.register("stranger@example.com", PASSWORD, permanent=True)
            )


@pytest.mark.anyio
async def test_simultaneous_registrations_cannot_exceed_the_limit(sessions, settings):
    settings.temporary_account_limit = 3
    service = AuthService(sessions, settings, None)
    results = await asyncio.gather(
        *(service.register(f"user{number}@example.com", PASSWORD) for number in range(10)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, RegistrationClosed) for result in results) == 7
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 3


def test_info_tells_the_frontend_about_the_demo(make_app, settings):
    with TestClient(make_app()) as client:
        assert client.get(f"{API}/info").json()["demo"] is None
    settings.temporary_account_limit = 20
    settings.temporary_account_lifetime_seconds = ONE_HOUR
    with TestClient(make_app()) as client:
        assert client.get(f"{API}/info").json()["demo"] == {
            "max_accounts": 20,
            "account_lifetime_seconds": ONE_HOUR,
        }
