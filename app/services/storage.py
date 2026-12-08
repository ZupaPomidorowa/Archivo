"""Private local storage. Client filenames are metadata, never filesystem paths."""

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import uuid4


@dataclass(frozen=True)
class StoredFile:
    key: str
    size_bytes: int
    content_hash: str


@dataclass(frozen=True)
class StorageEntry:
    """A file in storage: a published key, or a leftover partial write (`partial=True`)."""

    name: str
    size_bytes: int
    modified_at: float  # Unix time.
    partial: bool = False


KEY_PATTERN = re.compile(r"[0-9a-f]{32}")
PARTIAL_PATTERN = re.compile(r"\.[0-9a-f]{32}\.part")


class InvalidFile(ValueError):
    pass


class FileTooLarge(InvalidFile):
    pass


class FileStorage(Protocol):
    def save(self, source: BinaryIO, *, max_bytes: int) -> StoredFile: ...
    def open(self, key: str) -> BinaryIO: ...
    def delete(self, key: str) -> None: ...


class LocalFileStorage:
    def __init__(self, root: Path):
        self.root = root

    def _directory(self):
        return os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    @staticmethod
    def _validate(key):
        if not KEY_PATTERN.fullmatch(key):
            raise InvalidFile("Invalid storage key.")

    def entries(self):
        """Regular files this storage created (keys and partial writes); nothing else."""
        with os.scandir(self.root) as scan:
            for item in scan:
                partial = bool(PARTIAL_PATTERN.fullmatch(item.name))
                if not (partial or KEY_PATTERN.fullmatch(item.name)):
                    continue
                if not item.is_file(follow_symlinks=False):
                    continue
                info = item.stat(follow_symlinks=False)
                yield StorageEntry(item.name, info.st_size, info.st_mtime, partial)

    def delete_partial(self, name: str) -> None:
        """Remove a partial write left behind by a crashed `save`."""
        if not PARTIAL_PATTERN.fullmatch(name):
            raise InvalidFile("Invalid partial file name.")
        directory = self._directory()
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise InvalidFile("Storage object is not a regular file.")
            os.unlink(name, dir_fd=directory)
        except FileNotFoundError:
            return
        finally:
            os.close(directory)

    def save(self, source: BinaryIO, *, max_bytes: int) -> StoredFile:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive.")
        key = uuid4().hex
        temporary = f".{uuid4().hex}.part"
        directory = self._directory()
        partial_created = published = False
        try:
            fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=directory,
            )
            partial_created = True
            digest, size = hashlib.sha256(), 0
            with os.fdopen(fd, "wb") as output:
                while chunk := source.read(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise FileTooLarge("The file exceeds the upload limit.")
                    digest.update(chunk)
                    output.write(chunk)
                if not size:
                    raise InvalidFile("The file is empty.")
                output.flush()
                os.fsync(output.fileno())
            # Atomic publication without replacing an existing file, even on a UUID collision.
            os.link(
                temporary, key, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False
            )
            published = True
            os.unlink(temporary, dir_fd=directory)
            partial_created = False
            os.fsync(directory)
            return StoredFile(key, size, digest.hexdigest())
        except BaseException:
            if published:
                os.unlink(key, dir_fd=directory)
            if partial_created:
                os.unlink(temporary, dir_fd=directory)
            raise
        finally:
            os.close(directory)

    def open(self, key: str) -> BinaryIO:
        self._validate(key)
        directory = self._directory()
        try:
            fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                raise InvalidFile("Storage object is not a regular file.")
            return os.fdopen(fd, "rb")
        finally:
            os.close(directory)

    def delete(self, key: str) -> None:
        self._validate(key)
        directory = self._directory()
        try:
            try:
                info = os.stat(key, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return
            if not stat.S_ISREG(info.st_mode):
                raise InvalidFile("Storage object is not a regular file.")
            os.unlink(key, dir_fd=directory)
            os.fsync(directory)
        finally:
            os.close(directory)
