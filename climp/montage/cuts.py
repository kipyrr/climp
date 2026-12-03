"""Turn one clip's kill times into the cuts the montage keeps.

Pure: no I/O, no ffmpeg. Each kill keeps ``before`` seconds ahead of it and
``after`` seconds behind it. Windows that overlap, or sit closer than
MERGE_GAP_S apart, become one cut, so a multi-kill plays as one moment instead
of stuttering. Everything is clamped to the clip. A clip with no kills keeps
its last NO_KILL_TAIL_S seconds and is flagged, so the window can say so.

That is the manual path (the two sliders). Since chunk 5 the default is
``auto_cuts`` below: Climp picks every lead-in, tail and join itself.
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


# --- automatic pacing (chunk 5) -----------------------------------------------
#
# Climp decides the timing itself; ``cut_list`` above stays as the manual
# override (the two sliders). The rules Kip confirmed on Dec 3:
#
# - Every kill keeps its own lead-in, and nothing earlier in the clip can
#   shorten it. A kill whose fight started earlier gets a longer lead-in,
#   back to where the fight got loud, up to MAX_LEAD_S.
# - Kills about JOIN_S (9 s) apart or closer play as ONE continuous piece if
#   the stretch between them is active. A quiet stretch (QUIET_SPLIT_S or
#   more with the game quiet) splits them even inside 9 s. Very busy gaps may
#   stretch the join to JOIN_BUSY_S; calm ones shrink it to JOIN_CALM_S.
# - Two separate cuts from the same clip are "quicker" than a jump between
#   clips: the earlier one ends INNER_TAIL_S after its kill and the dead time
#   is dropped. Only the clip's last cut gets the full TAIL_S.
# - Nothing from a spectate span (Kip dead, someone else's view) is shown.
#
# "Active" and "quiet" come from the clip's own game-audio loudness, relative
# to that clip (its percentiles), so a loud map and a quiet one both work.
# With no audio, kills within JOIN_S join and every lead-in is BASE_LEAD_S.

BASE_LEAD_S = 1.5
MAX_LEAD_S = 4.0
TAIL_S = 0.7
INNER_TAIL_S = 0.35
MIN_TAIL_S = 0.2            # tightest tail when the montage runs long
JOIN_S = 9.0
JOIN_BUSY_S = 11.0
JOIN_CALM_S = 7.0
QUIET_SPLIT_S = 4.0
QUIET_SPLIT_TIGHT_S = 2.0   # when the montage runs long
LOUD_PCT = 75               # louder than 75% of the clip = fighting
QUIET_PCT = 35              # quieter than 65% of the clip = nothing going on
FIGHT_GAP_S = 0.7           # a fight may go quiet this long and still be one fight
SMOOTH_S = 0.5
BUSY_SHARE = 0.6
CALM_SHARE = 0.25


class Activity(NamedTuple):
    """Per-sample flags from a clip's loudness curve."""
    loud: tuple[bool, ...]
    quiet: tuple[bool, ...]
    fps: float

    def _i(self, t: float) -> int:
        return int(round(t * self.fps))

    def share_loud(self, a: float, b: float) -> float:
        seg = self.loud[max(0, self._i(a)):max(0, self._i(b))]
        return sum(seg) / len(seg) if seg else 0.0

    def longest_quiet(self, a: float, b: float) -> float:
        best = run = 0
        for q in self.quiet[max(0, self._i(a)):max(0, self._i(b))]:
            run = run + 1 if q else 0
            best = max(best, run)
        return best / self.fps

    def fight_start(self, kill: float, base: float, cap: float) -> float:
        """Earliest time before ``kill - base`` that is still the same loud fight."""
        start = kill - base
        i = self._i(start)
        lo = self._i(kill - cap)
        gap_max = int(round(FIGHT_GAP_S * self.fps))
        gap = 0
        j = min(i, len(self.loud))
        while j > max(0, lo):
            j -= 1
            if self.loud[j]:
                start, gap = j / self.fps, 0
            else:
                gap += 1
                if gap > gap_max:
                    break
        return start


def activity_from_loudness(db, fps: float = 10.0) -> Activity | None:
    """Loud/quiet flags relative to the clip itself. None without a usable curve."""
    vals = [float(v) for v in (db or ())]
    if len(vals) < fps * 3:
        return None
    w = max(1, int(round(SMOOTH_S * fps)))
    half = w // 2
    smooth = []
    for i in range(len(vals)):
        seg = vals[max(0, i - half):i - half + w] or vals[i:i + 1]
        smooth.append(sum(seg) / len(seg))
    ordered = sorted(smooth)

    def pct(p: float) -> float:
        return ordered[min(len(ordered) - 1, int(p / 100 * len(ordered)))]

    loud_at, quiet_at = pct(LOUD_PCT), pct(QUIET_PCT)
    if loud_at - quiet_at < 1.0:          # flat curve (silence, constant music): no signal
        return None
    return Activity(tuple(v >= loud_at for v in smooth), tuple(v <= quiet_at for v in smooth), fps)


