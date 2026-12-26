"""Optional reading position. Never write document contents to the local cache."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

ZOOM_LEVELS = (50, 60, 70, 80, 90, 100, 110, 125, 150, 175, 200, 250, 300, 350, 400)


@dataclass(frozen=True)
class ViewState:
    """Page-local PDF coordinates at the top center of the visible canvas."""
    page: int
    x: float
    y: float
    zoom: int

    @classmethod
    def decode(cls, data: object) -> ViewState | None:
        # The view is a hint. Malformed optional metadata must never prevent
        # recovery of a valid manuscript and its comments.
        if not isinstance(data, dict):
            return None
        page, zoom = data.get("page"), data.get("zoom")
        x, y = data.get("x"), data.get("y")
        if type(page) is not int or page < 0 or type(zoom) is not int or zoom not in ZOOM_LEVELS:
            return None
        if not all(type(n) in (float, int) and abs(n) <= 10_000_000 and math.isfinite(n)
                   for n in (x, y)):
            return None
        return cls(page, x, y, zoom)


def cache_path(work: Path) -> Path | None:
    """Keep separate positions for different copies and revisions of a file."""
    try:
        info = work.stat()
        identity = (os.path.normcase(os.path.abspath(work)), info.st_size, info.st_mtime_ns)
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
        folder = Path(base) if base else Path.home() / ".cache"
        return folder / "ReviewPapers" / "views" / (key + ".json")
    except (OSError, RuntimeError):
        return None


def load_local(path: Path | None) -> ViewState | None:
    if path is None:
        return None
    try:
        with path.open("rb") as file:
            return ViewState.decode(json.loads(file.read(1024)))
    except (OSError, ValueError, RecursionError):
        return None


def remember_local(path: Path | None, view: ViewState | None) -> None:
    # Saving a reading position must never change an .rps or block exit on
    # a read-only profile. Write atomically in case two windows close together.
    if path is None or view is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
        name = Path(temp.name)
        try:
            with temp:
                json.dump(asdict(view), temp)
            name.replace(path)
        finally:
            name.unlink(missing_ok=True)
    except OSError:
        pass
