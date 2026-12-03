"""Auto montage (chunk 5): Climp decides order, what to leave out and the length.

Pure: no I/O, no tkinter. ``build`` takes each ticked clip's kills (minus any
Kip unticked), its length, its loudness curve and its spectate spans, and
returns the montage Climp would make, with short reasons for the review
screen. Kip never has to change anything; every manual control in the window
is an optional override.

The rules (Kip, Dec 3, 2026):

- Order: the strongest clip opens (the hook), the next-strongest closes (end
  on a high), the rest build up in between, weakest first. Strength = kill
  count, then the tightest burst (cuts.strength).
- Clips with no kills are left out ("left out: no kills found").
- Length: aim for TARGET_MIN_S..TARGET_MAX_S. Over the top, trim in this
  order and stop as soon as it fits: quiet stretches inside joined pieces,
  then the tails, then the weakest single-kill cuts of the middle clips.
  The hook and the ending clip are never dropped or cut down to nothing,
  and the montage's very last tail is never shortened.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from climp.montage.cuts import (
    MIN_TAIL_S,
    QUIET_SPLIT_S,
    QUIET_SPLIT_TIGHT_S,
    TAIL_S,
    INNER_TAIL_S,
    AutoCuts,
    activity_from_loudness,
    auto_cuts,
    strength,
)

TARGET_MIN_S = 15.0
TARGET_MAX_S = 45.0


@dataclass(frozen=True)
class ClipInput:
    path: Path
    kills: tuple[float, ...]                 # kept kills (Kip's unticks removed)
    duration: float
    loudness: tuple[float, ...] | None = None
    spectate: tuple[tuple[float, float], ...] = ()
    found: int | None = None                 # kills detected before Kip unticked any
    spectate_kills: int = 0                  # kills left out because Kip was spectating
    fps: float = 10.0


@dataclass
class AutoClip:
    path: Path
    cuts: AutoCuts
    role: str | None = None                  # "hook" / "ending" / None
    notes: list[str] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return self.cuts.duration


@dataclass
class AutoMontage:
    clips: list[AutoClip]                    # in montage order, all with cuts
    left_out: list[tuple[Path, str]]         # (clip, why), in the order Kip ticked them
    trims: list[str]                         # what was trimmed to fit, in order
    summary: str

    @property
    def seconds(self) -> float:
        return round(sum(c.seconds for c in self.clips), 3)


def _fmt(t: float) -> str:
    t = max(0.0, round(t, 1))
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _describe(st: tuple[int, int, float]) -> str:
    n, burst, _ = st
    text = f"{n} kill{'s' if n != 1 else ''}"
    if burst > 1 and burst < n:
        text += f", {burst} within 10 s"
    elif burst > 1:
        text += " within 10 s"
    return text


def order_by_strength(items: Sequence[tuple[object, tuple]]) -> list[object]:
    """Hook first, next-strongest last, the rest building up in between.

    ``items`` are (thing, strength) in Kip's tick order; ties keep that order.
    """
    ranked = sorted(range(len(items)), key=lambda i: (items[i][1], -i), reverse=True)
    if len(ranked) <= 2:
        return [items[i][0] for i in ranked]
    hook, ending = ranked[0], ranked[1]
    middle = sorted(ranked[2:], key=lambda i: (items[i][1], i))    # weakest first, ties in tick order
    return [items[i][0] for i in (hook, *middle, ending)]


def _cut(item: ClipInput, act, quiet_split: float, tail: float, inner_tail: float) -> AutoCuts:
    return auto_cuts(item.kills, item.duration, act, item.spectate, tail=tail,
                     inner_tail=inner_tail, quiet_split=quiet_split)


def build(items: Sequence[ClipInput], target_max: float = TARGET_MAX_S,
          target_min: float = TARGET_MIN_S) -> AutoMontage:
    acts = {it.path: activity_from_loudness(it.loudness, it.fps) for it in items}
    byp = {it.path: it for it in items}
    left_out: list[tuple[Path, str]] = []
    kept: list[tuple[AutoClip, tuple]] = []
    for it in items:
        cuts = _cut(it, acts[it.path], QUIET_SPLIT_S, TAIL_S, INNER_TAIL_S)
        if not cuts.cuts:
            why = ("left out: all its kills are unticked" if it.found
                   else "left out: no kills found")
            left_out.append((it.path, why))
            continue
        kept.append((AutoClip(it.path, cuts), strength(cuts)))

    strengths = {c.path: st for c, st in kept}
    clips: list[AutoClip] = order_by_strength(kept)
    if clips:
        clips[0].role = "hook"
        if len(clips) > 1:
            clips[-1].role = "ending"

    trims: list[str] = []
    protected = {c.path for c in clips if c.role}

    def total() -> float:
        return sum(c.seconds for c in clips)

    # 1. quiet stretches inside joined pieces
    if total() > target_max:
        before = total()
        for c in clips:
            it = byp[c.path]
            c.cuts = _cut(it, acts[c.path], QUIET_SPLIT_TIGHT_S, TAIL_S, INNER_TAIL_S)
        if before - total() > 0.05:
            trims.append(f"cut quiet stretches out of multi-kill pieces (-{before - total():.1f} s)")

    # 2. tails (the montage's very last tail stays)
    if total() > target_max:
        before = total()
        for c in clips:
            it = byp[c.path]
            last_tail = TAIL_S if c is clips[-1] else MIN_TAIL_S
            c.cuts = _cut(it, acts[c.path], QUIET_SPLIT_TIGHT_S, last_tail, MIN_TAIL_S)
        if before - total() > 0.05:
            trims.append(f"shortened the time after each kill (-{before - total():.1f} s)")

    # 3. the weakest single-kill cuts, never from the hook or the ending
    if total() > target_max:
        before, dropped = total(), 0
        while total() > target_max:
            cands = [(strengths[c.path], -i, j, c) for i, c in enumerate(clips)
                     if c.path not in protected
                     for j, cut in enumerate(c.cuts.cuts) if len(cut.kills) == 1]
            if not cands:
                break
            _, _, j, c = min(cands, key=lambda x: (x[0], x[1], -x[2]))
            rest = c.cuts.cuts[:j] + c.cuts.cuts[j + 1:]
            c.cuts = AutoCuts(rest, not rest)
            dropped += 1
            if not rest:
                clips.remove(c)
                left_out.append((c.path, f"left out to keep the montage under {target_max:.0f} s"))
        if dropped:
            trims.append(f"dropped {dropped} single-kill cut{'s' if dropped != 1 else ''} "
                         f"from weaker clips (-{before - total():.1f} s)")

    # notes for the review screen
    for c in clips:
        it = byp[c.path]
        if c.role == "hook":
            c.notes.append(f"opens the montage: strongest clip ({_describe(strengths[c.path])})")
        elif c.role == "ending":
            c.notes.append(f"closes the montage: next-strongest ({_describe(strengths[c.path])})")
        for cut in c.cuts.cuts:
            if cut.note:
                c.notes.append(f"{_fmt(cut.start)}-{_fmt(cut.end)}: {cut.note}")
        if it.spectate_kills:
            n = it.spectate_kills
            c.notes.append(f"{n} kill{'s' if n != 1 else ''} seen while spectating left out")
    for i, (path, why) in enumerate(left_out):
        it = byp[path]
        if why == "left out: no kills found" and it.spectate_kills:
            n = it.spectate_kills
            left_out[i] = (path, f"left out: no kills of Kip's own ({n} seen while spectating)")

    seconds = total()
    parts = [f"{len(clips)} clip{'s' if len(clips) != 1 else ''}, {seconds:.1f} s"]
    if len(clips) > 2:
        parts.append("strongest clip first, next-strongest last")
    elif len(clips) == 2:
        parts.append("strongest clip first")
    if seconds > target_max:
        parts.append(f"still over {target_max:.0f} s: what is left is multi-kills, "
                     "the hook and the ending")
    elif clips and seconds < target_min:
        parts.append(f"short: tick more clips for a {target_min:.0f}-{target_max:.0f} s montage")
    return AutoMontage(clips, left_out, trims, "; ".join(parts))
