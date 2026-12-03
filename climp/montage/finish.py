"""After the render: save the montage under its real name, upload it, tidy up.

- ``publish`` moves ``.work\\<stamp>\\montage.mp4`` to
  ``%LOCALAPPDATA%\\climp\\montages\\Montage YYYY-MM-DD HHMM.mp4`` (never
  overwriting: a second montage in the same minute gets " (2)"), then removes
  that job's work folder (the rendered pieces).
- ``upload_file`` sends the montage to the "Game Clips" Drive folder with its
  own Drive client. It is separate from clips.db and the upload worker: no row,
  no retry budget, and retention never deletes it (retention only deletes
  files it finds in clips.db).
- ``clean_work`` removes leftover work folders (failed or cancelled renders)
  older than a day; a finished montage.mp4 still in one (rendered before
  chunk 4, or whose save failed) is first moved to the montages folder under
  its real name. ``cap_thumbs`` keeps the thumbnail cache to 1000 files.
- ``reveal`` opens the montages folder in Explorer with the file selected.

Every delete here is limited to Climp's own montages folder: a work folder
must sit directly in ``.work`` and be named like ``20261203-015001``, a
thumbnail must be a .png directly in ``.thumbs``. Nothing here reads or writes
the clips folder; ``publish`` refuses a montages folder inside it.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Iterable

from climp.montage.job import MONTAGE_DIR, MontageJob

log = logging.getLogger(__name__)

WORK_DIR_NAME = ".work"
THUMB_DIR_NAME = ".thumbs"
WORK_KEEP_HOURS = 24.0
MAX_THUMBS = 1000
_WORK_NAME = re.compile(r"^\d{8}-\d{6}$")

Progress = Callable[[int, int], None]


def _inside(child: Path, parent: Path) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


# --- the final file -------------------------------------------------------------


def final_name(when: dt.datetime) -> str:
    return f"Montage {when:%Y-%m-%d %H%M}.mp4"


def free_path(folder: Path, name: str) -> Path:
    """``folder/name``, or ``name (2)``, ``(3)``... if that is taken."""
    path = Path(folder) / name
    stem, suffix = path.stem, path.suffix
    n = 2
    while path.exists():
        path = Path(folder) / f"{stem} ({n}){suffix}"
        n += 1
    return path


def remove_work_dir(path: Path, work_root: Path) -> bool:
    """Delete one render work folder. Refuses anything that is not one."""
    path, work_root = Path(path), Path(work_root)
    if path.is_symlink() or not path.is_dir():
        return False
    if path.resolve().parent != work_root.resolve() or not _WORK_NAME.match(path.name):
        log.warning("not a montage work folder, left alone: %s", path)
        return False
    try:
        shutil.rmtree(path)
        return True
    except OSError:
        log.warning("could not remove montage work folder %s", path, exc_info=True)
        return False


def publish(job: MontageJob, out_dir: Path = MONTAGE_DIR, clips_root: Path | None = None,
            when: dt.datetime | None = None) -> Path:
    """Move the rendered montage to its final name; return the new path."""
    src = Path(job.result) if job.result else None
    if src is None or not src.is_file():
        raise FileNotFoundError(f"rendered montage missing: {src}")
    out_dir = Path(out_dir)
    if clips_root is not None and _inside(out_dir, clips_root):
        raise ValueError(f"refusing to save a montage inside the clips folder: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = free_path(out_dir, final_name(when or job.started_at))
    try:
        os.replace(src, dst)           # same drive: a rename, nothing copied
    except OSError:
        shutil.move(str(src), str(dst))
    log.info("montage saved: %s", dst)
    remove_work_dir(job.work_dir, Path(job.work_root))
    return dst


# --- tidying ----------------------------------------------------------------------


def _newest_mtime(folder: Path) -> float:
    newest = folder.stat().st_mtime
    for p in folder.rglob("*"):
        try:
            newest = max(newest, p.stat().st_mtime)
        except OSError:
            pass
    return newest


def rescue_montage(work_dir: Path, out_dir: Path) -> Path | None:
    """Move a finished montage.mp4 out of an old work folder, named by the folder's time."""
    src = Path(work_dir) / "montage.mp4"
    if not src.is_file():
        return None
    try:
        when = dt.datetime.strptime(Path(work_dir).name, "%Y%m%d-%H%M%S")
    except ValueError:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = free_path(out_dir, final_name(when))
    os.replace(src, dst)
    log.info("kept a finished montage from an old work folder: %s", dst)
    return dst


def clean_work(work_root: Path = MONTAGE_DIR / WORK_DIR_NAME, keep_hours: float = WORK_KEEP_HOURS,
               active: Iterable[Path] = (), now: float | None = None) -> list[Path]:
    """Remove work folders untouched for ``keep_hours``. Never an active one.

    A finished montage.mp4 inside one is moved to the montages folder (the
    parent of ``work_root``) first; if that fails the folder is left alone.
    """
    work_root = Path(work_root)
    if not work_root.is_dir():
        return []
    now = time.time() if now is None else now
    keep = {Path(a).resolve() for a in active}
    removed = []
    for child in sorted(work_root.iterdir()):
        if not child.is_dir() or not _WORK_NAME.match(child.name) or child.resolve() in keep:
            continue
        try:
            age_h = (now - _newest_mtime(child)) / 3600
        except OSError:
            continue
        if age_h < keep_hours:
            continue
        try:
            rescue_montage(child, work_root.parent)
        except OSError:
            log.warning("could not keep the montage in %s; folder left alone", child, exc_info=True)
            continue
        if remove_work_dir(child, work_root):
            removed.append(child)
    if removed:
        log.info("removed %d old montage work folder(s)", len(removed))
    return removed


