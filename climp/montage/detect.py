"""Find Kip's own kills in a Marvel Rivals clip.

How it works, and why this way
------------------------------
Marvel Rivals draws every kill in the kill feed (top right). Entries where
the LOCAL player is the killer get a light grey bar; everyone else's, a dark
translucent one. That holds whatever the player's name is -- Kip's clips show
"kipyrr", "rrypik", "kip 4" and hidden "*****11" over the year, all on the
same light bar -- so detection keys on the bar, never on the name.

New entries always arrive in the TOP slot and push older ones down. So a kill
is the moment the top slot turns light (a fresh own-kill), or, while it is
already light, the moment its contents change (a second own-kill replacing
the first). White flashes and bright skies are rejected by also checking the
strip just above the feed: a real bar has dark-ish gameplay above it.

Measured on 15 of Kip's real clips (45 hand-labelled kills): see
docs/montage-detection.md for the numbers, and tools/eval_montage.py to
re-run the measurement.

Frames come from ffmpeg as raw RGB crops of the kill-feed region only,
sampled at SAMPLE_FPS, so a 90 s clip is ~900 small images -- seconds of work.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Kill-feed region at 1920x1080: (1505,28)-(1885,114).
FEED_X, FEED_Y, FEED_W, FEED_H = 1505, 28, 380, 86
SAMPLE_FPS = 10

# Inside the feed crop. Slot 1 is the newest entry.
ABOVE_ROWS = slice(1, 8)        # gameplay above the feed (abs y 29..35)
SLOT1_ROWS = slice(12, 32)      # abs y 40..59
BELOW_ROWS = slice(37, 44)      # gap between slot 1 and slot 2 (abs y 65..71)
SLOT2_ROWS = slice(49, 69)      # abs y 77..96
BAR_COLS = slice(195, 365)      # abs x 1700..1869: always inside a bar
VICTIM_COLS = slice(215, 330)   # abs x 1720..1834: the victim's name

LIGHT_MIN = 120                 # every channel at least this bright...
LIGHT_SPREAD = 60               # ...and close to grey
ON_THRESHOLD = 0.35             # share of light pixels that means "own bar"
NEIGHBOUR_MAX = 0.30            # light above AND below too = a wall or a flash
VICTIM_RED_MIN = 0.03           # red victim name: Kip killed someone (blue = Kip died)
CHANGE_THRESHOLD = 25.0         # mean |diff| vs the last own bar = a new entry
SAME_ENTRY_S = 7.0              # an entry lives ~5 s; identical bars further apart are new
STEADY_DIFF = 20.0              # two samples of one bar differ less than this
PUSHED_BACKDATE_S = 0.3        # a kill found in slot 2 happened about this much earlier
MIN_GAP_S = 0.3                 # two events closer than this are one


@dataclass(frozen=True)
class Detection:
    kills: list[float]          # seconds from the start of the clip
    duration: float             # seconds, as decoded
    method: str = "light-bar"


def light_fraction(frames: np.ndarray, rows: slice, cols: slice = BAR_COLS) -> np.ndarray:
    """Share of light, near-grey pixels in a region, per frame."""
    region = frames[:, rows, cols].astype(np.int16)
    hi = region.max(axis=-1)
    lo = region.min(axis=-1)
    light = (lo >= LIGHT_MIN) & ((hi - lo) < LIGHT_SPREAD)
    return light.mean(axis=(1, 2))


def red_fraction(frames: np.ndarray, rows: slice = SLOT1_ROWS, cols: slice = VICTIM_COLS) -> np.ndarray:
    """Share of red/orange text pixels (enemy names are drawn in red)."""
    region = frames[:, rows, cols].astype(np.int16)
    r, g, b = region[..., 0], region[..., 1], region[..., 2]
    red = (r >= 120) & (r - g >= 40) & (r - b >= 40)
    return red.mean(axis=(1, 2))


def bar_states(frames: np.ndarray, rows: slice = SLOT1_ROWS) -> np.ndarray:
    """Per frame: 1 = own-kill bar, 0 = no own-kill bar, -1 = can't tell.

    "Can't tell" is a bright wall or a white flash behind the feed (light
    above and below the slot as well as in it). Those frames hold the
    previous state instead of breaking a bar into two.
    """
    if len(frames) == 0:
        return np.zeros(0, dtype=np.int8)
    bar = light_fraction(frames, rows)
    above = light_fraction(frames, ABOVE_ROWS)
    below = light_fraction(frames, BELOW_ROWS)
    red = red_fraction(frames, rows)
    state = np.zeros(len(frames), dtype=np.int8)
    light = bar >= ON_THRESHOLD
    washed = light & (above >= NEIGHBOUR_MAX) & (below >= NEIGHBOUR_MAX)
    state[light & ~washed & (red >= VICTIM_RED_MIN)] = 1
    state[washed] = -1
    return state


def own_bar_mask(frames: np.ndarray, rows: slice = SLOT1_ROWS) -> np.ndarray:
    """True where the slot holds a light own-kill bar."""
    return bar_states(frames, rows) == 1


def kill_frames(frames: np.ndarray, fps: float = SAMPLE_FPS) -> list[int]:
    """Indices of frames where one of Kip's kills appears. Pure; no I/O.

    A kill is an own-kill bar whose contents differ from the last steady
    own-kill bar (or that is the first one, or far enough from the last that
    it cannot be the same entry). Comparing contents rather than watching
    for rising edges is what makes blurred frames, flashes and the fade-in
    harmless: the same bar coming back is not a new kill. A candidate must
    either hold still for a second sample or be pushed into slot 2, which
    rejects one-frame flashes and the bar's own exit animation.
    """
    n = len(frames)
    if n == 0:
        return []
    state = bar_states(frames)
    slot2 = bar_states(frames, SLOT2_ROWS)
    gray = frames[:, SLOT1_ROWS, BAR_COLS].astype(np.float32).mean(axis=-1)

    def diff(i: int, j: int) -> float:
        return float(np.abs(gray[i] - gray[j]).mean())

    def steady(i: int) -> bool:
        # The bar is still there, looking the same, one sample later.
        return i + 1 < n and state[i + 1] == 1 and diff(i, i + 1) < STEADY_DIFF

    def pushed_down(i: int) -> bool:
        # Gone from slot 1 next sample because a newer entry pushed it into
        # slot 2. A kill can be on top for a single sample in a busy fight.
        return any(slot2[j] == 1 for j in range(i + 1, min(n, i + 4)))

    gray2 = frames[:, SLOT2_ROWS, BAR_COLS].astype(np.float32).mean(axis=-1)

    def steady2(i: int) -> bool:
        return (i + 1 < n and slot2[i + 1] == 1
                and float(np.abs(gray2[i] - gray2[i + 1]).mean()) < STEADY_DIFF)

    events: list[int] = []
    ref: int | None = None   # last steady own-kill bar in slot 1
    min_gap = max(1, int(round(MIN_GAP_S * fps)))
    same_entry = int(round(SAME_ENTRY_S * fps))
    late = int(round(PUSHED_BACKDATE_S * fps))
    slot2_was_on = False
    for t in range(n):
        if state[t] == 1:
            is_steady = steady(t)
            if is_steady or pushed_down(t):  # else: a flash, or the exit animation
                new = ref is None or t - ref > same_entry or diff(t, ref) > CHANGE_THRESHOLD
                if is_steady:
                    ref = t
                if new and (not events or t - events[-1] >= min_gap):
                    events.append(t)

        # An own bar that arrives in slot 2 without ever having been seen
        # settled in slot 1: it was pushed down while still fading in.
        on2 = slot2[t] == 1 and steady2(t)
        if on2 and not slot2_was_on:
            seen = (ref is not None and t - ref <= same_entry
                    and float(np.abs(gray2[t] - gray[ref]).mean()) <= CHANGE_THRESHOLD)
            if not seen:
                at = max(0, t - late)
                if not events or at - events[-1] >= min_gap:
                    events.append(at)
        slot2_was_on = slot2[t] == 1
    return events


def read_feed(path: str | Path, fps: float = SAMPLE_FPS, ffmpeg: str = "ffmpeg") -> np.ndarray:
    """Decode only the kill-feed crop of a clip, as (N, H, W, 3) uint8."""
    vf = f"fps={fps},crop={FEED_W}:{FEED_H}:{FEED_X}:{FEED_Y}"
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-an", "-vf", vf,
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    out = subprocess.run(cmd, capture_output=True, check=True, creationflags=NO_WINDOW,
                         stdin=subprocess.DEVNULL).stdout
    frame = FEED_W * FEED_H * 3
    usable = len(out) - len(out) % frame
    return np.frombuffer(out[:usable], dtype=np.uint8).reshape(-1, FEED_H, FEED_W, 3)


def detect(path: str | Path, fps: float = SAMPLE_FPS, ffmpeg: str = "ffmpeg") -> Detection:
    """Kill times (seconds) in one clip. Reads the clip; never writes to it."""
    frames = read_feed(path, fps=fps, ffmpeg=ffmpeg)
    kills = [round(i / fps, 2) for i in kill_frames(frames, fps)]
    return Detection(kills=kills, duration=len(frames) / fps)
