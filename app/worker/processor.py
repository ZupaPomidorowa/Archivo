"""The processing step the worker runs for each claimed job (Strategy pattern).

The runner owns claiming, leases, storage, and persistence; a processor only turns an original
file into page results and an optional searchable PDF. Tests use a fake processor; the real
one (`app/worker/ocr.py`, wrapped in `app/worker/retry.py`) runs ocrmypdf and Tesseract.
"""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from app.services.processing_results import ClaimedJob, DocumentResult

logger = logging.getLogger("ocr.worker")

ProgressReporter = Callable[[int], None]


class DocumentProcessor(Protocol):
    async def process(
        self, job: ClaimedJob, source: Path, workdir: Path, report: ProgressReporter
    ) -> DocumentResult:
        """Process `source` (a private copy of the original) using `workdir` for scratch files.

        Call `report` with a percentage at meaningful stages. Raise `PermanentError` when the
        document itself is the problem and `TransientError` when a retry may succeed. Must
        stop promptly when cancelled, including any subprocesses it started.
        """
        ...


def create_processor(settings) -> DocumentProcessor:
    """Check the OCR tools and build the production processor; raises `WorkerSetupError`."""
    from app.worker.handwriting import create_neural_engines
    from app.worker.ocr import OcrProcessor
    from app.worker.retry import RetryingProcessor
    from app.worker.tools import check_tools

    version = check_tools(settings)
    neural = create_neural_engines(settings)
    logger.info(
        "ocr_processor_ready ocrmypdf=%s languages=%s deskew=%s clean=%s neural=%s",
        version,
        "+".join(settings.supported_ocr_languages),
        settings.ocr_deskew,
        settings.ocr_clean,
        "+".join(engine.model_id for engine in neural) or "none",
    )
    return RetryingProcessor(OcrProcessor(settings, neural=neural))
