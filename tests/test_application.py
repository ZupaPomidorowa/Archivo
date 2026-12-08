import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.main import create_app


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/health", "application/json"),
        ("/api/v1/info", "application/json"),
        ("/docs", "text/html"),
        ("/redoc", "text/html"),
        ("/openapi.json", "application/json"),
        ("/", "text/html"),
        ("/static/app.js", "javascript"),
        ("/static/styles.css", "text/css"),
    ],
)
def test_public_routes_start_without_postgres(client, path, content_type):
    response = client.get(path)
    assert response.status_code == 200
    assert content_type in response.headers["content-type"]
    assert UUID(response.headers["x-request-id"]).version == 4


def test_openapi_documents_versioned_route_and_readiness_failure(client):
    schema = client.get("/openapi.json").json()
    assert "/api/v1/info" in schema["paths"]
    assert "503" in schema["paths"]["/ready"]["get"]["responses"]
    assert "ErrorResponse" in schema["components"]["schemas"]


def test_unavailable_database_fails_readiness_but_not_liveness(client):
    assert client.get("/health").json() == {"status": "ok"}
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "status": "not_ready",
        "checks": {"database": "unavailable", "storage": "available"},
    }


def test_lifespan_and_readiness_with_healthy_database(settings, monkeypatch):
    connection = AsyncMock()
    engine = MagicMock()
    engine.connect.return_value.__aenter__.return_value = connection
    engine.dispose = AsyncMock()
    monkeypatch.setattr("app.main.create_database_engine", lambda _: engine)

    assert not settings.storage_path.exists()
    with TestClient(create_app(settings)) as client:
        assert settings.storage_path.is_dir()
        response = client.get("/ready")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ready",
            "checks": {"database": "available", "storage": "available"},
        }
        connection.execute.assert_awaited()
        engine.dispose.assert_not_awaited()

        settings.storage_path.rmdir()
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json()["checks"]["storage"] == "unavailable"
        assert client.get("/health").status_code == 200

    engine.dispose.assert_awaited_once()


def test_database_probe_times_out(client, app, monkeypatch):
    async def stalled_connect():
        await asyncio.sleep(10)

    connection_context = MagicMock()
    connection_context.__aenter__ = AsyncMock(side_effect=stalled_connect)
    engine = MagicMock()
    engine.connect.return_value = connection_context
    monkeypatch.setattr(app.state, "database_engine", engine)
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["checks"]["database"] == "unavailable"


def test_storage_initialization_failure_keeps_server_live(settings):
    settings.storage_path.write_text("a file cannot be used as a storage directory")
    with TestClient(create_app(settings)) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/ready")
        assert response.status_code == 503
        assert response.json()["checks"]["storage"] == "unavailable"


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/missing", 404),
        ("GET", "/static/missing", 404),
        ("POST", "/health", 405),
    ],
)
def test_http_errors_have_consistent_envelope(client, method, path, status):
    response = client.request(method, path)
    assert response.status_code == status
    error = response.json()["error"]
    assert error["request_id"] == response.headers["x-request-id"]
    assert error["code"]
    assert error["message"]
    assert error["details"] == []
    if status == 405:
        assert "GET" in response.headers["allow"]


def test_errors_and_logs_do_not_expose_inputs_or_exception_details(app, caplog):
    class Input(BaseModel):
        count: int

    @app.post("/_test/input")
    async def validate_input(body: Input):
        return {"count": body.count}

    @app.get("/_test/failure")
    async def failure():
        raise RuntimeError("private-document-content")

    @app.get("/_test/unauthorized")
    async def unauthorized():
        raise HTTPException(
            status_code=401,
            detail="private-document-content",
            headers={"WWW-Authenticate": "Bearer"},
        )

    caplog.set_level(logging.INFO, logger="ocr.requests")
    with TestClient(app) as client:
        invalid = client.post("/_test/input", json={"count": "private-document-content"})
        assert invalid.status_code == 422
        assert invalid.json()["error"]["details"][0]["location"] == ["body", "count"]
        failed = client.get("/_test/failure?token=private-document-content")
        assert failed.status_code == 500
        denied = client.get("/_test/unauthorized")
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"] == "Bearer"
        for response in (invalid, failed, denied):
            assert "private-document-content" not in response.text
            assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    request_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name.startswith("ocr.")
    )
    assert failed.headers["x-request-id"] in request_logs
    assert "private-document-content" not in request_logs


def test_request_ids_are_unique_and_do_not_trust_client_values(client):
    first = client.get("/health", headers={"X-Request-ID": "untrusted-client-value"})
    second = client.get("/health")
    assert first.headers["x-request-id"] != "untrusted-client-value"
    assert first.headers["x-request-id"] != second.headers["x-request-id"]


def test_cors_is_disabled_by_default(client):
    response = client.get("/health", headers={"Origin": "https://frontend.example"})
    assert "access-control-allow-origin" not in response.headers


def test_configured_cors_including_server_errors(settings):
    settings.cors_origins = ["https://frontend.example"]
    app = create_app(settings)

    @app.get("/_test/failure")
    async def failure():
        raise RuntimeError("internal detail")

    headers = {"Origin": "https://frontend.example"}
    with TestClient(app) as client:
        for path in ("/health", "/_test/failure"):
            response = client.get(path, headers=headers)
            assert response.headers["access-control-allow-origin"] == headers["Origin"]
            assert response.headers["access-control-allow-credentials"] == "true"
            assert "X-Request-ID" in response.headers["access-control-expose-headers"]
        response = client.options(
            "/api/v1/info",
            headers={**headers, "Access-Control-Request-Method": "GET"},
        )
        assert response.status_code == 200
        denied = client.get("/health", headers={"Origin": "https://untrusted.example"})
        assert "access-control-allow-origin" not in denied.headers


def test_info_exposes_upload_limits_for_the_frontend(client, settings):
    uploads = client.get("/api/v1/info").json()["uploads"]
    assert uploads == {
        "max_upload_bytes": settings.max_upload_bytes,
        "max_document_pages": settings.max_document_pages,
        "supported_ocr_languages": settings.supported_ocr_languages,
    }


def test_frontend_assets_are_revalidated(client):
    for path in ("/", "/static/app.js", "/static/js/api.js", "/static/fonts/fonts.css"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "no-cache", path


def test_every_documented_operation_is_mounted_and_protected(client):
    schema = client.get("/openapi.json").json()
    identifier = "11111111-1111-4111-8111-111111111111"
    public = {"/api/v1/info", "/health", "/ready"}
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            assert operation["x-implementation-status"] == "implemented", (method, path)
            if path in public or path.startswith("/api/v1/auth/"):
                continue
            url = path.replace("{page_number}", "1")
            url = url.replace("{", "").replace("}", "")
            url = __import__("re").sub(r"[a-z_]+_id", identifier, url)
            response = client.request(method.upper(), url)
            # Mounted (not 404/405) and rejected before any lookup without a session.
            assert response.status_code == 401, (method, path, response.status_code)
