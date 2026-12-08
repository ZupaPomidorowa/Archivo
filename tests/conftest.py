import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        environment="test",
        database_url="postgresql+psycopg://test:test@127.0.0.1:1/test",
        storage_path=tmp_path / "documents",
        readiness_timeout_seconds=0.1,
        cors_origins=[],
    )


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


def pytest_collection_modifyitems(config, items):
    """Skip real-OCR tests (marker `ocr`) when ocrmypdf, Tesseract, or a language is missing."""
    if not any(item.get_closest_marker("ocr") for item in items):
        return
    from tests.ocr_fixtures import missing_ocr_tools

    missing = missing_ocr_tools()
    if not missing:
        return
    skip = pytest.mark.skip(reason=f"OCR tools missing: {', '.join(missing)}")
    for item in items:
        if item.get_closest_marker("ocr"):
            item.add_marker(skip)
