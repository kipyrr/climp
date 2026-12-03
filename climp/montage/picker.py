"""The logic behind the "Make a montage..." window, kept apart from the widgets.

Nothing here imports tkinter, so all of it is tested without a display:

- ``list_clips`` lists the clips folder, newest first, with the date and time
  ShadowPlay writes into each file name.
- ``make_thumb`` grabs one frame per clip with ffmpeg into a cache under
  %LOCALAPPDATA%\\climp\\montages\\.thumbs. It never writes next to a clip.
- ``MontageSession`` holds what Kip has picked: the clips, the detected kills
  and which of them he unticked. By default (``auto``, chunk 5) Climp decides
  the timing, order, what to leave out and the length (climp/montage/auto.py)
  and explains it on the review screen. Unticking "Automatic" falls back to
  Kip's own order and the two sliders. Re-planning never runs detection again.
- ``detect_all`` is the slow part, run by the window on a worker thread.
- ``MontageController`` is shared by the tray and the window: at most one
  window and one render at a time, and the tray's "Montage: rendering n/m".
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from climp.montage import auto
from climp.montage.cuts import DEFAULT_AFTER_S, DEFAULT_BEFORE_S
from climp.montage.job import MONTAGE_DIR, ClipPlan, MontageJob, pieces_for, plan_clip
from climp.montage.render import BELOW_NORMAL, NO_WINDOW

log = logging.getLogger(__name__)

THUMB_DIR = MONTAGE_DIR / ".thumbs"
THUMB_WIDTH = 160
THUMB_HEIGHT = 90
THUMB_AT_S = 3.0          # a frame a few seconds in, past any fade from black
SLIDER_MAX_S = 5.0
SLIDER_STEP_S = 0.1

# ShadowPlay: "Marvel Rivals 2026.12.02 - 00.00.46.03.DVR.mp4"
_NAME_TIME = re.compile(r"(\d{4})\.(\d{2})\.(\d{2}) - (\d{2})\.(\d{2})\.(\d{2})")


# --- the clip list ----------------------------------------------------------


def time_from_name(name: str) -> dt.datetime | None:
    m = _NAME_TIME.search(name)
    if not m:
        return None
    try:
        return dt.datetime(*(int(g) for g in m.groups()))
    except ValueError:
        return None


@dataclass(frozen=True)
class ClipEntry:
    path: Path
    when: dt.datetime
    from_name: bool        # False: no time in the name, the file's own time is used
    size: int
    mtime_ns: int

    @property
    def label(self) -> str:
        w = self.when
        text = f"{w:%a %b} {w.day}, {w:%Y}   {w:%I:%M:%S %p}"
        if not self.from_name:
            text += f"   {self.path.stem}"
        return text


def list_clips(root: Path) -> list[ClipEntry]:
    """Every .mp4 under ``root``, newest first. Reads names and sizes only."""
    root = Path(root)
    entries = []
    if not root.is_dir():
        return entries
    for p in root.rglob("*.mp4"):
        if p.name.startswith(".") or ".part" in p.name:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        when = time_from_name(p.name)
        entries.append(ClipEntry(p, when or dt.datetime.fromtimestamp(st.st_mtime),
                                 when is not None, st.st_size, st.st_mtime_ns))
    entries.sort(key=lambda e: (e.when, e.path.name), reverse=True)
    return entries


# --- thumbnails -------------------------------------------------------------


def thumb_path(entry: ClipEntry, cache_dir: Path = THUMB_DIR) -> Path:
    """Named after the clip's path, size and time, so an edited clip gets a new one."""
    key = f"{entry.path}|{entry.size}|{entry.mtime_ns}"
    return Path(cache_dir) / f"{hashlib.sha1(key.encode()).hexdigest()[:16]}.png"


def thumb_command(src: Path, dst: Path, at: float, ffmpeg: str = "ffmpeg") -> list[str]:
    """One frame, scaled to a 16:9 box. The clip appears only after ``-i``."""
    vf = (f"scale={THUMB_WIDTH}:{THUMB_HEIGHT}:force_original_aspect_ratio=decrease,"
          f"pad={THUMB_WIDTH}:{THUMB_HEIGHT}:(ow-iw)/2:(oh-ih)/2")
    return [ffmpeg, "-v", "error", "-nostdin", "-y", "-ss", f"{at:.3f}", "-i", str(src),
            "-map", "0:v:0", "-frames:v", "1", "-vf", vf, str(dst)]


def _run_quiet(cmd: list[str]) -> None:
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL, "creationflags": NO_WINDOW | BELOW_NORMAL,
                "timeout": 60}
    if os.name != "nt":
        kw["preexec_fn"] = lambda: os.nice(10)
    subprocess.run(cmd, **kw)


