"""PostgreSQL-backed job queue.

There is no separate broker. A `processing_jobs` row that is `queued`, has `submitted_at`, and
uses `processing_mode = 'external'` *is* the queue message. The API commits `submitted_at` in the
same transaction that holds the document and job locks, so a job becomes visible to workers
exactly when its submission is committed. Redelivery is automatic: any such row that no worker
holds is picked up by the next poll.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Document, ProcessingJob


@dataclass(frozen=True)
class QueuedJob:
    workspace_id: UUID
    document_id: UUID
    job_id: UUID


class PostgresQueue:
    """`JobQueue` adapter used by the API process (`OCR_PROCESSING_BACKEND=worker`)."""

    processing_mode = "external"
    available = True

    def has_job(self, job_id) -> bool:
        return False  # Jobs live in PostgreSQL, not in this process.

    async def submit(self, *, workspace_id: UUID, document_id: UUID, job_id: UUID) -> None:
        """Acknowledge immediately.

        The API records `submitted_at` after this returns and commits it with the job, which is
        what makes the job claimable. This method must not use the database: the caller holds
        the document and job locks while awaiting it. Repeated calls for the same job are
        harmless because there is only ever one row per job.
        """
        return None

    async def start(self) -> None:
        pass  # Nothing runs in the API process; the worker polls PostgreSQL.

    async def close(self) -> None:
        pass


async def claimable_jobs(session: AsyncSession, *, limit: int = 1) -> list[QueuedJob]:
    """Worker side: find claimable jobs and lock their documents, oldest submission first.

    Documents are locked with `FOR UPDATE OF documents SKIP LOCKED`, so concurrent workers, and
    API requests resubmitting a job, never block each other: a busy document is skipped until
    the next poll. Only document rows are locked here, which keeps the agreed
    document-then-job lock order.

    The job conditions come from the query snapshot. The caller must lock each job in the same
    transaction (`ProcessingRepository(session, workspace_id).lock(...)`) and check the claim
    conditions again before changing anything.

    This is the worker's only cross-workspace query; it returns identifiers only.
    """
    rows = await session.execute(
        select(Document.workspace_id, Document.id, ProcessingJob.id)
        .join(
            ProcessingJob,
            and_(
                ProcessingJob.workspace_id == Document.workspace_id,
                ProcessingJob.document_id == Document.id,
            ),
        )
        .where(
            ProcessingJob.status == "queued",
            ProcessingJob.submitted_at.is_not(None),
            ProcessingJob.processing_mode == "external",
            Document.deleted_at.is_(None),
        )
        .order_by(ProcessingJob.submitted_at, ProcessingJob.id)
        .limit(limit)
        .with_for_update(of=Document, skip_locked=True)
    )
    return [QueuedJob(*row) for row in rows]


async def expired_jobs(session: AsyncSession, *, limit: int = 20) -> list[QueuedJob]:
    """Crash recovery: processing jobs whose lease ran out, documents locked like above.

    The caller passes each one to `ProcessingRepository.recover()`, which locks the job and
    checks the expiry again.
    """
    rows = await session.execute(
        select(Document.workspace_id, Document.id, ProcessingJob.id)
        .join(
            ProcessingJob,
            and_(
                ProcessingJob.workspace_id == Document.workspace_id,
                ProcessingJob.document_id == Document.id,
            ),
        )
        .where(
            ProcessingJob.status == "processing",
            ProcessingJob.processing_mode == "external",
            ProcessingJob.lease_expires_at < func.now(),
        )
        .order_by(ProcessingJob.lease_expires_at, ProcessingJob.id)
        .limit(limit)
        .with_for_update(of=Document, skip_locked=True)
    )
    return [QueuedJob(*row) for row in rows]
