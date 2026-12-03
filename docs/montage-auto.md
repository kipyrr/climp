# Auto montage (chunk 5)

Kip, Dec 3, 2026: "I don't want to have to determine these by myself, this
should all be automatic." Tick clips → **Find kills** → **Make montage**.
Climp decides the rest and says why on the review screen. Every manual
control is an optional override.

## What changed for Kip

- **Automatic** is ticked by default (bottom of the window). The review
  screen starts with Climp's plan, e.g. *"Climp's plan: 4 clips, 43.2 s;
  strongest clip first, next-strongest last."*, then one row per clip in
  montage order with `[opens]` / `[closes]` and short reasons:
  "3 kills in 3.1 s kept as one piece", "longer lead-in (2.4 s): the fight
  started earlier", "split: 5 s of nothing between kills", "2 kills seen while
  spectating left out". Clips left out are listed last with the reason.
- Overrides: untick a kill (still works in Automatic), or untick
  **Automatic** to get his own order (drag/Up/Down) and the two sliders back,
  exactly as in chunk 3 (including "last 5 s kept" for a no-kill clip).
- Render, save, Drive upload: unchanged (chunks 2-4). Pieces stay hard cuts.

## Spectating (climp/montage/detect.py)

When Kip dies the game shows someone else's view (PAST LIVES kill cam, then
teammates) and the kill feed highlights *that* player's kills on the same
light bar as Kip's. Every one of those moments has the big yellow respawn
countdown ("10s", "9s", ...) top left. The same ffmpeg pass that reads the
kill feed now also reads a 120x86 crop at (25,30) (filtergraph: split, crop
each, `format=rgb24` per branch, hstack; the feed half is pixel-identical to
chunk 1's `-vf` crop, which a test checks).

- A sample "has the countdown" when ≥ 20% of the crop is its yellow
  (G ≈ 0.83 R, B ≤ 0.25 R, bright or dimmed).
- Samples join across gaps ≤ 1.5 s (black fades, the scoreboard dims it).
  A span counts if it lasts ≥ 2.5 s **and** has ≥ 1 s of crisp digits
  (mean brightness step at the yellow's edges ≥ 25). The crisp test was added
  after clip 2026.10.03 17.21: an ultimate's yellow-green screen glow passed
  the colour test and lost Kip a double kill (glow edges step 9-19, digits
  30-45).
- Kills from 0.3 s before a span to 1.0 s after it are dropped
  (`Detection.spectate_kills`). Hero select and the victory screen also count
  as spans; harmless.
- Known gap: if Kip holds the scoreboard for the whole wait, the dimmed
  countdown is never crisp and that span is missed (seen once, 2026.12.01
  01.22, no spectate kill in it).

Measured Dec 3 (59 clips scanned, the 15 labelled + 44 others):

| | before | after |
|---|---|---|
| Spectate kills kept (5 found, 3 clips, checked by eye) | 5 | **0** |
| Real kills lost to the check | - | **0** (3 before the crisp test) |
| Labelled clips: precision / recall | 84.6% / 97.8% | **88.0% / 97.8%** |
| Stray detections (> 3 s from a real kill) | 3 | 1 |

`tools/montage_labels.json` now has `spectate` (5 kills that must NOT be
found) and `keep` (the 3 glow kills that must be found);
`tools/eval_montage.py` reports both.

Detection also returns the clip's game-audio loudness (track 1, mono 8 kHz,
dBFS at 10 per second, ~0.2 s per clip) for pacing.

## Pacing (climp/montage/cuts.py `auto_cuts`)

"Active"/"quiet" come from the clip's own loudness: smoothed over 0.5 s,
loud = top 25% of that clip, quiet = bottom 35%. Relative to the clip, so a
loud map and a quiet one behave the same. A flat curve (or no audio) means
no signal: then every lead-in is the base and kills within 9 s join.

| Setting | Value | Rule |
|---|---|---|
| Base lead-in | 1.5 s | every kill, never shortened by an earlier kill |
| Longer lead-in | up to 4.0 s | back to where the fight got loud (loud samples with gaps ≤ 0.7 s) |
| Tail, clip's last cut | 0.7 s | |
| Tail, earlier cuts in a clip | 0.35 s | "quicker" inside a clip; dead time between is dropped |
| Join | ≤ 9 s apart | 11 s if ≥ 60% of the gap is loud, 7 s if ≤ 25% |
| Split | quiet ≥ 4 s between kills | even inside 9 s |
| Always join | pads overlap / gap < 0.5 s | as in chunk 2 |
| Respawn screen | never shown | lead-in starts after a span; tail stops before one; never joined across one |

On the 59 scanned clips (29 with kills, 165 kills): 103 cuts, median lead-in
1.5 s, 47% of cuts got a longer lead-in, ~3.1 s of montage per kill. The
defaults in the spec (1.5 / 0.7 / 0.35) held up; 4.0 s was chosen as the cap
(the spec said "e.g. 6 s": 6 s made most cuts long and slow).

## Retention (climp/montage/auto.py `build`)

- **Strength** = kill count, then most kills inside 10 s, then the smallest
  average gap.
- **Order**: strongest first (hook), next-strongest last (ending), the rest
  in between weakest first so it builds up. Ties keep Kip's tick order.
- **Left out**: no kills found; all kills unticked; only spectate kills.
- **Length**: 15-45 s. Over 45 s Climp trims, stopping as soon as it fits:
  1. quiet stretches inside joined pieces (split at quiet ≥ 2 s instead of 4 s),
  2. tails down to 0.2 s (the montage's very last tail stays 0.7 s),
  3. the weakest single-kill cuts of middle clips (weakest clip first); a
     clip with nothing left is "left out to keep the montage under 45 s".
  The hook and ending clips are never dropped or cut. Under 15 s it says
  "short: tick more clips". Each trim step shows on the review screen.

## Real run (Dec 3, PC VM, CPU)

5 clips: 2026.10.17 16.35 (2 spectate kills), 2026.03.15 02.35 (2 spectate
kills), 2026.10.03 17.21 (the glow double kill), 2026.12.01 00.52 (6 kills),
2026.11.24 01.46 (only a spectate kill). Plan: 4 clips, 43.2 s, 10 cuts;
11.24 left out ("no kills of Kip's own (1 seen while spectating)"); 10.03
opens, 12.01 00.52 closes. Render: 1080x1920, 60 fps, 43.2 s; sync worst
21.5 ms PASS; a 1 fps contact sheet shows only Kip's own gameplay (no
countdown, no kill cam).

## Tests

- `tests/test_montage_auto.py` (16): late kill keeps its full lead-in; an
  earlier kill never eats a later lead-in; active gap joins; quiet gap splits
  inside 9 s; longer lead-in from a loud run-up, capped; no respawn-screen
  footage; no-kill clips left out; strongest first / next-strongest last;
  trimming order; trimming never drops the hook or the ending; last tail kept.
- `tests/test_montage_detect.py` (+6): countdown span (bright + dimmed),
  short flash ignored, soft glow ignored, spectate kills dropped end to end,
  one ffmpeg pass with both crops + track-1 audio, feed half identical to the
  chunk 1 crop (real ffmpeg), labels lists.
- `tests/test_montage_picker.py` (+4): Automatic is the default; untick a
  kill in Automatic; turning Automatic off restores order + sliders; detect
  results carry loudness/spectate.
- `tests/test_montage_window.py`: real window shows the plan, sliders
  disabled in Automatic, re-enabled when unticked.
