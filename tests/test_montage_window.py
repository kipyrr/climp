"""Drives the real montage window with fake clips, detector and renderer.

Needs a display, so it only runs when CLIMP_GUI_TESTS=1 (locally, or under
xvfb-run on Linux). CI covers the same decisions in test_montage_picker.py.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

if os.environ.get("CLIMP_GUI_TESTS") != "1":
    pytest.skip("set CLIMP_GUI_TESTS=1 to drive the real window", allow_module_level=True)

tk = pytest.importorskip("tkinter")
from tkinter import ttk  # noqa: E402

from climp.montage.job import MontageJob  # noqa: E402
from climp.montage.picker import ClipEntry, MontageController  # noqa: E402
from climp.montage.window import MontageWindow  # noqa: E402


def entries(n=3):
    base = dt.datetime(2026, 12, 2, 0, 0, 46)
    return [ClipEntry(Path(f"clip{i}.mp4"), base - dt.timedelta(hours=i), True, 1, 1)
            for i in range(n)]


def detector(path):
    table = {"clip0.mp4": ([10.0, 30.0], 60.0), "clip1.mp4": ([], 40.0), "clip2.mp4": ([5.0], 20.0)}
    kills, duration = table[Path(path).name]
    return SimpleNamespace(kills=kills, duration=duration)


def pump(w: MontageWindow, until, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        w.root.update()
        if until():
            return True
        time.sleep(0.02)
    return False


def test_pick_review_and_render(tmp_path: Path):
    gate = threading.Event()

    def renderer(pieces, work_dir, use_nvenc=True, progress=None, cancel=None):
        gate.wait(5)
        for i in range(len(pieces)):
            progress(i + 1, len(pieces))
        return Path(work_dir) / "montage.mp4"

    ctl = MontageController(lambda plans, **kw: MontageJob(plans, work_root=tmp_path,
                                                           renderer=renderer, **kw))
    w = MontageWindow(ctl, tmp_path, lister=lambda root: entries(),
                      thumb_maker=lambda e: None, detector=detector)
    try:
        w.build()
        assert len(w.tree.get_children()) == 3
        assert str(w.find_button.cget("state")) == "disabled"

        w.toggle_clip(Path("clip2.mp4"))
        w.toggle_clip(Path("clip0.mp4"))
        w.toggle_clip(Path("clip1.mp4"))
        assert w.order_box.get(0, "end")[0].startswith("1.")
        w.order_box.selection_set(2)
        w._move_selected(-1)                       # clip1 up one
        assert w.session.order == [Path("clip2.mp4"), Path("clip1.mp4"), Path("clip0.mp4")]

        w.find_kills()
        assert pump(w, lambda: w._screen == "review")
        assert "Montage length" in w.status.cget("text")
        # Automatic (default): Climp's plan is shown, the sliders are off, no-kill clip1 left out
        assert w.session.auto and str(w.before_scale.cget("state")) == "disabled"
        texts = [x.cget("text") for box in w.review_inner.winfo_children()
                 for x in ([box] if isinstance(box, ttk.Label) else box.winfo_children())
                 if isinstance(x, ttk.Label)]
        assert any(t.startswith("Climp's plan:") for t in texts)
        assert any("left out: no kills found" in t for t in texts)
        assert [p.path.name for p in w.session.plans()] == ["clip0.mp4", "clip2.mp4"]

        # Kip's own order and the sliders when he unticks Automatic
        w.auto_var.set(False)
        w._auto_toggled()
        assert str(w.before_scale.cget("state")) == "normal"
        assert [p.path.name for p in w.session.plans()] == ["clip2.mp4", "clip1.mp4", "clip0.mp4"]
        total = w.session.total_seconds()

        w._kill_changed(Path("clip0.mp4"), 30.0, SimpleNamespace(get=lambda: False))
        assert w.session.total_seconds() == pytest.approx(total - 3.0)

        w.before_scale.set(3.0)
        assert pump(w, lambda: w.session.before == 3.0)

        w.make_montage()
        assert ctl.busy
        assert str(w.make_button.cget("state")) == "disabled"
        gate.set()
        assert pump(w, lambda: ctl.job.state == "done")
        assert pump(w, lambda: "Montage ready" in w.job_label.cget("text"))
    finally:
        gate.set()
        w.teardown()


def test_finished_montage_shows_its_final_path_and_opens_the_folder(tmp_path: Path):
    from climp.drive import ResumableUpload
    from climp.montage.finish import MontageFinisher

    def renderer(pieces, work_dir, use_nvenc=True, progress=None, cancel=None):
        Path(work_dir).mkdir(parents=True)
        (Path(work_dir) / "montage.mp4").write_bytes(b"m" * 100)
        progress(len(pieces), len(pieces))
        return Path(work_dir) / "montage.mp4"

    class Request:
        def next_chunk(self, num_retries=0):
            return None, {"id": "x"}

    class Client:
        def build_upload(self, path, folder_id, session_uri=None):
            return ResumableUpload(Request())

    opened = []
    out = tmp_path / "montages"
    fin = MontageFinisher(out, client_factory=Client, folder_id=lambda: "gc", opener=opened.append)
    ctl = MontageController(lambda plans, **kw: MontageJob(plans, renderer=renderer, **kw),
                            finisher=fin)
    w = MontageWindow(ctl, tmp_path, lister=lambda root: entries(),
                      thumb_maker=lambda e: None, detector=detector)
    try:
        w.build()
        assert str(w.folder_button.cget("state")) != "disabled"
        w.toggle_clip(Path("clip0.mp4"))
        w.find_kills()
        assert pump(w, lambda: w._screen == "review")
        w.make_montage()
        assert pump(w, lambda: "(in Drive)" in w.job_label.cget("text"))
        final = ctl.last_montage
        assert final.parent == out and final.name.startswith("Montage ") and final.exists()
        assert str(final) in w.job_label.cget("text")
        w.folder_button.invoke()
        assert opened == [final]
    finally:
        w.teardown()
