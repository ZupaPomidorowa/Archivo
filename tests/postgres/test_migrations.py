import pytest
from alembic import command
from sqlalchemy import inspect, text

from app.models import Base

pytestmark = pytest.mark.postgres


def test_upgrade_downgrade_and_model_drift(empty_pg_engine, migration_config):
    with empty_pg_engine.begin() as connection:
        migration_config.attributes["connection"] = connection
        assert inspect(connection).get_table_names() == []
        command.upgrade(migration_config, "head")
        assert set(inspect(connection).get_table_names()) == {
            *Base.metadata.tables,
            "alembic_version",
        }
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0017"
        command.check(migration_config)
        command.upgrade(migration_config, "head")  # Reapplying head is a no-op.
        command.downgrade(migration_config, "base")
        assert inspect(connection).get_table_names() == ["alembic_version"]
        command.upgrade(migration_config, "head")
        command.check(migration_config)


def test_search_column_and_indexes_are_installed(pg_engine):
    inspector = inspect(pg_engine)
    page_columns = {column["name"]: column for column in inspector.get_columns("document_pages")}
    assert page_columns["search_vector"]["computed"]["persisted"] is True
    page_indexes = {index["name"]: index for index in inspector.get_indexes("document_pages")}
    assert (
        page_indexes["ix_document_pages_search_vector"]["dialect_options"]["postgresql_using"]
        == "gin"
    )
    doc_indexes = {index["name"] for index in inspector.get_indexes("documents")}
    assert {
        "ix_documents_workspace_created",
        "ix_documents_workspace_date",
        "ix_documents_restore_until",
    } <= doc_indexes
