from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    AuthSession,
    ChatMessage,
    Conversation,
    Document,
    DocumentPage,
    DocumentTag,
    Folder,
    MessageCitation,
    PasswordResetToken,
    ProcessingJob,
    Tag,
    User,
    Workspace,
    WorkspaceMembership,
)
from app.schemas.users import UserRead

pytestmark = pytest.mark.postgres


def rejected(engine, statement, constraint):
    with pytest.raises(IntegrityError) as error, engine.begin() as connection:
        connection.execute(statement)
    assert error.value.orig.diag.constraint_name == constraint


@pytest.mark.parametrize(
    "link",
    [
        "folder",
        "uploader",
        "tag",
        "tag_document",
        "page",
        "job",
        "conversation_creator",
        "message",
        "citation_page",
        "citation_message",
        "citation_user_message",
    ],
)
def test_workspace_relationships_are_enforced(pg_engine, archive, link):
    a = archive
    citation = dict(
        workspace_id=a.workspace_a,
        message_id=a.message_a,
        position=1,
        document_id=a.document_a,
        page_number=1,
        document_title="Invoice",
    )
    statements = {
        "folder": (
            update(Document).where(Document.id == a.document_a).values(folder_id=a.folder_b),
            "fk_documents_workspace_folder",
        ),
        "uploader": (
            update(Document).where(Document.id == a.document_a).values(uploaded_by=a.user_b),
            "fk_documents_workspace_uploader",
        ),
        "tag": (
            insert(DocumentTag).values(
                workspace_id=a.workspace_a,
                document_id=a.document_a,
                tag_id=a.tag_b,
            ),
            "fk_document_tags_workspace_tag",
        ),
        "tag_document": (
            insert(DocumentTag).values(
                workspace_id=a.workspace_a,
                document_id=a.document_b,
                tag_id=a.tag_a,
            ),
            "fk_document_tags_workspace_document",
        ),
        "page": (
            insert(DocumentPage).values(
                workspace_id=a.workspace_a,
                document_id=a.document_b,
                page_number=2,
            ),
            "fk_document_pages_workspace_document",
        ),
        "job": (
            insert(ProcessingJob).values(
                workspace_id=a.workspace_a,
                document_id=a.document_b,
            ),
            "fk_processing_jobs_workspace_document",
        ),
        "conversation_creator": (
            update(Conversation)
            .where(Conversation.id == a.conversation_a)
            .values(created_by=a.user_b),
            "fk_conversations_workspace_creator",
        ),
        "message": (
            insert(ChatMessage).values(
                workspace_id=a.workspace_a,
                conversation_id=a.conversation_b,
                role="user",
                content="Hello",
            ),
            "fk_chat_messages_workspace_conversation",
        ),
        "citation_page": (
            insert(MessageCitation).values({**citation, "document_id": a.document_b}),
            "fk_message_citations_workspace_page",
        ),
        "citation_message": (
            insert(MessageCitation).values({**citation, "message_id": a.message_b}),
            "fk_message_citations_workspace_assistant",
        ),
        "citation_user_message": (
            insert(MessageCitation).values({**citation, "message_id": a.user_message_a}),
            "fk_message_citations_workspace_assistant",
        ),
    }
    statement, constraint = statements[link]
    rejected(pg_engine, statement, constraint)


def test_duplicate_policy_covers_active_documents_only_and_allows_other_workspaces(
    pg_engine, archive, document_values
):
    with pg_engine.connect() as connection:
        content_hash = connection.scalar(
            select(Document.content_hash).where(Document.id == archive.document_a)
        )
    duplicate = document_values(archive.workspace_a, content_hash=content_hash)
    rejected(pg_engine, insert(Document).values(duplicate), "uq_documents_workspace_content_hash")
    deleted_at = datetime.now(UTC)
    with pg_engine.begin() as connection:
        connection.execute(
            update(Document)
            .where(Document.id == archive.document_a)
            .values(
                deleted_at=deleted_at,
                restore_until=deleted_at + timedelta(days=30),
            )
        )
        connection.execute(
            insert(Document).values(document_values(archive.workspace_b, content_hash=content_hash))
        )
    # A trashed copy does not block a new active one; two active copies still can't coexist.
    with pg_engine.begin() as connection:
        connection.execute(insert(Document).values(duplicate))
    rejected(
        pg_engine,
        insert(Document).values(document_values(archive.workspace_a, content_hash=content_hash)),
        "uq_documents_workspace_content_hash",
    )


