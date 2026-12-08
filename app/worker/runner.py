"""Worker loop: claim jobs, keep their leases alive, store results, recover crashed jobs.

Logs carry job IDs only, never file
names or document text.
"""

import asyncio
import logging
import os
import shutil
import socket
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.repositories.processing import ProcessingRepository
from app.services.exceptions import NotFound
from app.services.postgres_queue import claimable_jobs, expired_jobs
from app.services.processing_results import ClaimedJob, DocumentResult, PageCountMismatch
from app.services.storage import FileTooLarge
from app.worker.errors import PermanentError, TransientError
from app.worker.maintenance import SCRATCH_PREFIX

logger = logging.getLogger("ocr.worker")


def default_worker_id() -> str:
    host = socket.gethostname()[:32] or "worker"
    return f"{host}-{os.getpid()}-{uuid4().hex[:8]}"


class Progress:
    """Latest reported progress; never decreases and stays below 100 until completion."""

    def __init__(self, value=5):
        self.value = value

    def report(self, value):
        self.value = max(self.value, min(int(value), 99))


@dataclass
class _Interruption:
    reason: str | None = None  # "trashed" or "lost", set by the keep-alive task


class Worker:
    def __init__(self, settings, sessions, storage, processor, *, worker_id=None, metadata=None):
        self.settings, self.sessions = settings, sessions
        self.storage, self.processor = storage, processor
        # Optional AI metadata step after completion (`MetadataExtractor`); it never raises.
        self.metadata = metadata
        self.worker_id = worker_id or default_worker_id()
        lease = settings.worker_lease_seconds
        self.heartbeat_seconds = min(lease / 3, 5.0)
        self.recovery_seconds = max(min(lease / 2, 30.0), settings.worker_poll_seconds)
        self._jobs: set[asyncio.Task] = set()

    # Main loop -------------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> None:
        """Process jobs until `stop` is set, then finish or release in-flight jobs."""
        logger.info(
            "worker_started worker_id=%s concurrency=%s",
            self.worker_id,
            self.settings.worker_concurrency,
        )
        recovery = asyncio.create_task(self._recovery_loop(stop))
        try:
            while not stop.is_set():
                free = self.settings.worker_concurrency - len(self._jobs)
                if free > 0:
                    for job in await self._claim(free):
                        task = asyncio.create_task(self._run_job(job))
                        self._jobs.add(task)
                        task.add_done_callback(self._jobs.discard)
                await self._wait(stop)
        finally:
            recovery.cancel()
            await self._drain()
            with suppress(asyncio.CancelledError):
                await recovery
            logger.info("worker_stopped worker_id=%s", self.worker_id)

    async def _wait(self, stop):
        """Sleep until the poll interval passes, a job finishes, or shutdown starts."""
        stopping = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait(
                {stopping, *self._jobs},
                timeout=self.settings.worker_poll_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            stopping.cancel()

    async def _drain(self):
        if not self._jobs:
            return
        _, pending = await asyncio.wait(
            set(self._jobs), timeout=self.settings.worker_shutdown_grace_seconds
        )
        for task in pending:
            task.cancel()  # Each job releases itself back to the queue when cancelled.
        await asyncio.gather(*pending, return_exceptions=True)

    async def _claim(self, limit) -> list[ClaimedJob]:
        try:
            async with self.sessions.begin() as session:
                claimed = []
                for item in await claimable_jobs(session, limit=limit):
                    job = await ProcessingRepository(session, item.workspace_id).claim(
                        item.document_id,
                        item.job_id,
                        worker_id=self.worker_id,
                        lease_seconds=self.settings.worker_lease_seconds,
                    )
                    if job is not None:
                        claimed.append(job)
            return claimed
        except Exception as error:  # The database may be briefly unavailable; poll again.
            logger.warning("claim_failed error=%s", type(error).__name__)
            return []

    # Crash recovery --------------------------------------------------------------------

    async def _recovery_loop(self, stop):
        while not stop.is_set():
            try:
                await self.recover_expired()
            except Exception as error:
                logger.warning("recovery_failed error=%s", type(error).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self.recovery_seconds)

    async def recover_expired(self) -> int:
        """Requeue (or fail, after too many claims) jobs whose worker stopped renewing them."""
        handled = 0
        async with self.sessions.begin() as session:
            for item in await expired_jobs(session):
                outcome = await ProcessingRepository(session, item.workspace_id).recover(
                    item.document_id, item.job_id, max_claims=self.settings.worker_max_claims
                )
                if outcome:
                    handled += 1
                    logger.warning("job_lease_expired job_id=%s outcome=%s", item.job_id, outcome)
        return handled

    # One job ---------------------------------------------------------------------------

    async def _run_job(self, job: ClaimedJob):
        logger.info("job_started job_id=%s", job.job_id)
        progress, interruption = Progress(), _Interruption()
        workdir = Path(tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=self.settings.worker_temp_path))
        work = asyncio.create_task(self._process(job, workdir, progress))
        keep_alive = asyncio.create_task(self._keep_alive(job, progress, work, interruption))
        try:
            try:
                async with asyncio.timeout(self.settings.worker_job_timeout_seconds):
                    result = await work
            finally:
                keep_alive.cancel()
                with suppress(asyncio.CancelledError):
                    await keep_alive
            if await self._complete(job, result) and self.metadata is not None:
                await self.metadata.suggest(job)  # The job is already completed and committed.
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():  # The worker is shutting down.
                await self._release(job, "shutdown")
                raise
            if interruption.reason == "trashed":
                await self._release(job, "trashed")
            else:
                logger.warning("job_abandoned job_id=%s reason=lease_lost", job.job_id)
        except TimeoutError:
            logger.warning("job_timed_out job_id=%s", job.job_id)
            await self._fail(job, "processing_failed")
        except PermanentError as error:
            logger.info("job_failed job_id=%s code=%s", job.job_id, error.code)
            await self._fail(job, error.code)
        except TransientError:
            logger.warning("job_retries_exhausted job_id=%s", job.job_id)
            await self._fail(job, "processing_failed")
        except NotFound:
            logger.info("job_gone job_id=%s", job.job_id)  # Purged while processing.
        except Exception as error:
            logger.error("job_crashed job_id=%s error=%s", job.job_id, type(error).__name__)
            await self._fail(job, "processing_failed")
        finally:
            work.cancel()
            await self._record_usage(job)
            await asyncio.to_thread(shutil.rmtree, workdir, ignore_errors=True)

    async def _record_usage(self, job):
        """Store what language model calls cost, whether the job succeeded or not."""
        if not job.llm_usage:
            return
        try:
            async with self.sessions.begin() as session:
                await ProcessingRepository(session, job.workspace_id).record_llm_usage(
                    job, list(job.llm_usage)
                )
        except Exception as error:  # Spending is bookkeeping; never fail the job over it.
            logger.warning("usage_not_saved job_id=%s error=%s", job.job_id, type(error).__name__)

    async def _process(self, job, workdir, progress) -> DocumentResult:
        source = workdir / "original"
        await asyncio.to_thread(self._copy_original, job.original_storage_key, source)
        return await self.processor.process(job, source, workdir, progress.report)

    def _copy_original(self, key, target):
        with self.storage.open(key) as original, open(target, "wb") as copy:
            shutil.copyfileobj(original, copy, 1024 * 1024)

    async def _keep_alive(self, job, progress, work, interruption):
        """Renew the lease; stop the work if the job was trashed or taken over."""
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            try:
                async with self.sessions.begin() as session:
                    state = await ProcessingRepository(session, job.workspace_id).heartbeat(
                        job.document_id,
                        job.job_id,
                        worker_id=self.worker_id,
                        progress=progress.value,
                        lease_seconds=self.settings.worker_lease_seconds,
                    )
            except NotFound:
                state = "lost"
            except Exception as error:  # Keep working; the lease covers short outages.
                logger.warning(
                    "heartbeat_failed job_id=%s error=%s", job.job_id, type(error).__name__
                )
                continue
            if state != "ok":
                interruption.reason = state
                work.cancel()
                return

    async def _complete(self, job, result: DocumentResult) -> bool:
        """Store the searchable PDF and commit the result; False if nothing was saved."""
        key = None
        if result.searchable_pdf is not None:
            key = await asyncio.to_thread(self._store_pdf, job, result.searchable_pdf)
        try:
            async with self.sessions.begin() as session:
                saved, replaced = await ProcessingRepository(session, job.workspace_id).complete(
                    job.document_id,
                    job.job_id,
                    worker_id=self.worker_id,
                    result=result,
                    searchable_pdf_key=key,
                )
        except BaseException as error:
            if key:
                await asyncio.to_thread(self._delete_file, key)
            if isinstance(error, PageCountMismatch):
                # Never drop stored pages (and their corrections) to fit a shorter result.
                logger.error("page_count_mismatch job_id=%s", job.job_id)
                raise PermanentError("processing_failed") from None
            raise
        if not saved:
            if key:
                await asyncio.to_thread(self._delete_file, key)
            await self._release(job, "trashed")  # No-op unless the document went to trash.
            return False
        if replaced:
            await asyncio.to_thread(self._delete_file, replaced)
        for page in result.pages:
            if page.truncated:
                logger.warning(
                    "page_text_truncated job_id=%s page=%s", job.job_id, page.page_number
                )
        logger.info("job_completed job_id=%s pages=%s", job.job_id, len(result.pages))
        return True

    def _store_pdf(self, job, path) -> str | None:
        try:
            with open(path, "rb") as pdf:
                return self.storage.save(pdf, max_bytes=2 * self.settings.max_upload_bytes).key
        except FileTooLarge:
            logger.warning("searchable_pdf_too_large job_id=%s", job.job_id)
            return None

    def _delete_file(self, key):
        try:
            self.storage.delete(key)
        except OSError as error:
            logger.warning("file_cleanup_failed error=%s", type(error).__name__)

    async def _fail(self, job, code):
        try:
            async with self.sessions.begin() as session:
                await ProcessingRepository(session, job.workspace_id).fail(
                    job.document_id, job.job_id, worker_id=self.worker_id, code=code
                )
        except NotFound:
            pass
        except Exception as error:  # The lease expires and recovery takes over.
            logger.warning("fail_not_saved job_id=%s error=%s", job.job_id, type(error).__name__)

    async def _release(self, job, reason):
        try:
            async with self.sessions.begin() as session:
                released = await ProcessingRepository(session, job.workspace_id).release(
                    job.document_id, job.job_id, worker_id=self.worker_id
                )
        except NotFound:
            return
        except Exception as error:
            logger.warning("release_failed job_id=%s error=%s", job.job_id, type(error).__name__)
            return
        if released:
            logger.info("job_released job_id=%s reason=%s", job.job_id, reason)
