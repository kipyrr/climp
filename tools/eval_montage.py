r"""Measure montage kill detection against hand-labelled clips.

    .venv\Scripts\python.exe tools\eval_montage.py "E:\Marvel Rivals"

Reads tools/montage_labels.json, runs climp.montage.detect on each labelled
clip (read-only), and prints precision / recall. Clips that are missing are
skipped and listed.

Since chunk 5 it also checks the "spectate" list (kills seen while Kip was
dead: must NOT be reported) and the "keep" list (real kills that an early
spectate check lost: must be reported).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from climp.montage.detect import detect  # noqa: E402

LABELS = Path(__file__).with_name("montage_labels.json")
EARLY, LATE = 1.6, 0.6     # a detection may be this much before / after a label
NEAR_S = 3.0               # an extra detection this close to a real kill cuts nothing new


def match(dets: list[float], labels: list[float]) -> tuple[int, list[float], int]:
    """(true positives, unmatched detections, missed labels)."""
    used: set[int] = set()
    tp = 0
    for label in labels:
        for k, d in enumerate(dets):
            if k not in used and label - EARLY <= d <= label + LATE:
                used.add(k)
                tp += 1
                break
    extra = [d for k, d in enumerate(dets) if k not in used]
    return tp, extra, len(labels) - tp


def score(results: dict[str, tuple[list[float], list[float]]]) -> dict[str, float]:
    tp = fp = fn = stray = 0
    for dets, labels in results.values():
        t, extra, f = match(dets, labels)
        tp, fp, fn = tp + t, fp + len(extra), fn + f
        stray += sum(1 for d in extra if all(abs(d - l) > NEAR_S for l in labels))
    p = tp / max(1, tp + fp)
    r = tp / max(1, tp + fn)
    return {"tp": tp, "fp": fp, "fn": fn, "stray": stray, "precision": p, "recall": r,
            "f1": 2 * p * r / max(1e-9, p + r)}


def near(t: float, dets: list[float]) -> bool:
    return any(t - EARLY <= d <= t + LATE for d in dets)


def check_lists(data: dict, detector, root: Path) -> tuple[int, int, int, int]:
    """(spectate kills reported, spectate total, keep kills missed, keep total)."""
    bad = total = missed = keep_total = 0
    for key in ("spectate", "keep"):
        for name, times in data.get(key, {}).items():
            path = root / name
            if not path.exists():
                print("missing:", name)
                continue
            dets = detector(path).kills
            for t in times:
                hit = near(t, dets)
                if key == "spectate":
                    total += 1
                    bad += hit
                    print(f"{name}: spectate kill {t} {'REPORTED (bad)' if hit else 'left out (good)'}")
                else:
                    keep_total += 1
                    missed += not hit
                    print(f"{name}: real kill {t} {'found (good)' if hit else 'LOST (bad)'}")
    return bad, total, missed, keep_total


def main(root: str) -> int:
    data = json.loads(LABELS.read_text())
    labels = data["clips"]
    results, missing = {}, []
    for name, kills in labels.items():
        path = Path(root) / name
        if not path.exists():
            missing.append(name)
            continue
        dets = detect(path).kills
        results[name] = (dets, kills)
        t, extra, f = match(dets, kills)
        flag = "" if not extra and not f else f"  extra {extra}  missed {f}"
        print(f"{name}: {len(kills)} labelled, {t} found{flag}")
    s = score(results)
    print(f"\n{len(results)} clips: TP {s['tp']} FP {s['fp']} FN {s['fn']}  "
          f"precision {s['precision']:.1%}  recall {s['recall']:.1%}  F1 {s['f1']:.1%}")
    print(f"extra detections more than {NEAR_S:.0f} s from any real kill: {s['stray']}")
    if missing:
        print("missing:", *missing, sep="\n  ")
    print()
    bad, total, lost, keep = check_lists(data, detect, Path(root))
    print(f"spectate kills reported: {bad}/{total}   real kills lost to the spectate check: {lost}/{keep}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else r"E:\Marvel Rivals"))