def test_simultaneous_duplicate_uploads_have_one_winner(pg_engine, archive, document_values):
    barrier = Barrier(2)
    content_hash = "a" * 64

    def upload():
        values = document_values(archive.workspace_a, content_hash=content_hash)
        try:
            with pg_engine.begin() as connection:
                barrier.wait(timeout=10)
                connection.execute(insert(Document).values(values))
            return "created"
        except IntegrityError as error:
            assert error.orig.diag.constraint_name == "uq_documents_workspace_content_hash"
            return "duplicate"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: upload(), range(2)))
    assert sorted(results) == ["created", "duplicate"]
    with pg_engine.connect() as connection:
        count = connection.scalar(
            select(func.count())
            .select_from(Document)
            .where(
                Document.workspace_id == archive.workspace_a,
                Document.content_hash == content_hash,
            )
        )
        assert count == 1


def test_folder_and_tag_deletion_preserve_documents(pg_engine, archive):
    with pg_engine.begin() as connection:
        connection.execute(
            insert(DocumentTag).values(
                workspace_id=archive.workspace_a,
                document_id=archive.document_a,
                tag_id=archive.tag_a,
            )
        )
        connection.execute(delete(Folder).where(Folder.id == archive.folder_a))
        document = connection.execute(
            select(Document.__table__).where(Document.id == archive.document_a)
        ).one()
        assert document.folder_id is None
        assert document.workspace_id == archive.workspace_a
        connection.execute(delete(Tag).where(Tag.id == archive.tag_a))
        assert connection.scalar(select(func.count()).select_from(DocumentTag)) == 0
        assert connection.scalar(select(func.count()).select_from(Document)) == 2


def test_removing_membership_clears_attribution_not_workspace(pg_engine, archive):
    with pg_engine.begin() as connection:
        connection.execute(
            insert(WorkspaceMembership).values(
                workspace_id=archive.workspace_a,
                user_id=archive.user_b,
                role="member",
            )
        )
        connection.execute(
            update(Document)
            .where(Document.id == archive.document_a)
            .values(uploaded_by=archive.user_b)
        )
        connection.execute(
            update(Conversation)
            .where(Conversation.id == archive.conversation_a)
            .values(created_by=archive.user_b)
        )
        connection.execute(
            delete(WorkspaceMembership).where(
                WorkspaceMembership.workspace_id == archive.workspace_a,
                WorkspaceMembership.user_id == archive.user_b,
            )
        )
        document = connection.execute(
            select(Document.__table__).where(Document.id == archive.document_a)
        ).one()
        conversation = connection.execute(
            select(Conversation.__table__).where(Conversation.id == archive.conversation_a)
        ).one()
        assert document.workspace_id == conversation.workspace_id == archive.workspace_a
        assert document.uploaded_by is None
        assert conversation.created_by is None


def test_hard_delete_cascades_pages_jobs_tags_and_citations_but_keeps_chat(pg_engine, archive):
    with pg_engine.begin() as connection:
        connection.execute(
            insert(DocumentTag).values(
                workspace_id=archive.workspace_a,
                document_id=archive.document_a,
                tag_id=archive.tag_a,
            )
        )
        connection.execute(
            insert(ProcessingJob).values(
                workspace_id=archive.workspace_a, document_id=archive.document_a
            )
        )
        connection.execute(
            insert(MessageCitation).values(
                workspace_id=archive.workspace_a,
                message_id=archive.message_a,
                position=1,
                document_id=archive.document_a,
                page_number=1,
                document_title="Invoice",
                quote="Source text",
            )
        )
        connection.execute(delete(Document).where(Document.id == archive.document_a))
        for model in (DocumentPage, ProcessingJob, DocumentTag, MessageCitation):
            assert (
                connection.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(
                        model.document_id == archive.document_a,
                    )
                )
                == 0
            )
        assert (
            connection.scalar(
                select(ChatMessage.content).where(ChatMessage.id == archive.message_a)
            )
            == "An answer."
        )


def test_workspace_deletion_preserves_other_workspace(pg_engine, archive):
    with pg_engine.begin() as connection:
        connection.execute(delete(Workspace).where(Workspace.id == archive.workspace_a))
        for model in (Document, DocumentPage, Folder, Tag, Conversation):
            assert (
                connection.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(
                        model.workspace_id == archive.workspace_a,
                    )
                )
                == 0
            )
            assert (
                connection.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(
                        model.workspace_id == archive.workspace_b,
                    )
                )
                == 1
            )


