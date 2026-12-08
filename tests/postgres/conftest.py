import hashlib
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import PROJECT_ROOT
from app.core.database import create_session_factory
from app.models import (
    ChatMessage,
    Conversation,
    Document,
    DocumentPage,
    Folder,
    Tag,
    User,
    Workspace,
    WorkspaceMembership,
)


@pytest.fixture
def migration_config():
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    return config


@pytest.fixture
def empty_pg_engine():
    url = os.environ.get("OCR_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set OCR_TEST_DATABASE_URL to run the PostgreSQL integration tests.")
    if make_url(url).drivername != "postgresql+psycopg":
        pytest.fail("OCR_TEST_DATABASE_URL must use postgresql+psycopg.")

    # Each test owns a fresh, randomly named schema; no existing tables are migrated or dropped.
    schema = f"ocr_test_{uuid4().hex}"
    admin_engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
    engine = None
    created = False
    try:
        with admin_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
            created = True
        engine = create_engine(
            url,
            hide_parameters=True,
            connect_args={"connect_timeout": 5, "options": f"-csearch_path={schema}"},
        )
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        if created:
            with admin_engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
        admin_engine.dispose()


@pytest.fixture
def pg_engine(empty_pg_engine, migration_config):
    with empty_pg_engine.begin() as connection:
        migration_config.attributes["connection"] = connection
        command.upgrade(migration_config, "head")
    return empty_pg_engine


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def async_engine_factory(pg_engine):
    with pg_engine.connect() as connection:
        schema = connection.scalar(text("SELECT current_schema()"))

    def create():
        return create_async_engine(
            pg_engine.url,
            hide_parameters=True,
            poolclass=NullPool,
            connect_args={"options": f"-csearch_path={schema}", "connect_timeout": 5},
        )

    return create


@pytest.fixture
async def sessions(async_engine_factory):
    engine = async_engine_factory()
    try:
        yield create_session_factory(engine)
    finally:
        await engine.dispose()


@pytest.fixture
def document_values():
    def make_document(workspace_id, **overrides):
        identifier = uuid4()
        return {
            "id": identifier,
            "workspace_id": workspace_id,
            "original_filename": "invoice.pdf",
            "media_type": "application/pdf",
            "size_bytes": 1234,
            "content_hash": hashlib.sha256(identifier.bytes).hexdigest(),
            "original_storage_key": f"originals/{identifier}",
            **overrides,
        }

    return make_document


@pytest.fixture
def archive(pg_engine, document_values):
    ids = SimpleNamespace(
        **{
            name: uuid4()
            for name in (
                "user_a",
                "user_b",
                "workspace_a",
                "workspace_b",
                "folder_a",
                "folder_b",
                "tag_a",
                "tag_b",
                "document_a",
                "document_b",
                "conversation_a",
                "conversation_b",
                "message_a",
                "message_b",
                "user_message_a",
            )
        }
    )
    with pg_engine.begin() as connection:
        for suffix in ("a", "b"):
            user = getattr(ids, f"user_{suffix}")
            workspace = getattr(ids, f"workspace_{suffix}")
            folder = getattr(ids, f"folder_{suffix}")
            document = getattr(ids, f"document_{suffix}")
            conversation = getattr(ids, f"conversation_{suffix}")
            connection.execute(
                insert(User).values(
                    id=user,
                    email=f"user-{suffix}@example.com",
                    password_hash="test-only-hash",
                )
            )
            connection.execute(
                insert(Workspace).values(
                    id=workspace,
                    name=f"Archive {suffix}",
                    personal_owner_id=user,
                )
            )
            connection.execute(
                insert(WorkspaceMembership).values(
                    workspace_id=workspace,
                    user_id=user,
                    role="owner",
                )
            )
            connection.execute(
                insert(Folder).values(id=folder, workspace_id=workspace, name="Bills")
            )
            connection.execute(
                insert(Tag).values(
                    id=getattr(ids, f"tag_{suffix}"),
                    workspace_id=workspace,
                    name="Invoice",
                )
            )
            connection.execute(
                insert(Document).values(
                    document_values(
                        workspace,
                        id=document,
                        folder_id=folder,
                        uploaded_by=user,
                    )
                )
            )
            connection.execute(
                insert(DocumentPage).values(
                    workspace_id=workspace,
                    document_id=document,
                    page_number=1,
                    ocr_text="Originalinvoice faktura",
                    language="eng",
                    confidence=0.9,
                )
            )
            connection.execute(
                insert(Conversation).values(
                    id=conversation,
                    workspace_id=workspace,
                    created_by=user,
                    title="Invoices",
                )
            )
            connection.execute(
                insert(ChatMessage).values(
                    id=getattr(ids, f"message_{suffix}"),
                    workspace_id=workspace,
                    conversation_id=conversation,
                    role="assistant",
                    content="An answer.",
                )
            )
        connection.execute(
            insert(ChatMessage).values(
                id=ids.user_message_a,
                workspace_id=ids.workspace_a,
                conversation_id=ids.conversation_a,
                role="user",
                content="A question?",
            )
        )
    return ids


@pytest.fixture
def make_app(settings, async_engine_factory, monkeypatch):
    """App on the isolated test schema; fake processing by default, optional injected AI."""
    from app.main import create_app

    settings.public_base_url = "http://testserver"
    settings.fake_processing_delay_seconds = 0
    monkeypatch.setattr("app.main.create_database_engine", lambda _: async_engine_factory())

    def build(*, fake=True, ai=None, ai_backend="unavailable"):
        settings.processing_backend = "development_fake" if fake else "unavailable"
        settings.ai_backend = ai_backend
        return create_app(settings, ai=ai)

    return build


@pytest.fixture
def worker_storage(settings):
    """File storage shared by the worker tests (the API and worker use the same folder)."""
    from app.services.storage import LocalFileStorage

    settings.storage_path.mkdir(parents=True, exist_ok=True)
    return LocalFileStorage(settings.storage_path)


@pytest.fixture
def add_job(pg_engine, archive, document_values, worker_storage):
    """Insert a document with a stored original and a submitted external job."""
    import io

    from sqlalchemy import func

    from app.models import ProcessingJob

    def add(*, workspace_id=None, page_count=1, content=None, **job):
        workspace_id = workspace_id or archive.workspace_a
        content = content if content is not None else b"original " + uuid4().bytes
        stored = worker_storage.save(io.BytesIO(content), max_bytes=len(content))
        document = document_values(
            workspace_id, original_storage_key=stored.key, page_count=page_count
        )
        job.setdefault("submitted_at", func.now())
        with pg_engine.begin() as connection:
            connection.execute(insert(Document).values(document))
            job_id = connection.execute(
                insert(ProcessingJob)
                .values(workspace_id=workspace_id, document_id=document["id"], **job)
                .returning(ProcessingJob.id)
            ).scalar_one()
        return SimpleNamespace(workspace_id=workspace_id, document_id=document["id"], job_id=job_id)

    return add
