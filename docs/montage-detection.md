# Montage kill detection (chunk 1)

> Chunk 5 (Dec 3): kills seen while Kip is dead/spectating are now dropped
> (respawn-countdown check), and detection also returns the game-audio
> loudness. Precision 84.6% → 88.0%, recall unchanged. See
> `docs/montage-auto.md`.

`climp/montage/detect.py`: `detect(path) -> Detection(kills=[seconds...])`.
Finds Kip's **own** kills in a Marvel Rivals clip. Reads the clip; never
writes, moves or deletes it.

## Method: the light bar

- Kill-feed entries where Kip is the killer get a **light grey bar**; everyone
  else's are dark. True for every name he has used ("kipyrr", "rrypik",
  "kip 4", hidden "*****11"), so detection keys on the bar, never the name.
- New entries arrive in the **top slot**. A kill = the top slot holds a steady
  own bar whose contents differ from the last own bar seen (or is the first,
  or is more than 7 s after it). An own bar that first shows up in slot 2 was
  pushed down while fading in; it counts too, back-dated 0.3 s.
- The bar must contain some **red** (the victim's name). A blue name on a light
  bar is Kip dying.
- Light above **and** below the slot = a white flash or bright wall: "can't
  tell", hold the previous state.
- Only the feed crop is decoded: `ffmpeg -vf fps=10,crop=380:86:1505:28`, raw
  RGB. About 20 s per 2.5-minute 120 fps clip on the home PC's Linux shell.

## Accuracy (2026-12-03)

15 of Kip's clips, 45 hand-labelled kills (`tools/montage_labels.json`). A
detection counts if it is 1.6 s before to 0.6 s after a label.

| | |
|---|---|
| Found (recall) | 44 / 45 = **97.8%** |
| Correct (precision) | 44 / 52 = **84.6%** |
| F1 | 90.7% |
| Extra detections more than 3 s from any real kill | 3 |

Most of the 8 extras are a second hit 1–4 s after a real kill (the same entry
re-read during a busy fight). In a montage they only stretch that kill's cut
by a second or two. The 3 stray ones add a short wrong cut, which the preview
checkboxes (chunk 3) let Kip drop. The one miss is in a pile-up of three
kills in 1.5 s (clip "2025.12.05 - 21.32.35"), where the cut still covers it.

Caveat: the constants were tuned on these same 15 clips on Dec 2. The Dec 2
held-out check (4 clips labelled after tuning) was lost with that night's
scratch files; label a few new clips into `montage_labels.json` and re-run
before trusting the numbers on new seasons or UI changes.

Re-run: `.venv\Scripts\python.exe tools\eval_montage.py "E:\Marvel Rivals"`

## Methods that lost (Dec 2)

- Rising edge of a light top slot only: double-counts on flashes and blur,
  misses a second kill that replaces the first.
- Counting light slots 1 + 2: misses kills that replace each other.
- Any new feed entry: counts teammates' and enemies' kills.
