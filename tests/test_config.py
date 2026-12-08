import pytest
from pydantic import ValidationError

from app.core.config import PROJECT_ROOT, Settings


def test_environment_overrides_dotenv_and_secrets_are_redacted(tmp_path, monkeypatch):
    dotenv = tmp_path / ".env"
    dotenv.write_text("OCR_APP_NAME=From dotenv\nOCR_LLM_API_KEY=private-provider-key\n")
    monkeypatch.setenv("OCR_APP_NAME", "From environment")
    settings = Settings(_env_file=dotenv)
    assert settings.app_name == "From environment"
    assert settings.llm_api_key.get_secret_value() == "private-provider-key"
    assert "private-provider-key" not in repr(settings)
    assert settings.database_url.get_secret_value() not in repr(settings)


@pytest.mark.parametrize("secret", ["short", "development-only-change-before-deployment"])
def test_production_requires_replacing_development_secret(secret):
    with pytest.raises(ValidationError, match="Production requires"):
        Settings(_env_file=None, environment="production", session_secret=secret)


def test_storage_paths_are_relative_to_project_root():
    settings = Settings(_env_file=None, storage_path="./data/documents")
    assert settings.storage_path == PROJECT_ROOT / "data" / "documents"


def test_wrong_database_driver_and_wildcard_cors_are_rejected():
    with pytest.raises(ValidationError, match="postgresql\\+psycopg"):
        Settings(_env_file=None, database_url="sqlite:///test.db")
    with pytest.raises(ValidationError, match="individual CORS origins"):
        Settings(_env_file=None, cors_origins=["*"])


def test_development_processing_cannot_be_enabled_in_production():
    with pytest.raises(ValidationError, match="disabled in production"):
        Settings(
            _env_file=None,
            environment="production",
            session_secret="x" * 48,
            processing_backend="development_fake",
        )


def test_upload_configuration_is_bounded():
    for values in (
        {"max_upload_bytes": 0},
        {"max_upload_bytes": 51 * 1024 * 1024},
        {"supported_ocr_languages": ["../../eng"]},
        {"supported_ocr_languages": []},
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **values)
