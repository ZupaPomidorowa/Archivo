"""Every worker write locks the document before the job.

The SQL each `ProcessingRepository` method sends is recorded, and the order of its row locks
(`SELECT ... FOR UPDATE`) is checked. A concurrency test then runs the worker's `complete` and a
user's page correction on the same document many times: with one lock order, they can wait for
each other but never deadlock.
"""

import asyncio
import re

import pytest
from sqlalchemy import event, func, insert, select, update

from app.core.context import WorkspaceContext
from app.core.database import create_session_factory
from app.models import Document, DocumentPage, ProcessingJob
from app.repositories.processing import ProcessingRepository
from app.schemas.pages import PageCorrection
from app.services.edits import DocumentEditService
from app.services.exceptions import Conflict
from app.services.postgres_queue import claimable_jobs, expired_jobs
from app.services.processing_results import DocumentResult, PageResult

pytestmark = [pytest.mark.postgres, pytest.mark.anyio]

WORKER = "lock-order-worker"
LOCKED_TABLE = re.compile(r"\bFROM\s+(\w+)", re.IGNORECASE)


@pytest.fixture
async def recorded(async_engine_factory):
    """A session factory whose SQL statements are recorded in order."""
    engine = async_engine_factory()
    statements: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    try:
        yield create_session_factory(engine), statements
    finally:
        await engine.dispose()


def lock_order(statements: list[str]) -> list[str]:
    """Tables locked with FOR UPDATE, in statement order (first FROM table of each)."""
    tables = []
    for statement in statements:
        if "FOR UPDATE" in statement.upper():
            match = LOCKED_TABLE.search(statement)
            tables.append(match[1] if match else "?")
    return tables


def assert_documents_first(tables: list[str]):
    assert tables, "expected row locks"
    assert "processing_jobs" not in tables[: tables.index("documents")]


def result(*texts):
    return DocumentResult(tuple(PageResult(n, t) for n, t in enumerate(texts, 1)))


async def call(sessions, statements, ref, method, **arguments):
    statements.clear()
    async with sessions.begin() as session:
        value = await getattr(ProcessingRepository(session, ref.workspace_id), method)(
            ref.document_id, ref.job_id, **arguments
        )
    return value, lock_order(statements)


async def test_every_worker_write_locks_the_document_before_the_job(recorded, add_job):
    sessions, statements = recorded
    ref = add_job()

    _, tables = await call(sessions, statements, ref, "claim", worker_id=WORKER, lease_seconds=60)
    assert tables[:2] == ["documents", "processing_jobs"]
    for method, arguments in (
        ("heartbeat", {"worker_id": WORKER, "progress": 50, "lease_seconds": 60}),
        ("release", {"worker_id": WORKER}),
    ):
        if method == "release":
            await call(sessions, statements, ref, "claim", worker_id=WORKER, lease_seconds=60)
        _, tables = await call(sessions, statements, ref, method, **arguments)
        assert tables[:2] == ["documents", "processing_jobs"], method

    await call(sessions, statements, ref, "claim", worker_id=WORKER, lease_seconds=60)
    _, tables = await call(
        sessions,
        statements,
        ref,
        "complete",
        worker_id=WORKER,
        result=result("text"),
        searchable_pdf_key=None,
    )
    assert tables[:3] == ["documents", "processing_jobs", "document_pages"]

    failing = add_job()
    await call(sessions, statements, failing, "claim", worker_id=WORKER, lease_seconds=60)
    _, tables = await call(
        sessions, statements, failing, "fail", worker_id=WORKER, code="ocr_failed"
    )
    assert tables[:2] == ["documents", "processing_jobs"]

    expired = add_job()
    await call(sessions, statements, expired, "claim", worker_id=WORKER, lease_seconds=-1)
    _, tables = await call(sessions, statements, expired, "recover", max_claims=3)
    assert tables[:2] == ["documents", "processing_jobs"]


async def test_queue_scans_lock_documents_only(recorded, add_job):
    sessions, statements = recorded
    add_job()
    for scan in (claimable_jobs, expired_jobs):
        statements.clear()
        async with sessions.begin() as session:
            await scan(session) if scan is expired_jobs else await scan(session, limit=5)
        locks = [s for s in statements if "FOR UPDATE" in s.upper()]
        assert locks and all("SKIP LOCKED" in s.upper() for s in locks)
        assert all(re.search(r"FOR UPDATE OF documents\b", s) for s in locks), scan.__name__


async def test_corrections_and_worker_results_never_deadlock(sessions, add_job, pg_engine, archive):
    ref = add_job()
    with pg_engine.begin() as connection:
        connection.execute(
            insert(DocumentPage).values(
                workspace_id=ref.workspace_id,
                document_id=ref.document_id,
                page_number=1,
                ocr_text="first",
            )
        )
    context = WorkspaceContext(workspace_id=ref.workspace_id, user_id=archive.user_a)
    editor = DocumentEditService(sessions, context)
    job_id, outcomes = ref.job_id, []

    for round_ in range(15):
        async with sessions.begin() as session:
            repository = ProcessingRepository(session, ref.workspace_id)
            await repository.claim(ref.document_id, job_id, worker_id=WORKER, lease_seconds=60)
        async with sessions() as session:
            revision = await session.scalar(
                select(DocumentPage.revision).where(DocumentPage.document_id == ref.document_id)
            )

        async def complete(job_id=job_id, round_=round_):
            async with sessions.begin() as session:
                await ProcessingRepository(session, ref.workspace_id).complete(
                    ref.document_id,
                    job_id,
                    worker_id=WORKER,
                    result=result(f"ocr {round_}"),
                    searchable_pdf_key=None,
                )

        async def correct(revision=revision, round_=round_):
            body = PageCorrection(corrected_text=f"fix {round_}", expected_revision=revision)
            await editor.correct_page(ref.document_id, 1, body)

        done = await asyncio.wait_for(
            asyncio.gather(complete(), correct(), return_exceptions=True), timeout=10
        )
        for value in done:
            # The only acceptable failure: the correction lost the race and saw a new revision.
            assert value is None or isinstance(value, Conflict), repr(value)
        outcomes.append(done)

        with pg_engine.begin() as connection:  # The next processing run for this document.
            job_id = connection.execute(
                insert(ProcessingJob)
                .values(
                    workspace_id=ref.workspace_id,
                    document_id=ref.document_id,
                    submitted_at=func.now(),
                )
                .returning(ProcessingJob.id)
            ).scalar_one()
            connection.execute(
                update(Document).where(Document.id == ref.document_id).values(status="queued")
            )

    async with sessions() as session:
        page = await session.scalar(
            select(DocumentPage).where(DocumentPage.document_id == ref.document_id)
        )
    assert page.ocr_text == "ocr 14"
    assert page.revision >= 16  # Every completion and every accepted correction counted.
    assert len(outcomes) == 15