def _inside(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


def make_thumb(entry: ClipEntry, cache_dir: Path = THUMB_DIR, ffmpeg: str = "ffmpeg",
               runner: Callable[[list[str]], None] = _run_quiet) -> Path | None:
    """The cached thumbnail for ``entry``, made if missing. None if ffmpeg could not."""
    cache_dir = Path(cache_dir)
    if _inside(cache_dir, entry.path.parent):
        raise ValueError(f"refusing to write thumbnails into the clips folder: {cache_dir}")
    dst = thumb_path(entry, cache_dir)
    if dst.exists():
        return dst
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.png")
    for at in (THUMB_AT_S, 0.0):          # a clip shorter than THUMB_AT_S has no frame there
        try:
            runner(thumb_command(entry.path, tmp, at, ffmpeg))
        except Exception:
            log.debug("thumbnail failed for %s", entry.path, exc_info=True)
        if tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, dst)
            return dst
    return None


# --- formatting ---------------------------------------------------------------


def fmt_kill(t: float) -> str:
    """32.14 -> '0:32.1'"""
    t = max(0.0, round(t, 1))
    return f"{int(t // 60)}:{t % 60:04.1f}"


def fmt_length(seconds: float) -> str:
    """22.7 -> '22.7 s', 83.4 -> '1:23.4'"""
    seconds = max(0.0, round(seconds, 1))
    if seconds < 60:
        return f"{seconds:.1f} s"
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def snap_slider(value: float) -> float:
    v = min(max(float(value), 0.0), SLIDER_MAX_S)
    return round(round(v / SLIDER_STEP_S) * SLIDER_STEP_S, 1)


# --- detection (worker thread) ------------------------------------------------


@dataclass(frozen=True)
class Found:
    kills: tuple[float, ...]
    duration: float
    error: str | None = None
    loudness: tuple[float, ...] | None = None
    spectate: tuple[tuple[float, float], ...] = ()
    spectate_kills: tuple[float, ...] = ()


def detect_all(paths: Sequence[Path], detector=None,
               progress: Callable[[int, int, Path], None] | None = None,
               cancel: Callable[[], bool] | None = None) -> dict[Path, Found]:
    """Run kill detection on each clip. Slow and read-only: call off the UI thread.

    Pure apart from the detector: returns results instead of touching a
    session, so the UI thread stays the only one that changes window state.
    A clip that cannot be read comes back with ``error`` set instead of
    stopping the rest.
    """
    if detector is None:
        from climp.montage.detect import detect as detector
    out: dict[Path, Found] = {}
    total = len(paths)
    for i, p in enumerate(paths):
        if cancel and cancel():
            break
        try:
            d = detector(p)
            loud = getattr(d, "loudness", None)
            out[Path(p)] = Found(
                tuple(sorted(float(k) for k in d.kills)), float(d.duration),
                loudness=tuple(loud) if loud else None,
                spectate=tuple((float(a), float(b)) for a, b in getattr(d, "spectate", ()) or ()),
                spectate_kills=tuple(float(k) for k in getattr(d, "spectate_kills", ()) or ()))
        except Exception as exc:
            log.warning("kill detection failed for %s", p, exc_info=True)
            out[Path(p)] = Found((), 0.0, f"{type(exc).__name__}: {exc}"[:200])
        if progress:
            progress(i + 1, total, Path(p))
    return out


# --- what Kip has picked ------------------------------------------------------


@dataclass(frozen=True)
class ReviewRow:
    path: Path
    kills: tuple[tuple[float, bool], ...]    # (time, kept)
    flagged: bool
    note: str | None
    cut_count: int
    seconds: float
    error: str | None = None
    notes: tuple[str, ...] = ()              # automatic mode: what Climp decided and why
    role: str | None = None                  # automatic mode: "hook" / "ending"