@pytest.mark.parametrize("model", [Folder, Tag])
def test_names_are_unique_within_workspace_ignoring_case_and_outer_spaces(
    pg_engine, archive, model
):
    name = " bills " if model is Folder else " invoice "
    rejected(
        pg_engine,
        insert(model).values(workspace_id=archive.workspace_a, name=name),
        # Folder names are unique among siblings (top level counts as one parent).
        "uq_folders_workspace_parent_name_ci" if model is Folder else "uq_tags_workspace_name_ci",
    )


def test_user_and_personal_workspace_uniqueness_and_orm_defaults(pg_engine, archive):
    rejected(
        pg_engine,
        insert(User).values(email="USER-A@example.com", password_hash="test-hash"),
        "uq_users_email_ci",
    )
    rejected(
        pg_engine,
        insert(Workspace).values(name="Another", personal_owner_id=archive.user_a),
        "uq_workspaces_personal_owner_id",
    )
    with Session(pg_engine) as session:
        user = User(email="fresh@example.com", password_hash="secret-hash")
        session.add(user)
        session.flush()
        assert user.id is not None and user.created_at.tzinfo is not None
        assert "secret-hash" not in UserRead.model_validate(user).model_dump_json()


@pytest.mark.parametrize("model", [AuthSession, PasswordResetToken])
def test_auth_tokens_are_unique_hashes_with_expiration(pg_engine, archive, model):
    expires = datetime.now(UTC) + timedelta(hours=1)
    with pg_engine.begin() as connection:
        connection.execute(
            insert(model).values(user_id=archive.user_a, token_hash="a" * 64, expires_at=expires)
        )
    rejected(
        pg_engine,
        insert(model).values(user_id=archive.user_b, token_hash="a" * 64, expires_at=expires),
        f"uq_{model.__tablename__}_token_hash",
    )
    rejected(
        pg_engine,
        insert(model).values(user_id=archive.user_a, token_hash="raw-token", expires_at=expires),
        f"ck_{model.__tablename__}_token_hash_sha256",
    )
    rejected(
        pg_engine,
        insert(model).values(
            user_id=archive.user_a,
            token_hash="b" * 64,
            expires_at=datetime.now(UTC) - timedelta(days=1),
        ),
        f"ck_{model.__tablename__}_expires_after_creation",
    )


def test_only_one_active_job_per_document_and_terminal_history_is_preserved(pg_engine, archive):
    values = dict(workspace_id=archive.workspace_a, document_id=archive.document_a)
    with pg_engine.begin() as connection:
        job_id = connection.scalar(insert(ProcessingJob).values(values).returning(ProcessingJob.id))
    rejected(pg_engine, insert(ProcessingJob).values(values), "uq_processing_jobs_active_document")
    rejected(
        pg_engine,
        update(ProcessingJob)
        .where(ProcessingJob.id == job_id)
        .values(
            status="completed",
            progress=None,
            finished_at=datetime.now(UTC),
        ),
        "ck_processing_jobs_completed_progress",
    )
    with pg_engine.begin() as connection:
        connection.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(
                status="completed",
                progress=100,
                finished_at=datetime.now(UTC),
            )
        )
        connection.execute(insert(ProcessingJob).values(values))
        assert connection.scalar(select(func.count()).select_from(ProcessingJob)) == 2


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"confidence": 1.01}, "confidence_range"),
        ({"confidence": float("nan")}, "confidence_range"),
        ({"page_number": 0}, "page_number_positive"),
        ({"revision": 0}, "revision_positive"),
    ],
)
def test_page_constraints(pg_engine, archive, values, constraint):
    rejected(
        pg_engine,
        update(DocumentPage).where(DocumentPage.document_id == archive.document_a).values(values),
        f"ck_document_pages_{constraint}",
    )


def test_trash_and_metadata_constraints(pg_engine, archive):
    rejected(
        pg_engine,
        update(Document)
        .where(Document.id == archive.document_a)
        .values(deleted_at=datetime.now(UTC)),
        "ck_documents_trash_window",
    )
    rejected(
        pg_engine,
        update(Document).where(Document.id == archive.document_a).values(confirmed_metadata=[]),
        "ck_documents_metadata_object",
    )
