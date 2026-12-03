"""Montage job: planning and the background thread (renderer faked)."""

import subprocess
import sys
import threading
from pathlib import Path

from climp.montage.detect import Detection
from climp.montage.job import MontageJob, pieces_for, plan_clip, plan_clips
from climp.montage.render import Cancelled, Piece


def test_plan_clips_detects_and_cuts_in_order():
    found = {"a.mp4": Detection([30.0], 90.0), "b.mp4": Detection([], 60.0)}
    plans = plan_clips([Path("a.mp4"), Path("b.mp4")], detector=lambda p: found[Path(p).name])
    assert [p.flagged for p in plans] == [False, True]
    assert pieces_for(plans) == [Piece(Path("a.mp4"), 28.0, 31.0), Piece(Path("b.mp4"), 55.0, 60.0)]


def test_pieces_follow_the_clip_order_kip_chose():
    plans = [plan_clip(Path("late.mp4"), [10], 60), plan_clip(Path("early.mp4"), [50, 5], 60)]
    assert [(p.src.name, p.start) for p in pieces_for(plans)] == [
        ("late.mp4", 8.0), ("early.mp4", 3.0), ("early.mp4", 48.0)]


def test_job_renders_on_its_own_thread(tmp_path):
    seen = {}

    def renderer(pieces, work_dir, use_nvenc, progress, cancel):
        seen["thread"] = threading.current_thread().name
        seen["pieces"] = pieces
        for i in range(len(pieces)):
            progress(i + 1, len(pieces))
        return work_dir / "montage.mp4"

    done = threading.Event()
    job = MontageJob([plan_clip(Path("a.mp4"), [30], 90)], work_root=tmp_path,
                     renderer=renderer, on_done=lambda j: done.set())
    assert job.state == "queued" and job.total_pieces == 1
    job.start()
    assert job.wait(5) and done.is_set()
    assert job.state == "done" and job.result == job.work_dir / "montage.mp4"
    assert seen["thread"] == "climp-montage" != threading.current_thread().name
    assert job.done_pieces == 1
    assert tmp_path in job.work_dir.parents


def test_job_failure_is_contained(tmp_path):
    def renderer(*a, **k):
        raise RuntimeError("ffmpeg failed (1): boom")

    job = MontageJob([plan_clip(Path("a.mp4"), [30], 90)], work_root=tmp_path, renderer=renderer).start()
    assert job.wait(5)
    assert job.state == "failed" and "boom" in job.error and job.result is None


def test_job_can_be_cancelled(tmp_path):
    gate = threading.Event()

    def renderer(pieces, work_dir, use_nvenc, progress, cancel):
        gate.wait(5)
        if cancel():
            raise Cancelled("stopped")
        return work_dir / "montage.mp4"

    job = MontageJob([plan_clip(Path("a.mp4"), [30], 90)], work_root=tmp_path, renderer=renderer).start()
    job.cancel()
    gate.set()
    assert job.wait(5) and job.state == "cancelled"


def test_job_never_loads_the_upload_queue():
    code = "import sys, climp.montage.job; print('climp.db' in sys.modules, 'climp.uploader' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).resolve().parents[1]).stdout.split()
    assert out == ["False", "False"]