def cap_thumbs(thumb_dir: Path = MONTAGE_DIR / THUMB_DIR_NAME, max_files: int = MAX_THUMBS) -> int:
    """Keep the newest ``max_files`` thumbnails; delete the rest. Returns how many went."""
    thumb_dir = Path(thumb_dir)
    if not thumb_dir.is_dir():
        return 0
    thumbs = []
    for p in thumb_dir.glob("*.png"):
        try:
            if p.is_file() and not p.is_symlink():
                thumbs.append((p.stat().st_mtime, p))
        except OSError:
            pass
    thumbs.sort(reverse=True)
    gone = 0
    for _mtime, p in thumbs[max_files:]:
        try:
            p.unlink()
            gone += 1
        except OSError:
            pass
    return gone


# --- Drive ------------------------------------------------------------------------


def upload_file(path: Path, client, folder_id: str, progress: Progress | None = None) -> dict:
    """Upload one file to a Drive folder in chunks. Returns Drive's metadata."""
    upload = client.build_upload(Path(path), folder_id)
    if upload.request is None:
        return upload.completed
    response = None
    while response is None:
        status, response = upload.request.next_chunk(num_retries=3)
        if status is not None and progress:
            progress(int(status.resumable_progress), int(status.total_size))
    return response


# --- Explorer ---------------------------------------------------------------------


def reveal(target: Path | None, folder: Path = MONTAGE_DIR, opener=None) -> None:
    """Open the montages folder; with an existing file, select it in Explorer."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if opener is not None:
        opener(target if target is not None and Path(target).is_file() else folder)
        return
    if target is not None and Path(target).is_file() and os.name == "nt":
        subprocess.Popen(["explorer", f"/select,{Path(target)}"])  # noqa: S603,S607
    elif os.name == "nt":
        os.startfile(folder)  # noqa: S606 - Climp's own folder
    else:
        subprocess.Popen(["xdg-open", str(folder)])  # noqa: S603,S607


# --- the whole step, as the controller uses it --------------------------------------


def _length(seconds: float) -> str:
    seconds = max(0, round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class MontageFinisher:
    """Save, upload, report, tidy. Built by main.py with the real Drive and status board.

    ``client_factory`` returns an authorised DriveClient of its own (the upload
    worker's client is not shared across threads); ``folder_id`` returns the
    Game Clips folder id or None when not signed in. Without them nothing is
    uploaded. ``reporter`` is status.report.
    """

    def __init__(self, out_dir: Path = MONTAGE_DIR,
                 clips_root: Callable[[], Path | None] | None = None,
                 client_factory: Callable[[], object] | None = None,
                 folder_id: Callable[[], str | None] | None = None,
                 reporter: Callable[..., None] | None = None,
                 opener=None) -> None:
        self.out_dir = Path(out_dir)
        self._clips_root = clips_root or (lambda: None)
        self._client_factory = client_factory
        self._folder_id = folder_id or (lambda: None)
        self._reporter = reporter
        self._opener = opener

    @property
    def work_root(self) -> Path:
        return self.out_dir / WORK_DIR_NAME

    @property
    def thumb_dir(self) -> Path:
        return self.out_dir / THUMB_DIR_NAME

    @property
    def can_upload(self) -> bool:
        return self._client_factory is not None

    def save(self, job: MontageJob) -> Path:
        """The job's finisher: runs on the job thread right after the render."""
        try:
            root = self._clips_root()
        except Exception:
            root = None
        return publish(job, self.out_dir, root)

    def upload(self, job: MontageJob) -> None:
        """Upload a finished montage. Sets the job's upload_* fields; never raises."""
        if job.state != "done" or job.result is None or not self.can_upload:
            return
        job.upload_state, job.upload_error, job.drive_link = "uploading", None, None
        job.upload_done, job.upload_total = 0, Path(job.result).stat().st_size

        def progress(done: int, total: int) -> None:
            job.upload_done, job.upload_total = done, total

        try:
            folder = self._folder_id()
            if not folder:
                raise RuntimeError("not signed in to Google")
            meta = upload_file(Path(job.result), self._client_factory(), folder, progress)
            job.drive_link = meta.get("webViewLink") or None
            job.upload_done = job.upload_total
            job.upload_state = "uploaded"
            log.info("montage uploaded to Drive: %s", meta.get("id"))
        except Exception as exc:  # the montage is safe on disk either way
            job.upload_state, job.upload_error = "failed", str(exc) or type(exc).__name__
            log.warning("montage upload failed", exc_info=True)

    def report(self, job: MontageJob) -> None:
        """One line on the K.I.P.S. status board. Cancelled montages say nothing."""
        if self._reporter is None:
            return
        name = Path(job.result).name if job.result else "montage"
        length = _length(sum(p.cuts.duration for p in job.plans))
        if job.state == "failed":
            line = ("failed", f"Montage failed: {job.error}")
        elif job.state != "done":
            return
        elif job.upload_state == "uploaded":
            line = ("ok", f"Montage uploaded to Drive: {name} ({length})")
        elif job.upload_state == "failed":
            line = ("failed", f"Montage saved, Drive upload failed: {job.upload_error}")
        else:
            line = ("ok", f"Montage saved: {name} ({length})")
        try:
            self._reporter(*line)
        except Exception:
            log.debug("montage status report failed", exc_info=True)

    def tidy(self, active: Iterable[Path] = ()) -> None:
        try:
            clean_work(self.work_root, active=active)
            cap_thumbs(self.thumb_dir)
        except Exception:
            log.warning("montage tidy-up failed", exc_info=True)

    def reveal(self, target: Path | None = None) -> None:
        reveal(target, self.out_dir, self._opener)
