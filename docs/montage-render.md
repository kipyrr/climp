# Montage: cuts and render (chunk 2)

## Pieces

- `climp/montage/cuts.py`: `cut_list(kills, duration, before=2.0, after=1.0)` keeps
  `before` s ahead of and `after` s behind each kill. Windows that overlap or are
  under 0.5 s apart merge into one cut. Clamped to the clip. No kills: last 5 s,
  `flagged=True`.
- `climp/montage/render.py`: `render_montage(pieces, work_dir)`.
  1. Each cut is rendered from the original clip (`-ss`/`-t` on the input, read
     only) with tt_edit.py's `BASE_FILTER` and `video_args()`: 1080x1920, 60 fps,
     NVENC (CPU x264 fallback, then CPU for the rest). Exactly N frames, audio
     exactly N x 800 samples as PCM, first audio track only (game sound).
  2. Concat demuxer joins the pieces: video copied, audio encoded to AAC 320k
     once, so there is no per-piece AAC priming drift.
  - Pieces are named by a hash of what they hold and reused: an interrupted render
    resumes. `pieces.json` records where each piece sits in the output.
  - Refuses a work folder inside a clip's folder. ffmpeg runs below normal priority.
- `climp/montage/job.py`: `plan_clips()` (detect + cut, slow, call off the UI
  thread), `pieces_for()`, and `MontageJob(plans).start()`: its own daemon thread
  "climp-montage", writes only to `%LOCALAPPDATA%\climp\montages\.work\<stamp>`,
  never imports `climp.db` or the uploader. States: queued / rendering / done /
  failed / cancelled.

## Try it

    .venv\Scripts\python.exe tools\try_montage.py "E:\Marvel Rivals" %LOCALAPPDATA%\climp\montages\.work\try CLIP1 CLIP2
    .venv\Scripts\python.exe tools\check_montage_sync.py %LOCALAPPDATA%\climp\montages\.work\try

`check_montage_sync.py` finds where each piece's picture and sound sit in the
source (frame matching and audio cross-correlation) at its head and tail. Pass:
|A-V| <= 1 frame + 5 ms.

## Result (Dec 3, 2026, Linux shell on the home PC, CPU x264)

3 labelled clips (2026.12.02 00.00.46, 2026.12.01 15.30.42, 2026.01.12 19.59.29
with two audio tracks): 7 pieces, 22.70 s, 1362 frames exactly; audio 22.70 s.
Sync: audio within 5 ms of the cut, video within 1 frame, worst |A-V| 20.7 ms
(the 59.94 -> 60 fps grain). Render ~5 s per output second on CPU; NVENC will be
much faster. Originals unchanged (mtimes, no new files in the clips folder).
