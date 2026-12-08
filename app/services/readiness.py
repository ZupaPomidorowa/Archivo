import asyncio
from pathlib import Path
from tempfile import TemporaryFile

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.schemas.system import ReadinessChecks, ReadinessResponse


async def database_is_available(engine: AsyncEngine, timeout_seconds: float) -> bool:
    try:
        async with asyncio.timeout(timeout_seconds), engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        return True
    except Exception:
        # Report only availability; connection exceptions can contain credentials.
        return False


def storage_is_available(path: Path) -> bool:
    try:
        # Exercise real I/O rather than relying on permission bits alone.
        with TemporaryFile(dir=path) as probe:
            probe.write(b"ready")
            probe.seek(0)
            return probe.read() == b"ready"
    except OSError:
        return False


async def check_readiness(
    engine: AsyncEngine, storage_path: Path, timeout_seconds: float
) -> ReadinessResponse:
    database_ready, storage_ready = await asyncio.gather(
        database_is_available(engine, timeout_seconds),
        asyncio.to_thread(storage_is_available, storage_path),
    )
    return ReadinessResponse(
        status="ready" if database_ready and storage_ready else "not_ready",
        checks=ReadinessChecks(
            database="available" if database_ready else "unavailable",
            storage="available" if storage_ready else "unavailable",
        ),
    )