class MontageSession:
    """Order, sliders and kill choices. Touched only from the UI thread.

    ``auto`` (the default) lets Climp decide everything; the sliders and the
    order list only matter when Kip turns it off.
    """

    def __init__(self, before: float = DEFAULT_BEFORE_S, after: float = DEFAULT_AFTER_S,
                 auto: bool = True) -> None:
        self.order: list[Path] = []
        self.before = snap_slider(before)
        self.after = snap_slider(after)
        self.found: dict[Path, Found] = {}
        self.dropped: dict[Path, set[float]] = {}
        self.auto = bool(auto)

    def set_auto(self, on: bool) -> bool:
        changed, self.auto = bool(on) != self.auto, bool(on)
        return changed

    # order
    def is_selected(self, path: Path) -> bool:
        return Path(path) in self.order

    def toggle(self, path: Path) -> bool:
        """Tick or untick a clip. Ticked clips go to the end of the order."""
        path = Path(path)
        if path in self.order:
            self.order.remove(path)
            return False
        self.order.append(path)
        return True

    def remove(self, path: Path) -> None:
        if Path(path) in self.order:
            self.order.remove(Path(path))

    def move(self, path: Path, delta: int) -> bool:
        """Up (-1) or down (+1). False when already at that end."""
        i = self.order.index(Path(path))
        return self.move_to(i, i + delta)

    def move_to(self, src: int, dst: int) -> bool:
        if not (0 <= src < len(self.order)) or not (0 <= dst < len(self.order)) or src == dst:
            return False
        self.order.insert(dst, self.order.pop(src))
        return True

    # sliders
    def set_before(self, value: float) -> bool:
        new = snap_slider(value)
        changed, self.before = new != self.before, new
        return changed

    def set_after(self, value: float) -> bool:
        new = snap_slider(value)
        changed, self.after = new != self.after, new
        return changed

    # detection results
    def needs_detection(self) -> list[Path]:
        return [p for p in self.order if p not in self.found]

    def add_found(self, results: dict[Path, Found]) -> None:
        self.found.update({Path(p): f for p, f in results.items()})

    def set_kill(self, path: Path, t: float, keep: bool) -> None:
        dropped = self.dropped.setdefault(Path(path), set())
        (dropped.discard if keep else dropped.add)(t)

    def kept_kills(self, path: Path) -> list[float]:
        dropped = self.dropped.get(Path(path), set())
        return [k for k in self.found[Path(path)].kills if k not in dropped]

    # plans
    def ready(self) -> list[Path]:
        """Clips in order that have been read successfully."""
        return [p for p in self.order if p in self.found and not self.found[p].error]

    def auto_montage(self) -> auto.AutoMontage:
        """What Climp would make from the ticked clips, with its reasons."""
        items = []
        for p in self.ready():
            f = self.found[p]
            items.append(auto.ClipInput(p, tuple(self.kept_kills(p)), f.duration, f.loudness,
                                        f.spectate, found=len(f.kills),
                                        spectate_kills=len(f.spectate_kills)))
        return auto.build(items)

    def plans(self) -> list[ClipPlan]:
        """Re-planned from the stored kills: no detection runs here."""
        if self.auto:
            return [ClipPlan(c.path, list(c.cuts.kills), self.found[c.path].duration, c.cuts)
                    for c in self.auto_montage().clips]
        return [plan_clip(p, self.kept_kills(p), self.found[p].duration, self.before, self.after)
                for p in self.ready()]

    def summary(self) -> str | None:
        """Automatic mode: one line on what Climp decided (None in manual mode)."""
        if not self.auto:
            return None
        m = self.auto_montage()
        text = f"Climp's plan: {m.summary}."
        if m.trims:
            text += "  Trimmed to fit: " + "; ".join(m.trims) + "."
        return text

    def total_seconds(self) -> float:
        return round(sum(piece.seconds for piece in pieces_for(self.plans())), 3)

    def review(self) -> list[ReviewRow]:
        if self.auto:
            return self._auto_review()
        rows = []
        for p in self.order:
            f = self.found.get(p)
            if f is None:
                continue
            if f.error:
                rows.append(ReviewRow(p, (), True, "could not be read - left out", 0, 0.0, f.error))
                continue
            dropped = self.dropped.get(p, set())
            plan = plan_clip(p, self.kept_kills(p), f.duration, self.before, self.after)
            note = None
            if plan.flagged:
                note = ("no kills found - last 5 s kept" if not f.kills
                        else "all kills unticked - last 5 s kept")
            rows.append(ReviewRow(p, tuple((k, k not in dropped) for k in f.kills), plan.flagged,
                                  note, len(plan.cuts.segments), plan.cuts.duration))
        return rows

    def _auto_review(self) -> list[ReviewRow]:
        """Rows in Climp's montage order, then the clips it left out, then unreadable ones."""
        m = self.auto_montage()

        def kills_of(p: Path) -> tuple[tuple[float, bool], ...]:
            dropped = self.dropped.get(p, set())
            return tuple((k, k not in dropped) for k in self.found[p].kills)

        rows = [ReviewRow(c.path, kills_of(c.path), False, None, len(c.cuts.cuts), c.seconds,
                          notes=tuple(c.notes), role=c.role) for c in m.clips]
        rows += [ReviewRow(p, kills_of(p), True, why, 0, 0.0) for p, why in m.left_out]
        for p in self.order:
            f = self.found.get(p)
            if f is not None and f.error:
                rows.append(ReviewRow(p, (), True, "could not be read - left out", 0, 0.0, f.error))
        return rows


# --- shared by the tray and the window -----------------------------------------


