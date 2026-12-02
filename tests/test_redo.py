"""Redo: an earlier clip goes back through the edit and upload, once, cleanly."""

from __future__ import annotations

from pathlib import Path

import pytest

from climp import redo as redo_module
from climp.db import CANDIDATE, DONE, READY, UPLOADING, Db


@pytest.fixture
def db(tmp_path: Path) -> Db:
    d = Db(tmp_path / "clips.db")
    d.init_schema()
    return d


@pytest.fixture
def clips(tmp_path: Path) -> Path:
    root = tmp_path / "Marvel Rivals"
    root.mkdir()
    for name in (
        "Marvel Rivals 2026.11.30 - 23.29.27.22.DVR.mp4",
        "Marvel Rivals 2026.12.01 - 00.52.44.39.DVR.mp4",
        "Marvel Rivals 2026.12.01 - 01.22.41.40.DVR.mp4",
        "Marvel Rivals 2026.11.20 - 21.27.30.05.DVR_tiktok.mp4",
    ):
        (root / name).write_bytes(b"x")
    return root


@pytest.fixture
def edits(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    d = tmp_path / "local" / "climp" / "edited"
    d.mkdir(parents=True)
    return d


def _done(db: Db, path: Path) -> int:
    db.insert_candidate(path)
    clip_id = db.conn.execute("SELECT id FROM clips").fetchone()["id"]
    db.mark_ready(clip_id)
    db.claim_ready()
    db.save_session_uri(clip_id, "https://old-session")
    db.mark_done(clip_id, "old-drive-id", "https://old-link")
    return clip_id


def test_find_clips_matches_part_of_a_name_and_skips_edits(clips):
    assert [p.name for p in redo_module.find_clips(clips, "2026.12.01")] == [
        "Marvel Rivals 2026.12.01 - 00.52.44.39.DVR.mp4",
        "Marvel Rivals 2026.12.01 - 01.22.41.40.DVR.mp4",
    ]
    assert redo_module.find_clips(clips, "2026.11.20") == []  # only a _tiktok copy
    assert redo_module.find_clips(clips, "nothing like this") == []


def test_redo_of_an_uploaded_clip_deletes_the_old_edit_and_requeues_it(db, clips, edits):
    src = clips / "Marvel Rivals 2026.11.30 - 23.29.27.22.DVR.mp4"
    clip_id = _done(db, src)
    old_edit = edits / (src.stem + "_tiktok.mp4")
    old_srt = edits / (src.stem + "_tiktok.srt")
    old_edit.write_bytes(b"captioned")
    old_srt.write_text("1\n")

    assert redo_module.redo(db, src) == "requeued"

    clip = db.get(clip_id)
    assert clip.state == READY
    assert clip.attempts == 0 and clip.session_uri is None  # a fresh Drive file, not a resume
    assert not old_edit.exists() and not old_srt.exists()


def test_redo_leaves_a_clip_that_is_uploading_alone(db, clips, edits):
    src = clips / "Marvel Rivals 2026.12.01 - 01.22.41.40.DVR.mp4"
    db.insert_candidate(src)
    clip_id = db.conn.execute("SELECT id FROM clips").fetchone()["id"]
    db.mark_ready(clip_id)
    db.claim_ready()
    edit = edits / (src.stem + "_tiktok.mp4")
    edit.write_bytes(b"in use")

    assert redo_module.redo(db, src) == "busy"
    assert db.get(clip_id).state == UPLOADING
    assert edit.exists()


def test_redo_of_a_clip_the_database_never_saw_adds_it_ready(db, clips, edits):
    src = clips / "Marvel Rivals 2026.12.01 - 00.52.44.39.DVR.mp4"
    assert redo_module.redo(db, src) == "added"
    assert db.state_for_path(src) == READY


def test_request_file_round_trip(db, clips, edits, tmp_path):
    app_dir = tmp_path / "app"
    src = clips / "Marvel Rivals 2026.11.30 - 23.29.27.22.DVR.mp4"
    _done(db, src)
    redo_module.add_requests(app_dir, [src])
    (app_dir / "redo.txt").open("a").write("2026.12.01\n")  # ambiguous: skipped

    assert redo_module.process_requests(db, app_dir, clips) == 1
    assert db.state_for_path(src) == READY
    assert not (app_dir / "redo.txt").exists()
    assert redo_module.process_requests(db, app_dir, clips) == 0
