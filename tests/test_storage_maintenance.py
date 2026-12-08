"""Helpers that need no database: storage listing, scratch cleanup, CLI report."""

import io
import os
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.cli import main, print_orphans
from app.services.storage import InvalidFile, LocalFileStorage, StorageEntry
from app.services.storage_sweep import OrphanReport
from app.worker.maintenance import SCRATCH_PREFIX, remove_stale_scratch


@pytest.fixture
def storage(tmp_path):
    root = tmp_path / "documents"
    root.mkdir()
    return LocalFileStorage(root)


def test_entries_lists_keys_and_partial_writes_only(storage):
    key = storage.save(io.BytesIO(b"data"), max_bytes=10).key
    partial = f".{uuid4().hex}.part"
    (storage.root / partial).write_bytes(b"x")
    (storage.root / "notes.txt").write_text("not a key")
    (storage.root / uuid4().hex).mkdir()  # A directory with a key-like name.
    (storage.root / uuid4().hex).symlink_to(storage.root / key)
    entries = {entry.name: entry for entry in storage.entries()}
    assert set(entries) == {key, partial}
    assert entries[key].size_bytes == 4 and not entries[key].partial
    assert entries[partial].partial


def test_delete_partial_only_accepts_partial_names(storage):
    partial = f".{uuid4().hex}.part"
    (storage.root / partial).write_bytes(b"x")
    storage.delete_partial(partial)
    storage.delete_partial(partial)  # Already gone: no error.
    assert not (storage.root / partial).exists()
    for name in ("../escape.part", uuid4().hex, "notes.txt"):
        with pytest.raises(InvalidFile):
            storage.delete_partial(name)


def make_scratch(root, name, hours_old):
    folder = root / name
    folder.mkdir()
    (folder / "original").write_bytes(b"x")
    old = time.time() - hours_old * 3600
    os.utime(folder, (old, old))
    return folder


def test_stale_scratch_folders_are_removed(tmp_path):
    settings = SimpleNamespace(worker_temp_path=tmp_path, worker_job_timeout_seconds=3600)
    stale = make_scratch(tmp_path, f"{SCRATCH_PREFIX}old", 2)
    fresh = make_scratch(tmp_path, f"{SCRATCH_PREFIX}new", 0)
    unrelated = make_scratch(tmp_path, "someone-else", 5)
    (tmp_path / f"{SCRATCH_PREFIX}link").symlink_to(unrelated)
    assert remove_stale_scratch(settings) == 1
    assert not stale.exists() and fresh.exists() and unrelated.exists()


def report(*entries):
    return OrphanReport(tuple(entries))


def test_cli_report_lists_files_and_deletes_nothing(capsys):
    entry = StorageEntry("a" * 32, 2048, 0.0)
    partial = StorageEntry(f".{'b' * 32}.part", 10, 0.0, partial=True)
    print_orphans(report(entry, partial), 0, delete=False, grace_hours=24)
    out = capsys.readouterr().out
    assert "2 unreferenced file(s)" in out and "a" * 32 in out and "partial upload" in out
    assert "Nothing was deleted" in out and "--delete" in out


def test_cli_report_after_deleting(capsys):
    print_orphans(report(StorageEntry("a" * 32, 1, 0.0)), 1, delete=True, grace_hours=24)
    assert "Deleted 1 file(s)." in capsys.readouterr().out
    print_orphans(report(), 0, delete=False, grace_hours=24)
    assert "No unreferenced files older than 24 hour(s)." in capsys.readouterr().out


def test_cli_rejects_a_too_short_grace_period():
    with pytest.raises(SystemExit, match="at least 1"):
        main(["sweep-storage", "--grace-hours", "0.5"])
