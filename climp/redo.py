"""Redo: re-make an earlier clip with the current edit and upload it again.

Ways in, all ending in redo() below:
  * the tray's "Redo a clip..." item (a file picker),
  * redo.py at the repo root:  python redo.py 2026.11.30
  * any tool that drops a request into <app dir>/redo.txt, one clip per line.

Nothing is edited here. The old edit is deleted and the row goes back to
ready; the normal upload worker then re-runs the edit (prepare_clip finds no
edited file, so it makes a fresh one) and uploads the result as a new Drive
file. One code path for editing and uploading, and a redo still waits while
you are gaming like any other upload. The earlier upload stays in Drive:
nothing here deletes anything from Drive.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from climp.db import UPLOADING, Db

log = logging.getLogger(__name__)

REQUEST_FILE = "redo.txt"


def edit_dir() -> Path:
    # Same place prepare_clip writes to (climp.uploader.EDIT_DIR). Not imported
    # from there so the redo.py script stays light enough to start instantly.
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "climp" / "edited"


def is_original(path: Path) -> bool:
    return path.suffix.lower() == ".mp4" and not path.stem.lower().endswith("_tiktok")


def find_clips(clips_root: Path, query: str) -> list[Path]:
    """Originals in clips_root whose name contains query (case-insensitive).

    A full path, or an exact file name, matches only itself.
    """
    query = query.strip().strip('"')
    p = Path(query)
    if p.is_absolute():
        return [p] if p.is_file() else []
    exact = clips_root / query
    if exact.is_file():
        return [exact]
    q = query.lower()
    return sorted(
        f for f in clips_root.glob("*.mp4") if is_original(f) and q in f.name.lower()
    )


def add_requests(app_dir: Path, clips: list[Path]) -> Path:
    """Append clips to the request file for the running climp to pick up."""
    req = Path(app_dir) / REQUEST_FILE
    req.parent.mkdir(parents=True, exist_ok=True)
    with req.open("a", encoding="utf-8") as f:
        for c in clips:
            f.write(f"{c}\n")
    return req


def take_requests(app_dir: Path) -> list[str]:
    """Read and clear the request file. Renamed first so a write in progress is not lost."""
    req = Path(app_dir) / REQUEST_FILE
    if not req.exists():
        return []
    taking = req.with_name(REQUEST_FILE + ".taking")
    try:
        req.replace(taking)
    except OSError:
        return []  # being written right now; the next pass gets it
    try:
        lines = taking.read_text(encoding="utf-8-sig").splitlines()
    finally:
        taking.unlink(missing_ok=True)
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


def redo(db: Db, src: Path) -> str:
    """Delete the old edit of src and queue it to be edited and uploaded again."""
    src = Path(src)
    if not src.is_file():
        log.warning("redo: no such clip: %s", src)
        return "missing"
    if db.state_for_path(src) == UPLOADING:
        log.info("redo: %s is uploading right now; ask again when it finishes", src.name)
        return "busy"

    # Old edit first, then the queue: the other way round, the worker could
    # claim the row in between, find the old edit and upload it again.
    stem = src.stem + "_tiktok"
    for name in (f"{stem}.mp4", f"{stem}.part.mp4", f"{stem}.srt"):
        try:
            (edit_dir() / name).unlink(missing_ok=True)
        except OSError:
            log.warning("redo: could not remove old edit %s", name, exc_info=True)

    outcome = db.requeue_for_redo(src)
    log.info("redo %s: %s", outcome, src.name)
    return outcome


def process_requests(db: Db, app_dir: Path, clips_root: Path) -> int:
    """Handle everything in the request file. Returns how many were queued."""
    queued = 0
    for line in take_requests(app_dir):
        matches = find_clips(clips_root, line)
        if len(matches) != 1:
            log.warning(
                "redo request %r matched %d clips; skipped (use the full file name)",
                line, len(matches),
            )
            continue
        if redo(db, matches[0]) in ("requeued", "added", "queued"):
            queued += 1
    return queued
