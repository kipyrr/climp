"""Check a rendered montage's audio/video sync at every cut.

    .venv\\Scripts\\python.exe tools\\check_montage_sync.py WORK_DIR

Uses WORK_DIR/pieces.json (written by render_montage). For the first and
last ~0.8 s of every piece it finds, independently:
  * where the montage's PICTURE sits in the source clip (gameplay band
    matched frame by frame), and
  * where the montage's SOUND sits in the source clip (cross-correlation).
Both should sit exactly where the cut says (0 ms), and the difference
between them is the A/V offset a viewer would notice. Passes if every
|offset| <= one 60 fps frame (17 ms) plus 5 ms measuring slack.
Reads files only.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

SR = 8000
W, H = 48, 40
SEARCH_S = 0.2
WIN_S = 0.8
LIMIT_MS = 1000 / 60 + 5


def _pcm(path: str, start: float, dur: float, stream: str) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{max(0, start):.4f}", "-t", f"{dur:.4f}",
           "-i", path, "-map", stream, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout, np.int16).astype(np.float32)


def _frames(path: str, start: float, dur: float, crop: str) -> np.ndarray:
    vf = f"fps=60,crop={crop},scale={W}:{H},format=gray"
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{max(0, start):.4f}", "-t", f"{dur:.4f}",
           "-i", path, "-an", "-vf", vf, "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    n = len(raw) // (W * H)
    return np.frombuffer(raw[: n * W * H], np.uint8).reshape(n, H, W).astype(np.float32)


def audio_lag_ms(out: str, src: str, out_t: float, src_t: float, dur: float) -> tuple[float, float]:
    a = _pcm(out, out_t, dur, "0:a:0")
    b = _pcm(src, src_t - SEARCH_S, dur + 2 * SEARCH_S, "0:a:0")
    if len(a) < SR * 0.2 or a.std() < 30:   # too short or near-silent: can't measure
        return float("nan"), 0.0
    a = a - a.mean()
    best, best_c = 0, -1.0
    for lag in range(0, len(b) - len(a) + 1):
        seg = b[lag:lag + len(a)]
        seg = seg - seg.mean()
        c = float(a @ seg) / (np.linalg.norm(a) * np.linalg.norm(seg) + 1e-9)
        if c > best_c:
            best, best_c = lag, c
    return (best / SR - SEARCH_S) * 1000, best_c


def video_lag_ms(out: str, src: str, out_t: float, src_t: float, dur: float) -> float:
    a = _frames(out, out_t, dur, "1080:918:0:501")
    b = _frames(src, src_t - SEARCH_S, dur + 2 * SEARCH_S, "1263:1073:310:1")
    pad = int(SEARCH_S * 60)
    scores = []
    for lag in range(0, 2 * pad + 1):
        k = min(len(a), len(b) - lag)
        scores.append(np.abs(a[:k] - b[lag:lag + k]).mean() if k > 5 else np.inf)
    return (int(np.argmin(scores)) - pad) * 1000 / 60


def main(work_dir: str) -> int:
    work = Path(work_dir)
    info = json.loads((work / "pieces.json").read_text())
    out = str(work / "montage.mp4")
    worst, bad = 0.0, 0
    print(f"{'piece':>5} {'where':>5} {'video ms':>9} {'audio ms':>9} {'A-V ms':>7}  corr")
    for i, p in enumerate(info["pieces"]):
        dur = p["frames"] / 60
        o = p["out_frame"] / 60
        w = min(WIN_S, dur)
        for where, off in (("head", 0.0), ("tail", max(0.0, dur - w))):
            v = video_lag_ms(out, p["src"], o + off, p["start"] + off, w)
            a, c = audio_lag_ms(out, p["src"], o + off, p["start"] + off, w)
            av = a - v
            ok = np.isnan(av) or abs(av) <= LIMIT_MS
            bad += not ok
            if not np.isnan(av):
                worst = max(worst, abs(av))
            print(f"{i:>5} {where:>5} {v:>9.1f} {a:>9.1f} {av:>7.1f}  {c:.2f}{'' if ok else '  <-- OUT OF SYNC'}")
    print(f"worst |A-V| {worst:.1f} ms; {'PASS' if bad == 0 else f'FAIL ({bad})'}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