class MontageController:
    """One window and one render at a time. Safe to call from any thread."""

    def __init__(self, job_factory: Callable[..., MontageJob] = MontageJob,
                 finisher=None) -> None:
        self._job_factory = job_factory
        # climp.montage.finish.MontageFinisher, or None (no save/upload step)
        self.finisher = finisher
        self._lock = threading.Lock()
        self._window_open = False
        self.raise_requested = threading.Event()
        self.job: MontageJob | None = None
        self.on_finished: Callable[[MontageJob], None] | None = None
        self.on_uploaded: Callable[[MontageJob], None] | None = None
        self._upload_thread: threading.Thread | None = None

    # window
    def open_window(self, launch: Callable[[], None], thread: bool = True) -> bool:
        """Run ``launch`` (which shows the window and blocks until it closes).

        If the window is already open, asks it to come to the front instead and
        returns False: never two windows.
        """
        with self._lock:
            if self._window_open:
                self.raise_requested.set()
                return False
            self._window_open = True
            self.raise_requested.clear()

        def body() -> None:
            try:
                launch()
            except Exception:
                log.exception("montage window failed")
            finally:
                with self._lock:
                    self._window_open = False

        if thread:
            threading.Thread(target=body, name="climp-montage-window", daemon=True).start()
        else:
            body()
        return True

    @property
    def window_open(self) -> bool:
        return self._window_open

    # render
    @property
    def busy(self) -> bool:
        job = self.job
        return job is not None and job.state in ("queued", "rendering", "saving")

    def start(self, plans: Sequence[ClipPlan], **kwargs) -> MontageJob:
        with self._lock:
            if self.busy:
                raise RuntimeError("a montage is already rendering")
            if not pieces_for(plans):
                raise ValueError("nothing to render")
            if self.finisher is not None:
                kwargs.setdefault("finisher", self.finisher.save)
                kwargs.setdefault("work_root", self.finisher.work_root)
            self.job = self._job_factory(list(plans), on_done=self._finished, **kwargs)
        self.job.start()
        return self.job

    def cancel(self) -> None:
        if self.job is not None:
            self.job.cancel()

    def _finished(self, job: MontageJob) -> None:
        """On the job thread, once the render has ended one way or another."""
        fin = self.finisher
        will_upload = job.state == "done" and fin is not None and fin.can_upload
        if fin is not None:
            fin.tidy(active=[job.work_dir])
        if will_upload:
            job.upload_state = "uploading"
        if self.on_finished:
            self.on_finished(job)
        if will_upload:
            self._upload(job)          # on this (the job's) thread; reports when it ends
        elif fin is not None:
            fin.report(job)

    # Drive upload: after the render, on its own thread, never with clips.db
    @property
    def can_retry_upload(self) -> bool:
        job = self.job
        return (job is not None and getattr(job, "upload_state", None) == "failed"
                and self.finisher is not None
                and not self.uploading)

    @property
    def uploading(self) -> bool:
        t = self._upload_thread
        return t is not None and t.is_alive()

    def retry_upload(self) -> bool:
        with self._lock:
            if not self.can_retry_upload:
                return False
            job = self.job
        threading.Thread(target=self._upload, args=(job,), name="climp-montage-upload",
                         daemon=True).start()
        return True

    def _upload(self, job: MontageJob) -> None:
        self._upload_thread = threading.current_thread()
        try:
            self.finisher.upload(job)
            self.finisher.report(job)
        finally:
            if self.on_uploaded:
                try:
                    self.on_uploaded(job)
                except Exception:
                    log.warning("montage on_uploaded failed", exc_info=True)

    @property
    def last_montage(self) -> Path | None:
        """The finished montage's path, if the last render finished."""
        job = self.job
        if job is not None and job.state == "done" and job.result is not None:
            return Path(job.result)
        return None

    def reveal(self) -> None:
        """Open the montages folder, selecting the last montage if there is one."""
        if self.finisher is not None:
            self.finisher.reveal(self.last_montage)

    def status_text(self) -> str | None:
        """The tray's line. None when no montage has run since Climp started."""
        job = self.job
        if job is None:
            return None
        if job.state == "queued":
            return "Montage: starting..."
        if job.state == "rendering":
            return f"Montage: rendering {job.done_pieces}/{job.total_pieces}"
        if job.state == "saving":
            return "Montage: saving..."
        if job.state == "done":
            up = getattr(job, "upload_state", None)
            if up == "uploading":
                pct = int(100 * job.upload_done / job.upload_total) if job.upload_total else 0
                return f"Montage: uploading to Drive {pct}%"
            if up == "uploaded":
                return "Montage: done, in Drive"
            if up == "failed":
                return "Montage: done, Drive upload failed"
            return "Montage: done"
        return {"failed": "Montage: failed",
                "cancelled": "Montage: cancelled"}.get(job.state, f"Montage: {job.state}")
