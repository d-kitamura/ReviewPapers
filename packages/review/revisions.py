"""Detect stale .rps saves without changing the archive or locking it during editing."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
from typing import BinaryIO


class SaveConflict(Exception):
    """The destination is no longer the revision this window opened."""


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _digest(stream: BinaryIO) -> bytes:
    stream.seek(0)
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.digest()


@dataclass(frozen=True)
class WorkRevision:
    name: str
    digest: bytes | None

    @classmethod
    def loaded(cls, path: Path, stream: BinaryIO) -> WorkRevision:
        # Hash the handle used by ZipFile, not a second open of the same path.
        return cls(_key(path), _digest(stream))

    @classmethod
    def current(cls, path: Path) -> WorkRevision:
        try:
            with path.open("rb") as stream:
                return cls.loaded(path, stream)
        except FileNotFoundError:
            return cls(_key(path), None)

    def matches_path(self, path: Path) -> bool:
        return self.name == _key(path)

    def verify(self, path: Path) -> None:
        if self != self.current(path):
            raise SaveConflict(f"{path.name} は変更または移動されました。")


@contextmanager
def save_guard(path: Path):
    """Serialize the final compare and replace across local ReviewPapers windows.

    A stable, empty lock file outside the manuscript folder survives crashes.
    The OS releases the lock on close. Never unlink a lock while another window
    may already have opened it. This is not a distributed sync service lock.
    """
    base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    folder = (Path(base) if base else Path.home() / ".cache") / "ReviewPapers" / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(os.fsencode(_key(path.resolve()))).hexdigest()
    with (folder / (name + ".lock")).open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SaveConflict(f"{path.name} は別の画面で保存中です。") from exc
        yield
