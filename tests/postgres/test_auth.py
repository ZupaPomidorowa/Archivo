import re
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_csrf, require_workspace
from app.core.context import WorkspaceContext
from app.core.database import get_session
from app.main import create_app
from app.models import (
    AuthSession,
    PasswordResetToken,
    RateLimitBucket,
    User,
    Workspace,
    WorkspaceMembership,
)
from app.repositories.archive import DocumentRepository
from app.services.auth import hash_token

pytestmark = pytest.mark.postgres
PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a different secure password"


@pytest.fixture
def auth_app(settings, async_engine_factory, monkeypatch, tmp_path):
    settings.mail_sink_path = tmp_path / "mail"
    settings.public_base_url = "http://testserver"
    monkeypatch.setattr("app.main.create_database_engine", lambda _: async_engine_factory())
    app = create_app(settings)

    @app.get("/api/v1/_test/context")
    async def context(ctx: Annotated[WorkspaceContext, Depends(require_workspace)]):
        return {"user_id": ctx.user_id, "workspace_id": ctx.workspace_id}

    @app.get("/api/v1/_test/documents/{document_id}")
    async def document(
        document_id: UUID,
        ctx: Annotated[WorkspaceContext, Depends(require_workspace)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ):
        doc = await DocumentRepository(session, ctx).get(document_id)
        return {"id": doc.id}

    @app.post("/api/v1/_test/write", dependencies=[Depends(require_csrf)])
    async def write(ctx: Annotated[WorkspaceContext, Depends(require_workspace)]):
        return {"workspace_id": ctx.workspace_id}

    return app


@pytest.fixture
def auth_client(auth_app):
    with TestClient(auth_app) as client:
        yield client


def csrf(client):
    response = client.get("/api/v1/auth/csrf")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def register(client, email="alice@example.com"):
    response = client.post(
        "/api/v1/auth/register", json={"email": email, "password": PASSWORD}, headers=csrf(client)
    )
    assert response.status_code == 201, response.text
    return response.json()


def login(client, email="alice@example.com", password=PASSWORD):
    return client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}, headers=csrf(client)
    )


def reset_token(client, settings, email="alice@example.com"):
    response = client.post(
        "/api/v1/auth/password-reset", json={"email": email}, headers=csrf(client)
    )
    assert response.status_code == 202
    messages = sorted(settings.mail_sink_path.glob("*.eml"), key=lambda p: p.stat().st_mtime_ns)
    return re.search(r"Reset token: ([\w-]+)", messages[-1].read_text()).group(1)


def test_register_login_workspace_logout_and_secret_redaction(auth_client, pg_engine):
    client = auth_client
    user = register(client, "Alice@example.com")
    with pg_engine.connect() as connection:
        row = connection.execute(select(User.__table__)).one()
        assert row.email == "alice@example.com"
        assert row.password_hash.startswith("$argon2id$")
        assert PASSWORD not in row.password_hash
        assert connection.scalar(select(func.count()).select_from(Workspace)) == 1
        assert connection.scalar(select(WorkspaceMembership.role)) == "owner"
    assert login(client).status_code == 200
    raw = client.cookies["ocr_session"]
    with pg_engine.connect() as connection:
        assert connection.scalar(select(AuthSession.token_hash)) == hash_token(raw)
    me = client.get("/api/v1/auth/me")
    assert me.json() == user
    assert "password" not in me.text
    workspaces = client.get("/api/v1/workspaces").json()
    assert workspaces["total"] == 1
    workspace_id = workspaces["items"][0]["id"]
    selected = {"X-Workspace-ID": workspace_id}
    assert client.get("/api/v1/_test/context", headers=selected).json()["user_id"] == user["id"]
    assert client.get("/api/v1/_test/context").status_code == 422
    assert (
        client.post("/api/v1/_test/write", headers={**selected, **csrf(client)}).status_code == 200
    )
    assert client.post("/api/v1/auth/logout", headers=csrf(client)).status_code == 204
    assert "ocr_session" not in client.cookies
    client.cookies.set("ocr_session", raw)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_duplicate_registration_rolls_back_and_login_is_generic(auth_client, pg_engine):
    register(auth_client)
    response = auth_client.post(
        "/api/v1/auth/register",
        headers=csrf(auth_client),
        json={"email": "ALICE@example.com", "password": PASSWORD},
    )
    assert response.status_code == 409
    with pg_engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(User)) == 1
        assert connection.scalar(select(func.count()).select_from(Workspace)) == 1
    wrong = login(auth_client, password="wrong")
    missing = login(auth_client, email="unknown@example.com", password="wrong")
    assert wrong.status_code == missing.status_code == 401
    assert wrong.json()["error"]["message"] == missing.json()["error"]["message"]


def test_csrf_rejects_missing_tampered_cross_origin_and_previous_session_tokens(auth_client):
    body = {"email": "alice@example.com", "password": PASSWORD}
    assert auth_client.post("/api/v1/auth/register", json=body).status_code == 422
    headers = csrf(auth_client)
    assert (
        auth_client.post(
            "/api/v1/auth/register", json=body, headers={"X-CSRF-Token": "forged"}
        ).status_code
        == 403
    )
    assert (
        auth_client.post(
            "/api/v1/auth/register",
            json=body,
            headers={**headers, "Origin": "https://evil.example"},
        ).status_code
        == 403
    )
    assert auth_client.post("/api/v1/auth/register", json=body, headers=headers).status_code == 201
    assert login(auth_client).status_code == 200
    old = csrf(auth_client)
    assert login(auth_client).status_code == 200
    auth_client.cookies.set("ocr_csrf", old["X-CSRF-Token"])
    assert auth_client.post("/api/v1/auth/logout", headers=old).status_code == 403


