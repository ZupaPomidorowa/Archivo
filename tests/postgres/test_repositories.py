import asyncio
import io
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.context import WorkspaceContext
from app.models import Document, Folder
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
    PageRepository,
    TagRepository,
)
from app.repositories.chat import ConversationRepository
from app.schemas.documents import DocumentListParams, DocumentUpdate
from app.schemas.jobs import JobListParams
from app.schemas.search import SearchParams
from app.services.documents import DocumentService, StorageRecoveryRequired
from app.services.exceptions import Conflict, DuplicateDocument, NotFound
from app.services.storage import LocalFileStorage

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]


def context(archive, suffix="a"):
    return WorkspaceContext(
        getattr(archive, f"workspace_{suffix}"), getattr(archive, f"user_{suffix}")
    )


async def test_scoped_reads_search_jobs_and_history(sessions, archive):
    async with sessions.begin() as session:
        ctx = context(archive)
        docs, pages = DocumentRepository(session, ctx), PageRepository(session, ctx)
        jobs, chats = JobRepository(session, ctx), ConversationRepository(session, ctx)
        # Load foreign objects into the same identity map; lookups must still filter ownership.
        foreign = await DocumentRepository(session, context(archive, "b")).get(archive.document_b)
        assert foreign.id == archive.document_b
        assert (await docs.list(DocumentListParams())).total == 1
        assert (await pages.search(SearchParams(q="faktura"))).total == 1
        for operation in (
            docs.get(archive.document_b),
            pages.get(archive.document_b, 1),
            pages.list(archive.document_b),
            jobs.create(archive.document_b),
            jobs.list(JobListParams(document_id=archive.document_b)),
            chats.get(archive.conversation_b),
            chats.messages(archive.conversation_b),
            FolderRepository(session, ctx).get(archive.folder_b),
            TagRepository(session, ctx).get(archive.tag_b),
        ):
            with pytest.raises(NotFound):
                await operation
        job = await jobs.create(archive.document_a)
        assert (await jobs.list(JobListParams())).items[0].id == job.id
        with pytest.raises(NotFound):
            await JobRepository(session, context(archive, "b")).get(job.id)
        assert (await chats.messages(archive.conversation_a)).total == 2
        with pytest.raises(NotFound):
            await chats.add_citation(
                archive.message_a,
                position=1,
                document_id=archive.document_b,
                page_number=1,
                document_title="Denied",
            )


async def test_writes_corrections_and_citations_do_not_cross_workspaces(sessions, archive):
    async with sessions.begin() as session:
        ctx = context(archive)
        docs = DocumentRepository(session, ctx)
        with pytest.raises(NotFound):
            await docs.update(archive.document_a, DocumentUpdate(folder_id=archive.folder_b))
        with pytest.raises(NotFound):
            await docs.update(archive.document_a, DocumentUpdate(tag_ids=[archive.tag_b]))
        with pytest.raises(NotFound):
            await docs.update(archive.document_b, DocumentUpdate(title="Denied"))
        with pytest.raises(NotFound):
            await FolderRepository(session, ctx).delete(archive.folder_b)
        doc = await docs.update(
            archive.document_a,
            DocumentUpdate(
                title="Confirmed", tag_ids=[archive.tag_a], metadata={"senders": ["Sender"]}
            ),
        )
        assert doc.confirmed_metadata["senders"] == ["Sender"]
        assert (await docs.list(DocumentListParams(tag_ids=[archive.tag_a]))).total == 1
        pages = PageRepository(session, ctx)
        corrected = await pages.correct(archive.document_a, 1, text="Correctedinvoice", revision=1)
        assert corrected.ocr_text == "Originalinvoice faktura"
        with pytest.raises(Conflict):
            await pages.correct(archive.document_a, 1, text="lost update", revision=1)
        await pages.save_ocr(archive.document_a, 1, text="NewOCR")
        assert corrected.corrected_text == "Correctedinvoice"
        assert (await pages.search(SearchParams(q="Correctedinvoice"))).total == 1
        assert (await pages.search(SearchParams(q="NewOCR"))).total == 0
        chats = ConversationRepository(session, ctx)
        await chats.add_citation(
            archive.message_a,
            position=1,
            document_id=archive.document_a,
            page_number=1,
            document_title="Confirmed",
        )
        assert len(await chats.citations(archive.message_a)) == 1
        assert (
            await ConversationRepository(session, context(archive, "b")).citations(
                archive.message_a
            )
            == []
        )
        doc.deleted_at = datetime.now(UTC)
        doc.restore_until = doc.deleted_at + timedelta(days=30)
        await session.flush()
        assert (await docs.list(DocumentListParams())).total == 0
        assert (await pages.search(SearchParams(q="Correctedinvoice"))).total == 0
        assert await chats.citations(archive.message_a) == []
        with pytest.raises(NotFound):
            await pages.get(archive.document_a, 1)


