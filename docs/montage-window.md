# Montage window (chunk 3)

> Chunk 5 (Dec 3): **Automatic** is now on by default: Climp picks timing,
> order, what to leave out and the length, and the review screen explains it.
> The sliders and the order list below are the override when Automatic is
> unticked. See `docs/montage-auto.md`.

Tray: **Make a montage...** opens one window (a second click brings the open
one to the front). While a montage renders, the tray shows
`Montage: rendering n/m`, then `Montage: done / failed / cancelled`, and a
notification when it finishes.

## Files

- `climp/montage/picker.py` - everything the window decides, no tkinter:
  `list_clips` (newest first; time from the ShadowPlay name, file time for
  renamed clips), `make_thumb` (one ffmpeg frame, 160x90 PNG, cached in
  `%LOCALAPPDATA%\climp\montages\.thumbs`, keyed by path+size+mtime; refuses a
  cache inside the clips folder), `detect_all` (worker thread; a bad clip is
  reported, not fatal), `MontageSession` (order, sliders, unticked kills;
  re-plans without detecting again), `MontageController` (one window, one
  render, tray status text).
- `climp/montage/window.py` - tkinter (stdlib). Pick screen: clip list with
  thumbnails (40 at a time, "Show 40 more"), click to tick, order list with
  Up/Down/Remove and drag. Review screen: kill checkboxes per clip, flagged
  clips say "no kills found - last 5 s kept" (or "all kills unticked"),
  per-clip cut count and length, total montage length. Sliders 0-5 s in 0.1 s
  steps, shared by both screens; on review they re-plan 150 ms after the
  slider settles.
- `climp/tray.py` - menu item, status line, notification. The tray creates the
  controller; nothing touches clips.db.

## Threads

The window runs its own Tk mainloop on thread `climp-montage-window`. Workers
(`climp-montage-thumbs`, `climp-montage-detect`) never touch widgets; they post
callables to a queue the window drains every 100 ms. On close the window waits
for its workers, then frees every Tk object on its own thread (Tcl aborts the
process if a Tk object is freed from another thread). The render belongs to
the controller, so closing the window does not stop it.

## Tests

- `tests/test_montage_picker.py` (30) - all window logic, no display.
- `tests/test_tray.py` (+4) - menu item, one window only, render status.
- `tests/test_montage_window.py` (1) - drives the real window with fakes; runs
  only with `CLIMP_GUI_TESTS=1` (`xvfb-run` on Linux).

Checked in the PC's Linux shell under Xvfb with the real clips folder: 315
clips listed, thumbnails made (first 40 in ~4 s, cached after), two clips
ticked, kills found (1:12.9, 1:17.7 / 0:32.1, 0:36.1, as in chunk 2), the
"before" slider at 3.0 s merged the second clip's two kills into one cut.
