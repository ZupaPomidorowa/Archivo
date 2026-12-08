import asyncio
import logging

from app.repositories.processing import ProcessingRepository
from app.services.exceptions import IntegrationUnavailable, NotFound

logger = logging.getLogger("ocr.development_processing")


class DevelopmentQueue:
    """Bounded in-process demo queue; deterministic text, no OCR or provider calls.

    `sessions` returns the session factory, which exists only once the app has started.
    """

    processing_mode = "development_fake"
    available = True

    def __init__(self, sessions, settings):
        if settings.environment == "production":
            raise ValueError("Development fake processing is disabled in production.")
        self.sessions, self.delay = sessions, settings.fake_processing_delay_seconds
        self.pending = asyncio.Queue(maxsize=100)
        self.jobs = set()
        self.workers = []
        self.closed = False

    async def start(self):
        self.workers = [asyncio.create_task(self._worker()) for _ in range(2)]

    def has_job(self, job_id):
        return any(item[2] == job_id for item in self.jobs)

    async def submit(self, *, workspace_id, document_id, job_id):
        if self.closed:
            raise IntegrationUnavailable()
        item = (workspace_id, document_id, job_id)
        if item in self.jobs:
            return
        try:
            self.pending.put_nowait(item)
        except asyncio.QueueFull:
            raise IntegrationUnavailable() from None
        self.jobs.add(item)

    async def _worker(self):
        while True:
            item = await self.pending.get()
            workspace_id, document_id, job_id = item
            try:
                async with self.sessions().begin() as session:
                    started = await ProcessingRepository(session, workspace_id).start_fake(
                        document_id, job_id
                    )
                if started:
                    await asyncio.sleep(self.delay)
                    async with self.sessions().begin() as session:
                        await ProcessingRepository(session, workspace_id).complete_fake(
                            document_id, job_id
                        )
            except asyncio.CancelledError:
                await self._fail(item, interrupted=True)
                raise
            except NotFound:
                pass  # A purged document/job must not be recreated.
            except Exception:
                logger.warning("development_job_failed job_id=%s", job_id)
                await self._fail(item)
            finally:
                self.jobs.discard(item)
                self.pending.task_done()

    async def _fail(self, item, *, interrupted=False):
        try:
            async with self.sessions().begin() as session:
                await ProcessingRepository(session, item[0]).fail_fake(
                    item[1], item[2], interrupted=interrupted
                )
        except NotFound:
            pass
        except Exception:
            logger.error("development_job_recovery_required job_id=%s", item[2])

    async def close(self):
        self.closed = True
        for task in self.workers:
            task.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        while not self.pending.empty():
            item = self.pending.get_nowait()
            await self._fail(item, interrupted=True)
            self.jobs.discard(item)
            self.pending.task_done()