async def test_transaction_rollback(sessions, archive):
    with pytest.raises(RuntimeError):
        async with sessions.begin() as session:
            await FolderRepository(session, context(archive)).create("Rolled back")
            raise RuntimeError("abort")
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(Folder).where(Folder.name == "Rolled back")
            )
            == 0
        )


async def test_document_service_roundtrip_duplicates_and_access(sessions, archive, tmp_path):
    storage = LocalFileStorage(tmp_path)
    service = DocumentService(sessions, storage)
    doc = await service.save(
        context(archive),
        io.BytesIO(b"%PDF-example"),
        filename="../../invoice.pdf",
        media_type="application/pdf",
    )
    assert doc.original_filename == "../../invoice.pdf"
    with await service.open_original(context(archive), doc.id) as source:
        assert source.read() == b"%PDF-example"
    with pytest.raises(NotFound):
        await service.open_original(context(archive, "b"), doc.id)
    with pytest.raises(NotFound):
        await service.open_original(WorkspaceContext(archive.workspace_a, archive.user_b), doc.id)
    with pytest.raises(DuplicateDocument) as duplicate:
        await service.save(
            context(archive),
            io.BytesIO(b"%PDF-example"),
            filename="again.pdf",
            media_type="application/pdf",
        )
    assert duplicate.value.document_id == doc.id
    assert len(list(tmp_path.iterdir())) == 1
    other = await service.save(
        context(archive, "b"),
        io.BytesIO(b"%PDF-example"),
        filename="same.pdf",
        media_type="application/pdf",
    )
    assert other.id != doc.id
    with pytest.raises(IntegrityError):
        await service.save(
            context(archive), io.BytesIO(b"new content"), filename="bad.exe", media_type="invalid"
        )
    assert len(list(tmp_path.iterdir())) == 2


