"""Montage chunk 4: final name, Drive upload, status report, tidy-up, Explorer."""

import datetime as dt
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from climp.drive import ResumableUpload
from climp.montage.finish import (
    MontageFinisher,
    cap_thumbs,
    clean_work,
    final_name,
    free_path,
    publish,
    remove_work_dir,
    reveal,
    upload_file,
)
from climp.montage.job import MontageJob, plan_clip
from climp.montage.picker import MontageController

WHEN = dt.datetime(2026, 12, 3, 1, 50, 1)


# --- fakes --------------------------------------------------------------------------


class FakeRequest:
    def __init__(self, total: int, chunks: int = 3, fail_at: int | None = None):
        self.total, self.chunks, self.fail_at, self.calls = total, chunks, fail_at, 0

    def next_chunk(self, num_retries=0):
        self.calls += 1
        if self.fail_at == self.calls:
            raise OSError("connection reset")
        if self.calls < self.chunks:
            done = self.total * self.calls // self.chunks
            return SimpleNamespace(resumable_progress=done, total_size=self.total), None
        return None, {"id": "drive-id", "webViewLink": "https://drive.example/x"}


class FakeClient:
    def __init__(self, fail_at=None):
        self.fail_at, self.uploads = fail_at, []

    def build_upload(self, path, folder_id, session_uri=None):
        self.uploads.append((Path(path), folder_id))
        return ResumableUpload(FakeRequest(Path(path).stat().st_size, fail_at=self.fail_at))


def fake_renderer(pieces, work_dir, use_nvenc=True, progress=None, cancel=None):
    work_dir.mkdir(parents=True)
    (work_dir / "piece_0001.mov").write_bytes(b"p" * 10)
    out = work_dir / "montage.mp4"
    out.write_bytes(b"m" * 1000)
    progress(len(pieces), len(pieces))
    return out


def rendering_job(tmp_path: Path, **kw) -> MontageJob:
    return MontageJob([plan_clip(Path("a.mp4"), [30.0], 90.0)], work_root=tmp_path / "montages" / ".work",
                      renderer=fake_renderer, **kw)


def finished_job(tmp_path: Path) -> MontageJob:
    job = rendering_job(tmp_path)
    job.start()
    assert job.wait(5) and job.state == "done"
    return job


# --- names --------------------------------------------------------------------------


def test_final_name_is_what_kip_asked_for():
    assert final_name(WHEN) == "Montage 2026-12-03 0150.mp4"


def test_free_path_never_overwrites(tmp_path: Path):
    (tmp_path / "Montage 2026-12-03 0150.mp4").write_bytes(b"x")
    (tmp_path / "Montage 2026-12-03 0150 (2).mp4").write_bytes(b"x")
    assert free_path(tmp_path, "Montage 2026-12-03 0150.mp4").name == "Montage 2026-12-03 0150 (3).mp4"


# --- publish ------------------------------------------------------------------------


def test_publish_moves_the_montage_and_removes_its_work_folder(tmp_path: Path):
    job = finished_job(tmp_path)
    out = tmp_path / "montages"
    final = publish(job, out, when=WHEN)
    assert final == out / "Montage 2026-12-03 0150.mp4"
    assert final.read_bytes() == b"m" * 1000
    assert not job.work_dir.exists()
    assert job.work_dir.parent.is_dir()  # .work itself stays


def test_two_montages_in_one_minute_both_survive(tmp_path: Path):
    out = tmp_path / "montages"
    first = publish(finished_job(tmp_path), out, when=WHEN)
    time.sleep(1.1)  # a new work folder name (one per second)
    second = publish(finished_job(tmp_path), out, when=WHEN)
    assert first.exists() and second.exists() and second.name.endswith("(2).mp4")


def test_publish_refuses_a_folder_inside_the_clips_folder(tmp_path: Path):
    job = finished_job(tmp_path)
    clips = tmp_path / "clips"
    clips.mkdir()
    with pytest.raises(ValueError):
        publish(job, clips / "montages", clips_root=clips, when=WHEN)
    assert job.result.exists() and list(clips.iterdir()) == []


def test_publish_without_a_rendered_file_fails(tmp_path: Path):
    job = rendering_job(tmp_path)
    job.result = tmp_path / "nope.mp4"
    with pytest.raises(FileNotFoundError):
        publish(job, tmp_path / "montages", when=WHEN)


