"""Turn one clip's kill times into the cuts the montage keeps.

Pure: no I/O, no ffmpeg. Each kill keeps ``before`` seconds ahead of it and
``after`` seconds behind it. Windows that overlap, or sit closer than
MERGE_GAP_S apart, become one cut, so a multi-kill plays as one moment instead
of stuttering. Everything is clamped to the clip. A clip with no kills keeps
its last NO_KILL_TAIL_S seconds and is flagged, so the window can say so.
"""

from __future__ import annotations

from typing import Iterable, NamedTuple

DEFAULT_BEFORE_S = 2.0
DEFAULT_AFTER_S = 1.0
NO_KILL_TAIL_S = 5.0
MERGE_GAP_S = 0.5      # a jump shorter than this looks like a glitch, not a cut
MIN_SEGMENT_S = 0.1    # anything shorter is not worth a cut


class Segment(NamedTuple):
    start: float
    end: float

    @property
    def duration(self) -> float:
        return self.end - self.start


class CutList(NamedTuple):
    segments: tuple[Segment, ...]
    flagged: bool          # True: no kills found, kept the clip's tail

    @property
    def duration(self) -> float:
        return round(sum(s.duration for s in self.segments), 3)


def _r(x: float) -> float:
    return round(x, 3)


def cut_list(kills: Iterable[float], duration: float,
             before: float = DEFAULT_BEFORE_S, after: float = DEFAULT_AFTER_S,
             merge_gap: float = MERGE_GAP_S) -> CutList:
    """Merged (start, end) segments, in order, for one clip."""
    if before < 0 or after < 0 or merge_gap < 0:
        raise ValueError("before, after and merge_gap must be >= 0")
    if duration <= 0:
        return CutList((), True)

    times = sorted({float(k) for k in kills if 0 <= float(k) <= duration})
    if not times:
        return CutList((Segment(_r(max(0.0, duration - NO_KILL_TAIL_S)), _r(duration)),), True)

    merged: list[list[float]] = []
    for k in times:
        start, end = max(0.0, k - before), min(duration, k + after)
        if merged and start - merged[-1][1] <= merge_gap:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    segments = tuple(Segment(_r(s), _r(e)) for s, e in merged if e - s >= MIN_SEGMENT_S)
    if not segments:  # only possible with before = after = 0
        return CutList((Segment(_r(max(0.0, duration - NO_KILL_TAIL_S)), _r(duration)),), True)
    return CutList(segments, False)