async def test_concurrent_duplicates_keep_one_file(sessions, archive, tmp_path):
    service = DocumentService(sessions, LocalFileStorage(tmp_path))
    results = await asyncio.gather(
        *(
            service.save(
                context(archive),
                io.BytesIO(b"same upload"),
                filename="a.pdf",
                media_type="application/pdf",
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(r, Document) for r in results) == 1
    assert sum(isinstance(r, DuplicateDocument) for r in results) == 1
    assert len(list(tmp_path.iterdir())) == 1


async def test_commit_failure_cleans_file_but_uncertain_commit_preserves_it(
    sessions, archive, tmp_path
):
    class FailingFactory:
        def __init__(self, after_commit):
            self.calls, self.after_commit = 0, after_commit

        def __call__(self):
            return sessions()

        @asynccontextmanager
        async def begin(self):
            self.calls += 1
            async with sessions.begin() as session:
                yield session
                if self.calls == 2 and not self.after_commit:
                    raise OSError("commit failed")
            if self.calls == 2 and self.after_commit:
                raise OSError("connection lost after commit")

    for after_commit in (False, True):
        service = DocumentService(FailingFactory(after_commit), LocalFileStorage(tmp_path))
        with pytest.raises(StorageRecoveryRequired if after_commit else OSError):
            await service.save(
                context(archive),
                io.BytesIO(b"data"),
                filename="a.pdf",
                media_type="application/pdf",
            )
        assert len(list(tmp_path.iterdir())) == int(after_commit)


async def test_membership_required_and_workspace_list(sessions, archive):
    async with sessions() as session:
        repo = WorkspaceRepository(session)
        assert (await repo.list_for_user(archive.user_a)).total == 1
        with pytest.raises(NotFound):
            await repo.require_access(archive.user_a, archive.workspace_b)
        with pytest.raises(NotFound):
            await repo.require_access(archive.user_a, uuid4())


async def test_concurrent_corrections_refresh_preloaded_revisions(sessions, archive):
    ready = [asyncio.Event(), asyncio.Event()]

    async def edit(index):
        async with sessions.begin() as session:
            repo = PageRepository(session, context(archive))
            # Keep the identity-map object alive while another transaction wins the lock.
            original = await repo.get(archive.document_a, 1)
            ready[index].set()
            await ready[1 - index].wait()
            result = await repo.correct(
                archive.document_a, 1, text=f"edit{index}", revision=original.revision
            )
            return result.revision

    results = await asyncio.gather(edit(0), edit(1), return_exceptions=True)
    assert results.count(2) == 1
    assert sum(isinstance(result, Conflict) for result in results) == 1


async def test_cancelled_save_finishes_consistently_before_stream_is_released(
    sessions, archive, tmp_path
):
    started, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    class PausedStorage(LocalFileStorage):
        def save(self, source, *, max_bytes):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(timeout=5)
            return super().save(source, max_bytes=max_bytes)

    service = DocumentService(sessions, PausedStorage(tmp_path))
    task = asyncio.create_task(
        service.save(
            context(archive),
            io.BytesIO(b"cancelled upload"),
            filename="a.pdf",
            media_type="application/pdf",
        )
    )
    await asyncio.wait_for(started.wait(), timeout=5)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()  # Repeated cancellation must not propagate into the worker operation.
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with sessions() as session:
        documents = (
            await DocumentRepository(session, context(archive)).list(DocumentListParams())
        ).items
    saved = next(doc for doc in documents if doc.id != archive.document_a)
    assert (tmp_path / saved.original_storage_key).read_bytes() == b"cancelled upload"
    assert len(list(tmp_path.iterdir())) == 1


async def test_searchable_artifact_rechecks_access_and_trash(sessions, archive, tmp_path):
    storage = LocalFileStorage(tmp_path)
    artifact = storage.save(io.BytesIO(b"searchable PDF"), max_bytes=100)
    service = DocumentService(sessions, storage)
    with pytest.raises(Conflict):
        await service.open_searchable_pdf(context(archive), archive.document_a)
    async with sessions.begin() as session:
        document = await DocumentRepository(session, context(archive)).get(archive.document_a)
        document.searchable_pdf_storage_key = artifact.key
    with await service.open_searchable_pdf(context(archive), archive.document_a) as stream:
        assert stream.read() == b"searchable PDF"
    with pytest.raises(NotFound):
        await service.open_searchable_pdf(context(archive, "b"), archive.document_a)
    async with sessions.begin() as session:
        document = await DocumentRepository(session, context(archive)).get(archive.document_a)
        document.deleted_at = datetime.now(UTC)
        document.restore_until = document.deleted_at + timedelta(days=30)
    with pytest.raises(NotFound):
        await service.open_searchable_pdf(context(archive), archive.document_a)


async def test_unknown_database_commit_preserves_file_for_reconciliation(
    sessions, archive, tmp_path
):
    class DisconnectedFactory:
        calls = 0

        def __call__(self):
            return sessions()

        @asynccontextmanager
        async def begin(self):
            self.calls += 1
            async with sessions.begin() as session:
                yield session
                if self.calls == 2:
                    raise OperationalError(
                        None, None, OSError("connection lost"), connection_invalidated=True
                    )

    service = DocumentService(DisconnectedFactory(), LocalFileStorage(tmp_path))
    with pytest.raises(StorageRecoveryRequired):
        await service.save(
            context(archive),
            io.BytesIO(b"uncertain"),
            filename="a.pdf",
            media_type="application/pdf",
        )
    assert len(list(tmp_path.iterdir())) == 1


async def test_failed_cleanup_reports_recovery_required(sessions, archive, tmp_path, caplog):
    class BrokenCleanup(LocalFileStorage):
        def delete(self, key):
            raise OSError("storage unavailable")

    service = DocumentService(sessions, BrokenCleanup(tmp_path))
    with pytest.raises(StorageRecoveryRequired):
        await service.save(
            context(archive),
            io.BytesIO(b"private document data"),
            filename="invalid.bin",
            media_type="invalid",
        )
    assert len(list(tmp_path.iterdir())) == 1
    assert "upload_cleanup_failed" in caplog.text
    assert "private document data" not in caplog.text