def test_job_with_finisher_ends_with_the_final_path(tmp_path: Path):
    out = tmp_path / "montages"
    job = rendering_job(tmp_path, finisher=lambda j: publish(j, out, when=WHEN))
    job.start()
    assert job.wait(5)
    assert job.state == "done" and job.result == out / "Montage 2026-12-03 0150.mp4"


def test_a_failed_save_fails_the_job_with_a_clear_message(tmp_path: Path):
    def finisher(job):
        raise PermissionError("disk full")

    job = rendering_job(tmp_path, finisher=finisher)
    job.start()
    assert job.wait(5)
    assert job.state == "failed" and "could not save the montage" in job.error
    assert (job.work_dir / "montage.mp4").exists(), "the render is kept when saving fails"


# --- tidying ------------------------------------------------------------------------


def make_work(root: Path, name: str, age_hours: float) -> Path:
    d = root / name
    d.mkdir(parents=True)
    f = d / "piece_0001.mov"
    f.write_bytes(b"x")
    t = time.time() - age_hours * 3600
    os.utime(f, (t, t))
    os.utime(d, (t, t))
    return d


def test_clean_work_removes_only_old_work_folders(tmp_path: Path):
    root = tmp_path / ".work"
    old = make_work(root, "20261201-120000", 30)
    recent = make_work(root, "20261203-010000", 2)
    active = make_work(root, "20261202-090000", 30)
    odd = make_work(root, "keep me", 30)
    removed = clean_work(root, keep_hours=24, active=[active])
    assert removed == [old]
    assert not old.exists() and recent.exists() and active.exists() and odd.exists()


def test_remove_work_dir_refuses_anything_else(tmp_path: Path):
    root = tmp_path / ".work"
    elsewhere = make_work(tmp_path / "other", "20261201-120000", 30)
    badname = make_work(root, "clips", 30)
    assert not remove_work_dir(elsewhere, root) and elsewhere.exists()
    assert not remove_work_dir(badname, root) and badname.exists()


def test_cap_thumbs_keeps_the_newest(tmp_path: Path):
    thumbs = tmp_path / ".thumbs"
    thumbs.mkdir()
    for i in range(6):
        p = thumbs / f"{i}.png"
        p.write_bytes(b"x")
        os.utime(p, (1000 + i, 1000 + i))
    (thumbs / "notes.txt").write_text("not a thumbnail")
    assert cap_thumbs(thumbs, max_files=4) == 2
    assert sorted(p.name for p in thumbs.iterdir()) == ["2.png", "3.png", "4.png", "5.png", "notes.txt"]


# --- Drive --------------------------------------------------------------------------


def test_upload_file_sends_chunks_and_reports_progress(tmp_path: Path):
    f = tmp_path / "Montage.mp4"
    f.write_bytes(b"m" * 300)
    seen = []
    meta = upload_file(f, FakeClient(), "folder", lambda d, t: seen.append((d, t)))
    assert meta["id"] == "drive-id"
    assert seen == [(100, 300), (200, 300)]


def test_finisher_upload_marks_the_job(tmp_path: Path):
    job = finished_job(tmp_path)
    client = FakeClient()
    fin = MontageFinisher(tmp_path / "montages", client_factory=lambda: client, folder_id=lambda: "gc")
    fin.upload(job)
    assert job.upload_state == "uploaded" and job.drive_link == "https://drive.example/x"
    assert client.uploads == [(job.result, "gc")]
    assert job.upload_done == job.upload_total == 1000


def test_finisher_upload_when_signed_out_keeps_the_file(tmp_path: Path):
    job = finished_job(tmp_path)
    fin = MontageFinisher(tmp_path / "montages", client_factory=FakeClient, folder_id=lambda: None)
    fin.upload(job)
    assert job.upload_state == "failed" and "not signed in" in job.upload_error
    assert job.result.exists()


def test_status_board_lines(tmp_path: Path):
    lines = []
    fin = MontageFinisher(tmp_path / "montages", reporter=lambda *a: lines.append(a))
    job = finished_job(tmp_path)
    job.result = tmp_path / "Montage 2026-12-03 0150.mp4"
    job.upload_state = "uploaded"
    fin.report(job)
    job.upload_state, job.upload_error = "failed", "timed out"
    fin.report(job)
    job.state, job.error = "failed", "ffmpeg failed (1)"
    fin.report(job)
    job.state = "cancelled"
    fin.report(job)
    assert lines == [
        ("ok", "Montage uploaded to Drive: Montage 2026-12-03 0150.mp4 (0:03)"),
        ("failed", "Montage saved, Drive upload failed: timed out"),
        ("failed", "Montage failed: ffmpeg failed (1)"),
    ]


