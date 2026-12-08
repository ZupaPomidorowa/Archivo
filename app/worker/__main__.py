"""`python -m app.worker`: run the background OCR worker until SIGTERM or Ctrl+C."""

import asyncio
import logging
import signal

from app.core.config import Settings
from app.core.database import create_database_engine, create_session_factory
from app.llm.assistant import create_job_assistant
from app.services.storage import LocalFileStorage
from app.worker.errors import WorkerSetupError
from app.worker.maintenance import remove_stale_scratch, run_account_expiry, run_maintenance
from app.worker.metadata import MetadataExtractor
from app.worker.processor import create_processor
from app.worker.runner import Worker

logger = logging.getLogger("ocr.worker")


async def serve(settings: Settings, processor) -> None:
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(remove_stale_scratch, settings)
    engine = create_database_engine(settings)
    try:
        sessions = create_session_factory(engine)
        storage = LocalFileStorage(settings.storage_path)
        # Server model, else each uploader's own OpenRouter key, else the development fake.
        assistant = create_job_assistant(settings, sessions)
        metadata = MetadataExtractor(settings, sessions, assistant)
        logger.info(
            "ai_metadata server=%s own_keys=on fallback=%s",
            assistant.server is not None,
            assistant.fallback is not None,
        )
        worker = Worker(settings, sessions, storage, processor, metadata=metadata)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(signum, stop.set)
        maintenance = asyncio.create_task(run_maintenance(settings, sessions, storage, stop))
        expiry = asyncio.create_task(run_account_expiry(settings, sessions, storage, stop))
        try:
            await worker.run(stop)
        finally:
            stop.set()
            await asyncio.gather(maintenance, expiry)
    finally:
        await engine.dispose()


def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if settings.processing_backend != "worker":
        logger.warning(
            "processing_backend_is_%s: set OCR_PROCESSING_BACKEND=worker for the API as well, "
            "or it will not queue jobs for this worker",
            settings.processing_backend,
        )
    try:
        processor = create_processor(settings)
    except WorkerSetupError as error:
        logger.error("worker_setup_failed: %s", error)
        raise SystemExit(2) from None
    asyncio.run(serve(settings, processor))


if __name__ == "__main__":
    main()
