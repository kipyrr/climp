# Montage: saving, Drive upload, tidy-up (chunk 4)

After **Make montage** the render runs as before (chunk 2). Then:

1. **Saved under its real name.** `.work\<stamp>\montage.mp4` is moved (a
   rename, same drive) to
   `%LOCALAPPDATA%\climp\montages\Montage YYYY-MM-DD HHMM.mp4`, using the time
   the render started. A second montage in the same minute becomes
   `... HHMM (2).mp4`; nothing is ever overwritten. That job's work folder
   (the rendered pieces) is then deleted. If saving fails the job is
   `failed` and the render stays in its work folder.
2. **Told where it is.** The window's bottom line reads
   `Montage ready: <full path>`, the tray notification says the same, and
   both the window and the tray menu have **Open montages folder** (Explorer
   opens with the new montage selected).
3. **Uploaded to Drive.** Into the same "Game Clips" folder, with a Drive
   client of its own (the upload worker's is not shared across threads). No
   clips.db row, no retry budget, no gaming pause, and retention never deletes
   it (retention only deletes files listed in clips.db). Progress shows in the
   tray (`Montage: uploading to Drive 45%`) and the window. When it ends:
   notification "... is in your Drive folder", or "Drive upload failed: ..."
   plus a **Retry montage upload** item in the tray menu. Signed out of Google
   means the upload fails at once with "not signed in to Google"; the file is
   safe on disk.
4. **Status board.** One line: `Montage uploaded to Drive: <name> (m:ss)`,
   `Montage saved, Drive upload failed: ...` or `Montage failed: ...`
   (failures as `failed`). Cancelled renders report nothing. The 30-minute
   heartbeat replaces it as usual.
5. **Tidy-up**, after every render and once at Climp start: work folders in
   `.work` untouched for 24 h are deleted (failed or cancelled renders; never
   the one rendering). A finished `montage.mp4` still in one (rendered before
   chunk 4, like the Dec 3 try in `.work\20261203-015001`, or whose save
   failed) is moved to the montages folder under its real name first. The
   thumbnail cache keeps its newest 1000 PNGs.

A new montage can be started while the previous one uploads.

## Safety

Deletes are limited to Climp's montages folder: a work folder must sit directly
in `.work` and be named like `20261203-015001`; a thumbnail must be a `.png`
directly in `.thumbs`. The montages folder is refused if it is inside the clips
folder. Clips are only ever read.

## Code

- `climp/montage/finish.py`: `final_name`, `free_path`, `publish`,
  `remove_work_dir`, `rescue_montage`, `clean_work`, `cap_thumbs`,
  `upload_file`, `reveal`, and `MontageFinisher` (save / upload / report /
  tidy / reveal).
- `climp/montage/job.py`: optional `finisher` run on the job thread after the
  render (state `saving`), plus `upload_*`, `drive_link`, `started_at`.
- `climp/montage/picker.py`: `MontageController(finisher=...)`; uploads after
  `on_finished`, then `on_uploaded`; `retry_upload`, `last_montage`, `reveal`;
  new status texts.
- `climp/montage/window.py`: "Open montages folder" button; upload state on the
  ready line.
- `climp/tray.py`: final-path and upload notifications, "Open montages folder",
  "Retry montage upload".
- `climp/main.py`: `Application.make_montage_controller()` builds the finisher
  (clips root, `montage_drive_client`, Game Clips folder id, `status.report`).

## Tests

`tests/test_montage_finish.py` (19), `tests/test_tray.py` (+3),
`tests/test_montage_window.py` (+1, `CLIMP_GUI_TESTS=1`). In the PC's Linux
shell: 225 passed; the same 6 Windows-only failures and 4 pywin32 modules as
before. A real CPU render of one kill (clip 2026.12.01 15.30.42, kill 32.1 s)
through the finisher: saved as `Montage YYYY-MM-DD HHMM.mp4`, 1080x1920,
60 fps, 180 frames, work folder removed, clip's size and mtime unchanged.