def test_two_users_cannot_select_foreign_workspace_or_read_foreign_document(
    auth_client, pg_engine, document_values
):
    alice = register(auth_client)
    assert login(auth_client).status_code == 200
    alice_workspace = auth_client.get("/api/v1/workspaces").json()["items"][0]["id"]
    alice_token = auth_client.cookies["ocr_session"]
    register(auth_client, "bob@example.com")
    assert login(auth_client, email="bob@example.com").status_code == 200
    bob_workspace = auth_client.get("/api/v1/workspaces").json()["items"][0]["id"]
    from app.models import Document

    values = document_values(UUID(alice_workspace))
    with pg_engine.begin() as connection:
        connection.execute(Document.__table__.insert().values(values))
    response = auth_client.get("/api/v1/_test/context", headers={"X-Workspace-ID": alice_workspace})
    assert response.status_code == 403
    assert alice["id"] not in response.text
    response = auth_client.get(
        f"/api/v1/_test/documents/{values['id']}", headers={"X-Workspace-ID": bob_workspace}
    )
    assert response.status_code == 404
    # Switching accounts revokes the session cookie previously held by this browser.
    auth_client.cookies.clear()
    auth_client.cookies.set("ocr_session", alice_token)
    assert auth_client.get("/api/v1/auth/me").status_code == 401


def test_password_reset_single_use_invalidates_sessions_and_all_reset_tokens(
    auth_client, settings, pg_engine
):
    register(auth_client)
    assert login(auth_client).status_code == 200
    old_session = auth_client.cookies["ocr_session"]
    first = reset_token(auth_client, settings)
    second = reset_token(auth_client, settings)
    known = auth_client.post(
        "/api/v1/auth/password-reset",
        headers=csrf(auth_client),
        json={"email": "alice@example.com"},
    )
    missing = auth_client.post(
        "/api/v1/auth/password-reset",
        headers=csrf(auth_client),
        json={"email": "nobody@example.com"},
    )
    assert known.json() == missing.json()
    with pg_engine.connect() as connection:
        hashes = connection.scalars(select(PasswordResetToken.token_hash)).all()
        assert hash_token(first) in hashes and first not in hashes
    response = auth_client.post(
        "/api/v1/auth/password-reset/confirm",
        headers=csrf(auth_client),
        json={"token": second, "password": NEW_PASSWORD},
    )
    assert response.status_code == 204
    auth_client.cookies.set("ocr_session", old_session)
    assert auth_client.get("/api/v1/auth/me").status_code == 401
    for token in (first, second):
        assert (
            auth_client.post(
                "/api/v1/auth/password-reset/confirm",
                headers=csrf(auth_client),
                json={"token": token, "password": PASSWORD},
            ).status_code
            == 400
        )
    assert login(auth_client).status_code == 401
    assert login(auth_client, password=NEW_PASSWORD).status_code == 200


def test_expired_sessions_tokens_and_inactive_accounts(auth_client, pg_engine, settings):
    register(auth_client)
    assert login(auth_client).status_code == 200
    token = reset_token(auth_client, settings)
    past = datetime.now(UTC) - timedelta(days=2)
    with pg_engine.begin() as connection:
        connection.execute(
            update(AuthSession).values(created_at=past, expires_at=past + timedelta(hours=1))
        )
        connection.execute(
            update(PasswordResetToken).values(created_at=past, expires_at=past + timedelta(hours=1))
        )
    assert auth_client.get("/api/v1/auth/me").status_code == 401
    assert (
        auth_client.post(
            "/api/v1/auth/password-reset/confirm",
            headers=csrf(auth_client),
            json={"token": token, "password": NEW_PASSWORD},
        ).status_code
        == 400
    )
    assert login(auth_client).status_code == 200
    with pg_engine.begin() as connection:
        connection.execute(update(User).values(is_active=False))
    assert auth_client.get("/api/v1/auth/me").status_code == 401
    assert login(auth_client).status_code == 401


def test_removed_membership_takes_effect_on_next_request(auth_client, pg_engine):
    register(auth_client)
    assert login(auth_client).status_code == 200
    workspace = auth_client.get("/api/v1/workspaces").json()["items"][0]["id"]
    with pg_engine.begin() as connection:
        connection.execute(WorkspaceMembership.__table__.delete())
    assert (
        auth_client.get("/api/v1/_test/context", headers={"X-Workspace-ID": workspace}).status_code
        == 403
    )
    assert auth_client.get("/api/v1/workspaces").json()["items"] == []


def test_throttling_shared_between_apps_and_expiry(auth_client, auth_app, pg_engine):
    for _ in range(5):
        assert login(auth_client, email="unknown@example.com").status_code == 401
    with TestClient(auth_app) as second:
        for _ in range(5):
            assert login(second, email="unknown@example.com").status_code == 401
        blocked = login(second, email="unknown@example.com")
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == "900"
        assert "unknown@example.com" not in blocked.text
    with pg_engine.begin() as connection:
        connection.execute(
            update(RateLimitBucket).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert login(auth_client, email="unknown@example.com").status_code == 401


def test_production_cookies_are_secure_and_mail_sink_is_disabled(
    settings, async_engine_factory, monkeypatch
):
    settings.environment = "production"
    from pydantic import SecretStr

    settings.session_secret = SecretStr("x" * 48)
    settings.public_base_url = "https://testserver"
    monkeypatch.setattr("app.main.create_database_engine", lambda _: async_engine_factory())
    with TestClient(create_app(settings), base_url="https://testserver") as client:
        register(client)
        response = login(client)
        assert response.status_code == 200
        cookie = response.headers.get_list("set-cookie")[0]
        assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
        assert (
            client.post(
                "/api/v1/auth/password-reset",
                headers=csrf(client),
                json={"email": "alice@example.com"},
            ).status_code
            == 503
        )
