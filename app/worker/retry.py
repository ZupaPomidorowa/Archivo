"""Retrying transient failures inside the job (Decorator around a `DocumentProcessor`).

A killed subprocess or a temporary resource shortage is retried after 5 s, then 20 s, each
time in a fresh scratch folder. Permanent errors are never retried. If the last attempt
also fails, `TransientError` reaches the runner, which fails the job with
`processing_failed`.
"""

import asyncio
import logging
import shutil
from collections.abc import Sequence
from pathlib import Path

from app.services.processing_results import ClaimedJob, DocumentResult
from app.worker.errors import TransientError

logger = logging.getLogger("ocr.worker")

RETRY_DELAYS_SECONDS = (5.0, 20.0)


class RetryingProcessor:
    def __init__(self, inner, delays: Sequence[float] = RETRY_DELAYS_SECONDS):
        self.inner, self.delays = inner, tuple(delays)

    async def process(self, job: ClaimedJob, source: Path, workdir: Path, report) -> DocumentResult:
        attempts = len(self.delays) + 1
        for attempt in range(1, attempts + 1):
            folder = workdir / f"attempt-{attempt}"
            await asyncio.to_thread(folder.mkdir)
            try:
                return await self.inner.process(job, source, folder, report)
            except (TransientError, MemoryError):
                if attempt == attempts:
                    raise TransientError() from None
                delay = self.delays[attempt - 1]
                logger.warning(
                    "job_transient_error job_id=%s attempt=%s retry_in=%ss",
                    job.job_id,
                    attempt,
                    delay,
                )
            await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")