# --- the whole thing through the controller ------------------------------------------


def controller(tmp_path: Path, client, lines, folder="gc"):
    clips = tmp_path / "clips"
    clips.mkdir(exist_ok=True)
    fin = MontageFinisher(tmp_path / "montages", clips_root=lambda: clips,
                          client_factory=lambda: client, folder_id=lambda: folder,
                          reporter=lambda *a: lines.append(a))

    def factory(plans, **kw):  # the controller adds work_root and finisher
        return MontageJob(plans, renderer=fake_renderer, **kw)

    return MontageController(factory, finisher=fin), clips


def wait_for(cond, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_render_save_upload_report_end_to_end(tmp_path: Path):
    lines, client = [], FakeClient()
    ctl, clips = controller(tmp_path, client, lines)
    (clips / "Marvel Rivals 2026.12.02 - 00.00.46.147.DVR.mp4").write_bytes(b"clip")
    before = {p: p.stat().st_mtime_ns for p in clips.iterdir()}
    finished, uploaded = [], threading.Event()
    ctl.on_finished = finished.append
    ctl.on_uploaded = lambda job: uploaded.set()

    job = ctl.start([plan_clip(clips / "Marvel Rivals 2026.12.02 - 00.00.46.147.DVR.mp4", [30.0], 90.0)])
    assert uploaded.wait(5)
    assert finished == [job] and job.state == "done"
    assert job.result.parent == tmp_path / "montages"
    assert job.result.name == final_name(job.started_at)
    assert not job.work_dir.exists()
    assert ctl.last_montage == job.result
    assert ctl.status_text() == "Montage: done, in Drive"
    assert lines == [("ok", f"Montage uploaded to Drive: {job.result.name} (0:03)")]
    assert {p: p.stat().st_mtime_ns for p in clips.iterdir()} == before, "clips untouched"


def test_a_failed_upload_can_be_retried(tmp_path: Path):
    lines = []
    client = FakeClient(fail_at=2)
    ctl, clips = controller(tmp_path, client, lines)
    uploaded = []
    ctl.on_uploaded = uploaded.append
    job = ctl.start([plan_clip(clips / "a.mp4", [30.0], 90.0)])
    assert wait_for(lambda: len(uploaded) == 1)
    assert job.upload_state == "failed" and ctl.can_retry_upload
    assert ctl.status_text() == "Montage: done, Drive upload failed"
    assert lines[-1][0] == "failed"

    client.fail_at = None
    assert ctl.retry_upload()
    assert wait_for(lambda: len(uploaded) == 2)
    assert job.upload_state == "uploaded" and not ctl.can_retry_upload
    assert lines[-1][0] == "ok"


def test_the_window_can_render_again_while_the_upload_runs(tmp_path: Path):
    gate = threading.Event()

    class SlowClient(FakeClient):
        def build_upload(self, path, folder_id, session_uri=None):
            gate.wait(5)
            return super().build_upload(path, folder_id)

    lines = []
    ctl, clips = controller(tmp_path, SlowClient(), lines)
    job = ctl.start([plan_clip(clips / "a.mp4", [30.0], 90.0)])
    assert wait_for(lambda: ctl.status_text().startswith("Montage: uploading to Drive"))
    assert not ctl.busy, "the upload does not block the next montage"
    gate.set()
    assert wait_for(lambda: job.upload_state == "uploaded")


# --- Explorer -----------------------------------------------------------------------


def test_reveal_selects_the_montage_or_opens_the_folder(tmp_path: Path):
    opened = []
    folder = tmp_path / "montages"
    reveal(None, folder, opened.append)
    f = folder / "Montage.mp4"
    f.write_bytes(b"x")
    reveal(f, folder, opened.append)
    reveal(folder / "gone.mp4", folder, opened.append)
    assert opened == [folder, f, folder]


def test_clean_work_keeps_a_finished_montage_from_an_old_folder(tmp_path: Path):
    """Like Kip's Dec 3 try, rendered before chunk 4 into .work\\20261203-015001."""
    montages = tmp_path / "montages"
    old = make_work(montages / ".work", "20261203-015001", 30)
    (old / "montage.mp4").write_bytes(b"kip's montage")
    t = time.time() - 30 * 3600
    for p in (old / "montage.mp4", old):
        os.utime(p, (t, t))
    assert clean_work(montages / ".work", keep_hours=24) == [old]
    kept = montages / "Montage 2026-12-03 0150.mp4"
    assert kept.read_bytes() == b"kip's montage" and not old.exists()
