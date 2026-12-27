"""Local single-user storage. A read, including an empty first launch, never creates a file."""

import fcntl
import os
import stat
import sys
import tempfile
from pathlib import Path

from ..domain.saved_memory import HintBook

MAX_BYTES = 128 * 1024


class HintFile:
    def __init__(self, directory: Path):
        self.directory = directory
        self.path = directory / "hints.json"

    @classmethod
    def local(cls):
        base = "Library/Application Support" if sys.platform == "darwin" else ".local/share"
        return cls(Path.home() / base / "Doppio" / "Memory")

    def _check_directory(self):
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Memory directory must be private")

    def load(self) -> HintBook:
        try:
            self._check_directory()
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return HintBook()
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
                or info.st_size > MAX_BYTES
            ):
                raise PermissionError("Unsafe memory file")
            data = source.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Memory file too large")
            return HintBook.model_validate_json(data)

    def replace(self, previous: HintBook, updated: HintBook) -> None:
        data = updated.model_dump_json().encode()
        if len(data) > MAX_BYTES:
            raise ValueError("Memory file too large")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_directory()
        lock = os.open(
            self.directory / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
        )
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.load() != previous:
                raise ValueError("Memory changed")
            fd, tmp = tempfile.mkstemp(dir=self.directory)
            try:
                with os.fdopen(fd, "wb") as target:
                    target.write(data)
                    target.flush()
                    os.fsync(fd)
                os.replace(tmp, self.path)
            finally:
                Path(tmp).unlink(missing_ok=True)
        finally:
            os.close(lock)
