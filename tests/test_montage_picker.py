"""The montage window's logic, without a display.

Everything the window decides lives in climp/montage/picker.py; these tests
cover it with fake detectors, fake renderers and fake ffmpeg runs.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from climp.montage.job import MontageJob
from climp.montage.picker import (
    ClipEntry,
    Found,
    MontageController,
    MontageSession,
    detect_all,
    fmt_kill,
    fmt_length,
    list_clips,
    make_thumb,
    snap_slider,
    thumb_command,
    thumb_path,
    time_from_name,
)

SP = "Marvel Rivals {} - {}.03.DVR.mp4"


def touch(folder: Path, name: str, mtime: float | None = None, data: bytes = b"x") -> Path:
    p = folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


# --- clip list ----------------------------------------------------------------


def test_time_comes_from_the_shadowplay_name():
    assert time_from_name(SP.format("2026.12.02", "00.00.46")) == dt.datetime(2026, 12, 2, 0, 0, 46)
    assert time_from_name("double kill vs kirath.mp4") is None
    assert time_from_name("Marvel Rivals 2026.13.40 - 99.00.00.mp4") is None


def test_clips_are_listed_newest_first(tmp_path: Path):
    touch(tmp_path, SP.format("2026.12.01", "15.30.42"))
    touch(tmp_path, SP.format("2026.12.02", "00.00.46"))
    touch(tmp_path, SP.format("2025.09.11", "00.31.13"))
    names = [e.path.name for e in list_clips(tmp_path)]
    assert names == [SP.format("2026.12.02", "00.00.46"), SP.format("2026.12.01", "15.30.42"),
                     SP.format("2025.09.11", "00.31.13")]


def test_a_clip_without_a_time_in_its_name_uses_the_file_time(tmp_path: Path):
    when = dt.datetime(2026, 11, 20, 18, 5, 0).timestamp()
    touch(tmp_path, "double kill vs kirath.mp4", mtime=when)
    touch(tmp_path, SP.format("2026.12.02", "00.00.46"))
    entries = list_clips(tmp_path)
    assert [e.from_name for e in entries] == [True, False]
    assert entries[1].when == dt.datetime(2026, 11, 20, 18, 5, 0)
    assert "double kill vs kirath" in entries[1].label   # the name says what it is


def test_label_shows_date_and_time():
    e = ClipEntry(Path(SP.format("2026.12.02", "00.00.46")), dt.datetime(2026, 12, 2, 0, 0, 46),
                  True, 1, 1)
    assert e.label == "Wed Dec 2, 2026   12:00:46 AM"


def test_listing_skips_partial_files_and_reads_subfolders(tmp_path: Path):
    touch(tmp_path, "a.part.mp4")
    touch(tmp_path, "notes.txt")
    touch(tmp_path, "New folder/" + SP.format("2026.12.02", "00.00.46"))
    assert [e.path.name for e in list_clips(tmp_path)] == [SP.format("2026.12.02", "00.00.46")]


def test_a_missing_folder_lists_nothing(tmp_path: Path):
    assert list_clips(tmp_path / "gone") == []


# --- thumbnails ---------------------------------------------------------------


def entry_for(path: Path) -> ClipEntry:
    st = path.stat()
    return ClipEntry(path, dt.datetime(2026, 12, 2), True, st.st_size, st.st_mtime_ns)


def fake_ffmpeg(writes_at=(3.0, 0.0)):
    calls = []

    def run(cmd):
        calls.append(cmd)
        at = float(cmd[cmd.index("-ss") + 1])
        if at in writes_at:
            Path(cmd[-1]).write_bytes(b"png")

    return run, calls


def test_thumbnail_goes_into_the_cache_not_next_to_the_clip(tmp_path: Path):
    clips, cache = tmp_path / "clips", tmp_path / "cache"
    e = entry_for(touch(clips, "a.mp4"))
    run, calls = fake_ffmpeg()
    out = make_thumb(e, cache, runner=run)
    assert out == thumb_path(e, cache) and out.read_bytes() == b"png"
    assert [p.name for p in clips.iterdir()] == ["a.mp4"]
    assert not list(cache.glob("*.part.png"))
    assert len(calls) == 1


def test_a_cached_thumbnail_is_reused(tmp_path: Path):
    e = entry_for(touch(tmp_path / "clips", "a.mp4"))
    run, calls = fake_ffmpeg()
    make_thumb(e, tmp_path / "cache", runner=run)
    make_thumb(e, tmp_path / "cache", runner=run)
    assert len(calls) == 1


def test_a_changed_clip_gets_a_new_thumbnail(tmp_path: Path):
    p = touch(tmp_path / "clips", "a.mp4")
    before = thumb_path(entry_for(p), tmp_path)
    p.write_bytes(b"longer now")
    assert thumb_path(entry_for(p), tmp_path) != before


def test_a_short_clip_falls_back_to_the_first_frame(tmp_path: Path):
    e = entry_for(touch(tmp_path / "clips", "a.mp4"))
    run, calls = fake_ffmpeg(writes_at=(0.0,))
    assert make_thumb(e, tmp_path / "cache", runner=run) is not None
    assert [c[c.index("-ss") + 1] for c in calls] == ["3.000", "0.000"]


def test_no_thumbnail_when_ffmpeg_cannot_read_the_clip(tmp_path: Path):
    e = entry_for(touch(tmp_path / "clips", "a.mp4"))
    run, _ = fake_ffmpeg(writes_at=())
    assert make_thumb(e, tmp_path / "cache", runner=run) is None


def test_refuses_a_thumbnail_cache_inside_the_clips_folder(tmp_path: Path):
    e = entry_for(touch(tmp_path, "a.mp4"))
    run, calls = fake_ffmpeg()
    with pytest.raises(ValueError):
        make_thumb(e, tmp_path / ".thumbs", runner=run)
    assert calls == []


def test_thumbnail_command_only_reads_the_clip(tmp_path: Path):
    src, dst = tmp_path / "clip.mp4", tmp_path / "cache" / "t.png"
    cmd = thumb_command(src, dst, 3.0)
    assert cmd[cmd.index("-i") + 1] == str(src)
    assert cmd.count(str(src)) == 1 and cmd[-1] == str(dst)
    assert cmd[cmd.index("-frames:v") + 1] == "1"


# --- formatting ---------------------------------------------------------------


def test_formats():
    assert fmt_kill(32.14) == "0:32.1"
    assert fmt_kill(75.0) == "1:15.0"
    assert fmt_length(22.7) == "22.7 s"
    assert fmt_length(83.4) == "1:23.4"
    assert snap_slider(2.04) == 2.0 and snap_slider(-1) == 0.0 and snap_slider(9) == 5.0


# --- detection ------------------------------------------------------------------


class CountingDetector:
    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, path):
        self.calls.append(Path(path))
        value = self.table[Path(path).name]
        if isinstance(value, Exception):
            raise value
        kills, duration = value
        return SimpleNamespace(kills=list(kills), duration=duration)


A, B, C = Path("a.mp4"), Path("b.mp4"), Path("c.mp4")
TABLE = {"a.mp4": ([10.0, 30.0], 60.0), "b.mp4": ([], 40.0), "c.mp4": OSError("unreadable")}


def test_detect_all_reports_progress_and_keeps_going_past_a_bad_clip():
    seen = []
    found = detect_all([A, C, B], CountingDetector(TABLE), lambda d, t, p: seen.append((d, t)))
    assert seen == [(1, 3), (2, 3), (3, 3)]
    assert found[A] == Found((10.0, 30.0), 60.0)
    assert found[C].error and "unreadable" in found[C].error
    assert found[B].kills == ()


def test_detect_all_stops_when_cancelled():
    det = CountingDetector(TABLE)
    found = detect_all([A, B], det, cancel=lambda: len(det.calls) >= 1)
    assert list(found) == [A]


# --- session ----------------------------------------------------------------------


def session_with(*paths, before=2.0, after=1.0, auto=False
                 ) -> tuple[MontageSession, CountingDetector]:
    """Manual mode (Automatic unticked) unless ``auto``: the chunk 3 rules."""
    s = MontageSession(before, after, auto=auto)
    for p in paths:
        s.toggle(p)
    det = CountingDetector(TABLE)
    s.add_found(detect_all(s.needs_detection(), det))
    return s, det


def test_ticking_builds_the_order_and_unticking_removes():
    s = MontageSession()
    for p in (A, B, C):
        assert s.toggle(p) is True
    assert s.toggle(B) is False
    assert s.order == [A, C]
    assert s.is_selected(A) and not s.is_selected(B)


def test_up_and_down_reorder_and_stop_at_the_ends():
    s = MontageSession()
    for p in (A, B, C):
        s.toggle(p)
    assert s.move(C, -1) and s.order == [A, C, B]
    assert not s.move(A, -1)
    assert not s.move(B, +1)
    assert s.move_to(2, 0) and s.order == [B, A, C]


def test_only_new_clips_need_detecting():
    s, det = session_with(A)
    s.toggle(B)
    assert s.needs_detection() == [B]


def test_unticking_a_kill_replans_without_detecting_again():
    s, det = session_with(A)
    assert [seg for seg in s.plans()[0].cuts.segments] == [(8.0, 11.0), (28.0, 31.0)]
    s.set_kill(A, 30.0, keep=False)
    assert [tuple(seg) for seg in s.plans()[0].cuts.segments] == [(8.0, 11.0)]
    s.set_kill(A, 30.0, keep=True)
    assert len(s.plans()[0].cuts.segments) == 2
    assert det.calls == [A]


def test_moving_a_slider_replans_without_detecting_again():
    s, det = session_with(A)
    before = s.total_seconds()
    assert s.set_before(3.0) is True
    assert s.total_seconds() == pytest.approx(before + 2.0)
    assert s.set_before(3.02) is False     # same 0.1 step: nothing to do
    assert det.calls == [A]


def test_review_flags_clips_without_kills_and_says_why():
    s, _ = session_with(A, B)
    rows = {r.path: r for r in s.review()}
    assert rows[B].flagged and rows[B].note == "no kills found - last 5 s kept"
    assert rows[B].seconds == 5.0
    assert not rows[A].flagged and rows[A].kills == ((10.0, True), (30.0, True))
    for k in (10.0, 30.0):
        s.set_kill(A, k, keep=False)
    rows = {r.path: r for r in s.review()}
    assert rows[A].note == "all kills unticked - last 5 s kept"
    assert rows[A].kills == ((10.0, False), (30.0, False))


def test_an_unreadable_clip_is_shown_but_left_out_of_the_montage():
    s, _ = session_with(A, C)
    assert [r.path for r in s.review()] == [A, C]
    assert s.review()[1].error
    assert [p.path for p in s.plans()] == [A]


def test_plans_follow_the_montage_order():
    s, _ = session_with(A, B)
    s.move(B, -1)
    assert [p.path for p in s.plans()] == [B, A]


def test_total_length_matches_the_pieces_that_will_render():
    s, _ = session_with(A, B)
    assert s.total_seconds() == pytest.approx(3.0 + 3.0 + 5.0)


# --- automatic mode (chunk 5) -------------------------------------------------------

AUTO_TABLE = {"one.mp4": ([30.0], 60.0), "none.mp4": ([], 40.0),
              "triple.mp4": ([10.0, 12.0, 14.0], 60.0), "double.mp4": ([20.0, 21.0], 60.0)}


def auto_session(*names):
    s = MontageSession()
    for n in names:
        s.toggle(Path(n))
    det = CountingDetector(AUTO_TABLE)
    s.add_found(detect_all(s.needs_detection(), det))
    return s, det


def test_automatic_is_the_default_and_climp_orders_the_clips():
    s, _ = auto_session("one.mp4", "none.mp4", "triple.mp4", "double.mp4")
    assert s.auto
    assert [p.path.name for p in s.plans()] == ["triple.mp4", "one.mp4", "double.mp4"]
    rows = s.review()
    assert [r.path.name for r in rows] == ["triple.mp4", "one.mp4", "double.mp4", "none.mp4"]
    assert rows[0].role == "hook" and rows[2].role == "ending"
    assert rows[3].flagged and rows[3].note == "left out: no kills found"
    assert any("kept as one piece" in n for n in rows[0].notes)
    assert s.summary().startswith("Climp's plan: 3 clips")


def test_automatic_mode_still_lets_kip_untick_a_kill():
    s, det = auto_session("triple.mp4", "one.mp4")
    s.set_kill(Path("one.mp4"), 30.0, keep=False)
    assert [p.path.name for p in s.plans()] == ["triple.mp4"]
    assert s.review()[-1].note == "left out: all its kills are unticked"
    assert det.calls == [Path("triple.mp4"), Path("one.mp4")]        # no detection again


def test_turning_automatic_off_uses_kips_order_and_the_sliders():
    s, _ = auto_session("one.mp4", "triple.mp4")
    assert s.set_auto(False) is True
    assert [p.path.name for p in s.plans()] == ["one.mp4", "triple.mp4"]
    assert s.plans()[0].cuts.segments == ((28.0, 31.0),)
    assert s.summary() is None
    assert s.set_auto(False) is False


def test_detect_all_keeps_loudness_and_spectate_for_the_auto_plan():
    def det(path):
        return SimpleNamespace(kills=[30.0], duration=60.0, loudness=[-30.0] * 600,
                               spectate=[(10.0, 20.0)], spectate_kills=[15.0])
    found = detect_all([A], det)[A]
    assert found.loudness == tuple([-30.0] * 600)
    assert found.spectate == ((10.0, 20.0),) and found.spectate_kills == (15.0,)
    s = MontageSession()
    s.toggle(A)
    s.add_found({A: found})
    assert any("seen while spectating" in n for n in s.review()[0].notes)


# --- controller ---------------------------------------------------------------------


def test_only_one_window_at_a_time():
    ctl = MontageController()
    opened, release = [], threading.Event()

    def launch():
        opened.append(1)
        release.wait(5)

    assert ctl.open_window(launch) is True
    assert ctl.open_window(launch) is False          # second click: no second window
    assert ctl.raise_requested.is_set()               # ...the open one comes forward
    release.set()
    for _ in range(100):
        if not ctl.window_open:
            break
        time.sleep(0.01)
    assert ctl.open_window(lambda: None, thread=False) is True   # closed: opens again
    assert opened == [1]


def test_a_crashing_window_does_not_block_the_next_one():
    ctl = MontageController()

    def boom():
        raise RuntimeError("no display")

    ctl.open_window(boom, thread=False)
    assert not ctl.window_open


def blocking_factory(tmp_path: Path, gate: threading.Event, fail=False):
    def renderer(pieces, work_dir, use_nvenc=True, progress=None, cancel=None):
        for i, _ in enumerate(pieces):
            if not gate.wait(5):
                raise RuntimeError("test timed out")
            if cancel and cancel():
                from climp.montage.render import Cancelled
                raise Cancelled("stop")
            progress(i + 1, len(pieces))
        if fail:
            raise RuntimeError("ffmpeg failed")
        return Path(work_dir) / "montage.mp4"

    return lambda plans, **kw: MontageJob(plans, work_root=tmp_path, renderer=renderer, **kw)


def test_render_status_for_the_tray(tmp_path: Path):
    gate = threading.Event()
    ctl = MontageController(blocking_factory(tmp_path, gate))
    finished = []
    ctl.on_finished = finished.append
    assert ctl.status_text() is None
    s, _ = session_with(A, B)
    job = ctl.start(s.plans())
    for _ in range(100):
        if job.state == "rendering":
            break
        time.sleep(0.01)
    assert ctl.busy
    assert ctl.status_text() == "Montage: rendering 0/3"
    with pytest.raises(RuntimeError):
        ctl.start(s.plans())                     # one render at a time
    gate.set()
    assert job.wait(5)
    assert ctl.status_text() == "Montage: done" and not ctl.busy
    assert finished == [job]


def test_cancel_stops_the_render(tmp_path: Path):
    gate = threading.Event()
    ctl = MontageController(blocking_factory(tmp_path, gate))
    s, _ = session_with(A)
    job = ctl.start(s.plans())
    ctl.cancel()
    gate.set()
    assert job.wait(5)
    assert ctl.status_text() == "Montage: cancelled"


def test_nothing_to_render_is_refused(tmp_path: Path):
    ctl = MontageController(blocking_factory(tmp_path, threading.Event()))
    with pytest.raises(ValueError):
        ctl.start([])
    assert ctl.job is None
