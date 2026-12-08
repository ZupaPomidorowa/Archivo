from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, literal_column, select, update

from app.models import Document, DocumentPage

pytestmark = pytest.mark.postgres


def test_search_vector_tracks_corrections_and_scoped_queries_exclude_trash(pg_engine, archive):
    def search(connection, query):
        return connection.scalars(
            select(DocumentPage.document_id)
            .join(Document, DocumentPage.document_id == Document.id)
            .where(
                DocumentPage.workspace_id == archive.workspace_a,
                Document.workspace_id == archive.workspace_a,
                Document.deleted_at.is_(None),
                DocumentPage.search_vector.bool_op("@@")(
                    func.plainto_tsquery(literal_column("'pg_catalog.simple'::regconfig"), query)
                ),
            )
        ).all()

    with pg_engine.begin() as connection:
        assert search(connection, "originalinvoice") == [archive.document_a]
        assert search(connection, "faktura") == [archive.document_a]
        page = update(DocumentPage).where(DocumentPage.document_id == archive.document_a)
        connection.execute(page.values(corrected_text="Correctedinvoice zażółć"))
        assert search(connection, "originalinvoice") == []
        assert search(connection, "correctedinvoice") == [archive.document_a]
        assert search(connection, "zażółć") == [archive.document_a]
        connection.execute(page.values(corrected_text=""))
        assert search(connection, "originalinvoice") == []
        assert search(connection, "correctedinvoice") == []
        connection.execute(page.values(corrected_text=None))
        assert search(connection, "originalinvoice") == [archive.document_a]
        deleted = datetime.now(UTC)
        connection.execute(
            update(Document)
            .where(Document.id == archive.document_a)
            .values(
                deleted_at=deleted,
                restore_until=deleted + timedelta(days=30),
            )
        )
        assert search(connection, "originalinvoice") == []
        connection.execute(
            update(Document)
            .where(Document.id == archive.document_a)
            .values(
                deleted_at=None,
                restore_until=None,
            )
        )
        assert search(connection, "originalinvoice") == [archive.document_a]
