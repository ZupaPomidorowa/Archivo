"""Background housekeeping that runs next to the worker loop.

- Every `OCR_WORKER_MAINTENANCE_INTERVAL_SECONDS` (default 3600, 0 = off):
  - purge trash whose 30-day restore window has ended (`TrashPurgeService`);
  - report stored files no document references. They are only logged, never deleted here:
    removing them is an explicit admin action (`python -m app.cli sweep-storage --delete`).
- At startup: remove scratch folders left by crashed workers (worker temporaries only, never
  user data).
"""

import asyncio
import logging
import shutil
import tempfile
import time
from contextlib import suppress
from pathlib import Path

from app.services.account import AccountService
from app.services.storage_sweep import StorageSweepService
from app.services.trash import TrashPurgeService

logger = logging.getLogger("ocr.worker")

SCRATCH_PREFIX = "ocr-job-"


async def maintenance_cycle(purge: TrashPurgeService, sweep: StorageSweepService) -> None:
    """One round; a failing part is logged and does not stop the other."""
    try:
        purged = await purge.purge_all_expired()
        if purged:
            logger.info("maintenance_trash_purged count=%s", purged)
    except Exception as error:
        logger.error("maintenance_purge_failed error=%s", type(error).__name__)
    try:
        report = await sweep.find_orphans()
        if report.count:
            logger.warning(
                "storage_orphans_found count=%s bytes=%s: review with "
                "`python -m app.cli sweep-storage`, remove with --delete",
                report.count,
                report.size_bytes,
            )
    except Exception as error:
        logger.error("maintenance_orphan_check_failed error=%s", type(error).__name__)


async def run_maintenance(settings, sessions, storage, stop: asyncio.Event) -> None:
    interval = settings.worker_maintenance_interval_seconds
    if interval <= 0:
        return
    purge, sweep = TrashPurgeService(sessions, storage), StorageSweepService(sessions, storage)
    while not stop.is_set():
        await maintenance_cycle(purge, sweep)
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), interval)


async def run_account_expiry(settings, sessions, storage, stop: asyncio.Event) -> None:
    """Delete temporary accounts, with their files, once they are older than the lifetime."""
    lifetime = settings.temporary_account_lifetime_seconds
    if lifetime <= 0:
        return
    accounts = AccountService(sessions, storage)
    while not stop.is_set():
        try:
            await accounts.purge_expired_temporary(
                max_age_seconds=lifetime, permanent_emails=settings.permanent_emails
            )
        except Exception as error:  # The database may be briefly unavailable; try again.
            logger.error("account_expiry_failed error=%s", type(error).__name__)
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), settings.temporary_account_sweep_seconds)


def remove_stale_scratch(settings) -> int:
    """Delete `ocr-job-*` folders older than the job timeout; no live job can be that old."""
    root = Path(settings.worker_temp_path or tempfile.gettempdir())
    cutoff = time.time() - settings.worker_job_timeout_seconds
    removed = 0
    try:
        candidates = list(root.glob(f"{SCRATCH_PREFIX}*"))
    except OSError:
        return 0
    for folder in candidates:
        try:
            if folder.is_symlink() or not folder.is_dir() or folder.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        shutil.rmtree(folder, ignore_errors=True)
        removed += 1
    if removed:
        logger.info("stale_scratch_removed count=%s", removed)
    return removed
