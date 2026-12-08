"""Finding (and, only on request, deleting) stored files that no document references.

Files become orphans when a process stops between writing a file and committing the row
that references it (an upload, or a worker's searchable PDF), or when deleting a file fails
after its document was purged. They are never removed automatically: the worker only reports
them, and `python -m app.cli sweep-storage --delete` removes them on purpose.

Files younger than the grace period are ignored, since an upload or a worker result may still
be on its way to the database.
"""

import asyncio
import logging
import time
from dataclasses import dataclass

from sqlalchemy import select

from app.models import Document
from app.services.storage import StorageEntry

logger = logging.getLogger("ocr.storage")

DEFAULT_GRACE_SECONDS = 24 * 3600
QUERY_BATCH = 500


@dataclass(frozen=True)
class OrphanReport:
    files: tuple[StorageEntry, ...]

    @property
    def count(self) -> int:
        return len(self.files)

    @property
    def size_bytes(self) -> int:
        return sum(entry.size_bytes for entry in self.files)


class StorageSweepService:
    """System-level maintenance like `TrashPurgeService`: it looks across all workspaces."""

    def __init__(self, sessions, storage, *, grace_seconds: float = DEFAULT_GRACE_SECONDS):
        self.sessions, self.storage, self.grace_seconds = sessions, storage, grace_seconds

    async def find_orphans(self) -> OrphanReport:
        entries = await asyncio.to_thread(list, self.storage.entries())
        cutoff = time.time() - self.grace_seconds
        old = [entry for entry in entries if entry.modified_at < cutoff]
        keys = [entry.name for entry in old if not entry.partial]
        referenced = await self._referenced(keys)
        orphans = [entry for entry in old if entry.partial or entry.name not in referenced]
        return OrphanReport(tuple(sorted(orphans, key=lambda entry: entry.modified_at)))

    async def delete_orphans(self, report: OrphanReport) -> int:
        """Delete the reported files that are still unreferenced; returns how many were removed."""
        keys = [entry.name for entry in report.files if not entry.partial]
        referenced = await self._referenced(keys)  # Checked again right before deleting.
        removed = 0
        for entry in report.files:
            if entry.name in referenced:
                continue
            try:
                if entry.partial:
                    await asyncio.to_thread(self.storage.delete_partial, entry.name)
                else:
                    await asyncio.to_thread(self.storage.delete, entry.name)
            except OSError as error:
                logger.warning("orphan_delete_failed error=%s", type(error).__name__)
                continue
            removed += 1
        logger.info("storage_orphans_deleted count=%s", removed)
        return removed

    async def _referenced(self, keys: list[str]) -> set[str]:
        found: set[str] = set()
        async with self.sessions() as session:
            for start in range(0, len(keys), QUERY_BATCH):
                batch = keys[start : start + QUERY_BATCH]
                rows = await session.execute(
                    select(
                        Document.original_storage_key, Document.searchable_pdf_storage_key
                    ).where(
                        Document.original_storage_key.in_(batch)
                        | Document.searchable_pdf_storage_key.in_(batch)
                    )
                )
                for original, searchable in rows:
                    found.update(key for key in (original, searchable) if key)
        return found
