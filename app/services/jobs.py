import asyncio
import logging
from datetime import UTC, datetime

from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, JobRepository
from app.services.exceptions import Conflict, QueueSubmissionFailed
from app.services.job_states import QUEUE_UNAVAILABLE, state_of

logger = logging.getLogger("ocr.queue")


class JobSubmissionService:
    def __init__(self, sessions, queue, *, timeout=5):
        self.sessions, self.queue, self.timeout = sessions, queue, timeout

    async def submit(self, context, job_id):
        failed = False
        async with self.sessions.begin() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            jobs = JobRepository(session, context)
            candidate = await jobs.get(job_id)
            # Lock document then job everywhere, including worker claims. This serializes
            # retries and prevents a worker starting before dispatch state is committed.
            document = await DocumentRepository(session, context).get(
                candidate.document_id, lock=True
            )
            job = await jobs.get(job_id, lock=True)
            if job.processing_mode != self.queue.processing_mode:
                raise Conflict()
            abandoned_fake = job.processing_mode == "development_fake" and not self.queue.has_job(
                job_id
            )
            if not abandoned_fake and (
                job.status == "processing"
                or (job.status == "queued" and job.submitted_at is not None)
            ):
                return document.id  # Already on its way.
            # Completed jobs, and jobs whose document failed, raise InvalidTransition (409).
            state_of(job).submit(document, job)
            await session.flush()
            try:
                # submit must only acknowledge broker acceptance; it must not run OCR or
                # wait for a worker. The row locks are held for this bounded operation.
                await asyncio.wait_for(
                    self.queue.submit(
                        workspace_id=context.workspace_id,
                        document_id=document.id,
                        job_id=job.id,
                    ),
                    timeout=self.timeout,
                )
            except Exception:
                failed = True
                state_of(job).fail(
                    document,
                    job,
                    datetime.now(UTC),
                    QUEUE_UNAVAILABLE,
                    "Processing could not be queued. Retry submission.",
                )
                logger.warning("queue_submission_failed job_id=%s", job.id)
            else:
                job.submitted_at = datetime.now(UTC)
            await session.flush()
            document_id = document.id
        if failed:
            raise QueueSubmissionFailed(document_id, job_id)
        return document_id
