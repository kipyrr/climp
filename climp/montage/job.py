"""Plan a montage and render it in the background.

The job runs on its own thread and writes only to its own folder under
%LOCALAPPDATA%\\climp\\montages\\.work. It never opens clips.db, never touches
the upload worker's queue, and never writes to a clip: detection and
rendering only read the originals. ffmpeg runs below normal priority.

After a good render an optional ``finisher`` (climp/montage/finish.py) moves
montage.mp4 out of the work folder to its final name; the controller then
uploads it to Drive (never through clips.db).
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

from climp.montage.cuts import DEFAULT_AFTER_S, DEFAULT_BEFORE_S, CutList, cut_list
from climp.montage.render import Cancelled, Piece, render_montage

log = logging.getLogger(__name__)

MONTAGE_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "climp" / "montages"


@dataclass
class ClipPlan:
    path: Path
    kills: list[float]
    duration: float
    cuts: CutList

    @property
    def flagged(self) -> bool:
        return self.cuts.flagged


def plan_clip(path: Path, kills: Iterable[float], duration: float,
              before: float = DEFAULT_BEFORE_S, after: float = DEFAULT_AFTER_S) -> ClipPlan:
    kills = sorted(kills)
    return ClipPlan(Path(path), kills, duration, cut_list(kills, duration, before, after))


def plan_clips(paths: Sequence[Path], before: float = DEFAULT_BEFORE_S,
               after: float = DEFAULT_AFTER_S, detector=None) -> list[ClipPlan]:
    """Detect kills in each clip (read-only) and cut it. Slow: call off the UI thread."""
    if detector is None:
        from climp.montage.detect import detect as detector
    plans = []
    for p in paths:
        d = detector(p)
        plans.append(plan_clip(p, d.kills, d.duration, before, after))
    return plans


def pieces_for(plans: Sequence[ClipPlan]) -> list[Piece]:
    """Every cut of every clip, in montage order."""
    return [Piece(plan.path, s.start, s.end) for plan in plans for s in plan.cuts.segments]


@dataclass
class MontageJob:
    plans: Sequence[ClipPlan]
    work_root: Path = MONTAGE_DIR / ".work"
    use_nvenc: bool = True
    on_done: Callable[["MontageJob"], None] | None = None
    renderer: Callable[..., Path] = render_montage
    # Called on the job thread after a good render; returns the final path.
    finisher: Callable[["MontageJob"], Path] | None = None
    state: str = "queued"            # queued / rendering / saving / done / failed / cancelled
    done_pieces: int = 0
    total_pieces: int = 0
    result: Path | None = None
    error: str | None = None
    # Drive upload of the finished montage (set by the controller):
    # None (not tried) / uploading / uploaded / failed
    upload_state: str | None = None
    upload_done: int = 0
    upload_total: int = 0
    upload_error: str | None = None
    drive_link: str | None = None
    started_at: dt.datetime = field(default_factory=dt.datetime.now, init=False)
    work_dir: Path = field(init=False)
    _cancel: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _thread: threading.Thread | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.work_dir = Path(self.work_root) / self.started_at.strftime("%Y%m%d-%H%M%S")
        self.total_pieces = len(pieces_for(self.plans))

    def start(self) -> "MontageJob":
        self._thread = threading.Thread(target=self._run, name="climp-montage", daemon=True)
        self._thread.start()
        return self

    def cancel(self) -> None:
        self._cancel.set()

    def wait(self, timeout: float | None = None) -> bool:
        if self._thread is None:
            return False
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _progress(self, done: int, total: int) -> None:
        self.done_pieces, self.total_pieces = done, total

    def _run(self) -> None:
        self.state = "rendering"
        try:
            self.result = self.renderer(pieces_for(self.plans), self.work_dir,
                                        use_nvenc=self.use_nvenc, progress=self._progress,
                                        cancel=self._cancel.is_set)
            if self.finisher is not None:
                self.state = "saving"
                try:
                    self.result = self.finisher(self)
                except Exception as exc:
                    raise RuntimeError(f"rendered, but could not save the montage: {exc}") from exc
            self.state = "done"
            log.info("montage rendered: %s", self.result)
        except Cancelled:
            self.state = "cancelled"
        except Exception as exc:  # the job must never take Climp down
            self.state, self.error = "failed", str(exc)
            log.warning("montage failed", exc_info=True)
        finally:
            if self.on_done:
                try:
                    self.on_done(self)
                except Exception:
                    log.warning("montage on_done failed", exc_info=True)
