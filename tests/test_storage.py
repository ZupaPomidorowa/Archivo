import hashlib
import io
import os
import stat
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.config import PROJECT_ROOT, Settings
from app.services.storage import FileTooLarge, InvalidFile, LocalFileStorage


def test_streamed_storage_roundtrip_and_idempotent_delete(tmp_path):
    storage = LocalFileStorage(tmp_path)
    data = b"private document" * 100000
    saved = storage.save(io.BytesIO(data), max_bytes=len(data))
    assert saved.content_hash == hashlib.sha256(data).hexdigest()
    assert saved.size_bytes == len(data)
    assert len(saved.key) == 32
    assert stat.S_IMODE((tmp_path / saved.key).stat().st_mode) == 0o600
    with storage.open(saved.key) as source:
        assert source.read() == data
    storage.delete(saved.key)
    storage.delete(saved.key)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "key", ["../secret", "/etc/passwd", ".hidden", "originals/a", "a\\b", "a\x00b", "A" * 32]
)
def test_storage_rejects_client_paths(tmp_path, key):
    storage = LocalFileStorage(tmp_path)
    for action in (storage.open, storage.delete):
        with pytest.raises(InvalidFile):
            action(key)


@pytest.mark.parametrize("data,limit,error", [(b"", 100, InvalidFile), (b"123", 2, FileTooLarge)])
def test_rejected_file_leaves_no_partial_file(tmp_path, data, limit, error):
    with pytest.raises(error):
        LocalFileStorage(tmp_path).save(io.BytesIO(data), max_bytes=limit)
    assert list(tmp_path.iterdir()) == []


def test_reader_failure_and_publication_collision_cleanup(tmp_path, monkeypatch):
    class BrokenStream:
        def read(self, size):
            raise OSError("read failed")

    storage = LocalFileStorage(tmp_path)
    with pytest.raises(OSError):
        storage.save(BrokenStream(), max_bytes=100)
    assert list(tmp_path.iterdir()) == []
    existing = uuid4()
    (tmp_path / existing.hex).write_bytes(b"original")
    values = iter([existing, uuid4()])
    monkeypatch.setattr("app.services.storage.uuid4", lambda: next(values))
    with pytest.raises(FileExistsError):
        storage.save(io.BytesIO(b"replacement"), max_bytes=100)
    assert (tmp_path / existing.hex).read_bytes() == b"original"
    assert len(list(tmp_path.iterdir())) == 1


def test_storage_rejects_symlinks_and_nonregular_files(tmp_path):
    storage = LocalFileStorage(tmp_path)
    target = tmp_path / "private"
    target.write_bytes(b"private")
    link = tmp_path / uuid4().hex
    link.symlink_to(target)
    with pytest.raises(OSError):
        storage.open(link.name)
    with pytest.raises(InvalidFile):
        storage.delete(link.name)
    fifo = tmp_path / uuid4().hex
    os.mkfifo(fifo)
    with pytest.raises(InvalidFile):
        storage.open(fifo.name)
    assert target.read_bytes() == b"private"


@pytest.mark.parametrize("field", ["storage_path", "mail_sink_path"])
@pytest.mark.parametrize(
    "path", [PROJECT_ROOT, PROJECT_ROOT / "frontend", PROJECT_ROOT / "frontend" / "private"]
)
def test_private_storage_cannot_overlap_public_frontend(field, path):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: path})
