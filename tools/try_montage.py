"""Make a test montage from a few clips, end to end, without Climp running.

    .venv\\Scripts\\python.exe tools\\try_montage.py "E:\\Marvel Rivals" WORK_DIR CLIP [CLIP ...]

Detects kills (cached in WORK_DIR/plan.json), cuts, renders into WORK_DIR,
and compares the detected kills with tools/montage_labels.json. Safe to run
again after an interruption: finished pieces are reused. ``--budget S`` stops
cleanly between pieces after S seconds (for shells that kill long jobs).
Reads the clips only; writes only to WORK_DIR.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from climp.montage.detect import detect  # noqa: E402
from climp.montage.job import pieces_for, plan_clip  # noqa: E402
from climp.montage.render import Cancelled, render_montage  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("clips_dir", type=Path)
    ap.add_argument("work_dir", type=Path)
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--before", type=float, default=2.0)
    ap.add_argument("--after", type=float, default=1.0)
    ap.add_argument("--cpu", action="store_true", help="skip NVENC")
    ap.add_argument("--budget", type=float, default=0, help="stop between pieces after this many seconds")
    a = ap.parse_args()

    a.work_dir.mkdir(parents=True, exist_ok=True)
    cache_file = a.work_dir / "plan.json"
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    labels = json.loads((ROOT / "tools" / "montage_labels.json").read_text())["clips"]
    t0 = time.time()

    plans = []
    for name in a.clips:
        if name not in cache:
            d = detect(a.clips_dir / name)
            cache[name] = {"kills": d.kills, "duration": d.duration}
            cache_file.write_text(json.dumps(cache, indent=1))
        c = cache[name]
        plan = plan_clip(a.clips_dir / name, c["kills"], c["duration"], a.before, a.after)
        plans.append(plan)
        print(f"{name}\n  labelled {labels.get(name)}\n  detected {plan.kills}"
              f"\n  cuts {[tuple(s) for s in plan.cuts.segments]}{'  (no kills: tail kept)' if plan.flagged else ''}")

    pieces = pieces_for(plans)
    print(f"{len(pieces)} pieces, {sum(p.seconds for p in pieces):.2f} s")
    stop = (lambda: time.time() - t0 > a.budget) if a.budget else None
    try:
        out = render_montage(pieces, a.work_dir, use_nvenc=not a.cpu, cancel=stop,
                             progress=lambda i, n: print(f"  piece {i}/{n} {time.time() - t0:.0f}s", flush=True))
    except Cancelled as exc:
        print(f"PARTIAL: {exc}; run again to continue")
        return 2
    print(f"DONE {out} in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