class Cut(NamedTuple):
    """One continuous piece Climp keeps, with why."""
    start: float
    end: float
    kills: tuple[float, ...]
    leads: tuple[float, ...]       # lead-in of each kill (seconds before it)
    note: str

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def segment(self) -> Segment:
        return Segment(_r(self.start), _r(self.end))


class AutoCuts(NamedTuple):
    """Drop-in for CutList (``segments``, ``flagged``, ``duration``) plus reasons."""
    cuts: tuple[Cut, ...]
    flagged: bool                  # True: no kills, nothing kept

    @property
    def segments(self) -> tuple[Segment, ...]:
        return tuple(c.segment for c in self.cuts)

    @property
    def duration(self) -> float:
        return round(sum(s.duration for s in self.segments), 3)

    @property
    def kills(self) -> tuple[float, ...]:
        return tuple(k for c in self.cuts for k in c.kills)


def _blocked_between(blocked, a: float, b: float) -> bool:
    return any(s < b and e > a for s, e in blocked)


def auto_cuts(kills: Iterable[float], duration: float, activity: Activity | None = None,
              blocked: Iterable[tuple[float, float]] = (), base_lead: float = BASE_LEAD_S,
              max_lead: float = MAX_LEAD_S, tail: float = TAIL_S,
              inner_tail: float = INNER_TAIL_S, quiet_split: float = QUIET_SPLIT_S
              ) -> AutoCuts:
    """Climp's own cuts for one clip. Pure. A clip with no kills keeps nothing."""
    blocked = sorted((float(a), float(b)) for a, b in blocked)
    times = sorted({round(float(k), 3) for k in kills if 0 <= float(k) <= duration})
    if duration <= 0 or not times:
        return AutoCuts((), True)

    # 1. each kill's own lead-in, never touched by another kill
    leads = []
    for k in times:
        start = k - base_lead
        if activity is not None:
            start = min(start, activity.fight_start(k, base_lead, max_lead))
        start = max(0.0, start)
        for s, e in blocked:                 # never start inside the respawn screen
            if s < k and e > start:
                start = max(start, min(e, k))
        leads.append(k - start)

    # 2. which neighbours play as one continuous piece
    groups: list[list[int]] = [[0]]
    why: list[str] = [""]
    for i in range(1, len(times)):
        a, b = times[i - 1], times[i]
        gap = b - a
        limit, reason = JOIN_S, ""
        if activity is not None:
            share = activity.share_loud(a, b)
            if share >= BUSY_SHARE:
                limit = JOIN_BUSY_S
            elif share <= CALM_SHARE:
                limit = JOIN_CALM_S
        overlap = (b - leads[i]) - (a + inner_tail) < MERGE_GAP_S
        quiet = activity.longest_quiet(a, b) if activity is not None else 0.0
        if _blocked_between(blocked, a, b):
            join = False
            reason = "split: Kip respawned in between" if gap <= limit else ""
        elif overlap:
            join = True
        elif gap <= limit and quiet < quiet_split:
            join = True
        else:
            join = False
            if gap <= limit:
                reason = f"split: {quiet:.0f} s of nothing between kills"
        if join:
            groups[-1].append(i)
        else:
            groups.append([i])
            why.append(reason)

    # 3. pieces: first kill's lead-in to the last kill plus a tail
    cuts = []
    for n, g in enumerate(groups):
        ks = tuple(times[i] for i in g)
        ls = tuple(round(leads[i], 2) for i in g)
        last = n == len(groups) - 1
        end = min(duration, ks[-1] + (tail if last else inner_tail))
        for s, e in blocked:                 # stop before the respawn screen
            if ks[-1] < s < end:
                end = max(ks[-1] + 0.1, s)
        start = ks[0] - ls[0]
        parts = []
        if len(ks) > 1:
            parts.append(f"{len(ks)} kills in {ks[-1] - ks[0]:.1f} s kept as one piece")
        if ls[0] > base_lead + 0.2:
            parts.append(f"longer lead-in ({ls[0]:.1f} s): the fight started earlier")
        if why[n]:
            parts.append(why[n])
        cuts.append(Cut(start, end, ks, ls, "; ".join(parts)))

    cuts = [c for c in cuts if c.end - c.start >= MIN_SEGMENT_S]
    return AutoCuts(tuple(cuts), not cuts)


def strength(cuts: AutoCuts) -> tuple[int, int, float]:
    """How strong a clip is for the montage: kills, then the tightest burst.

    (kill count, most kills inside any 10 s window, minus the average gap
    between neighbouring kills) -- bigger is stronger.
    """
    ks = sorted(cuts.kills)
    if not ks:
        return (0, 0, 0.0)
    burst = max(sum(1 for k in ks if a <= k <= a + 10.0) for a in ks)
    gaps = [b - a for a, b in zip(ks, ks[1:])]
    return (len(ks), burst, -round(sum(gaps) / len(gaps), 2) if gaps else 0.0)
