"""Montage chunk 1: finding Kip's own kills in the kill feed.

The detector is pure numpy over kill-feed crops, so these tests draw small
synthetic feeds: dark gameplay, and a light grey "own kill" bar with dark
name text and a red victim name, the way Marvel Rivals draws Kip's kills.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from climp.montage import detect as D

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import eval_montage  # noqa: E402

H, W = D.FEED_H, D.FEED_W


def feed(n: int) -> np.ndarray:
    """n frames of dark, slightly noisy gameplay behind the feed."""
    rng = np.random.default_rng(0)
    return rng.integers(20, 60, size=(n, H, W, 3), dtype=np.uint8)


def own_bar(seed: int) -> np.ndarray:
    """One light own-kill bar for slot 1: grey, dark text, red victim name."""
    rng = np.random.default_rng(seed)
    rows = D.SLOT1_ROWS.stop - D.SLOT1_ROWS.start
    bar = np.full((rows, W, 3), 185, dtype=np.uint8)
    text = rng.random((rows, W)) < 0.3
    bar[text] = 40
    bar[6:13, 230:262] = (210, 40, 40)          # red victim name
    return bar


def put(frames: np.ndarray, start: int, stop: int, seed: int) -> None:
    frames[start:stop, D.SLOT1_ROWS] = own_bar(seed)


def seconds(frames: np.ndarray) -> list[float]:
    return [i / D.SAMPLE_FPS for i in D.kill_frames(frames)]


def test_empty_and_quiet_feeds_have_no_kills():
    assert D.kill_frames(feed(0)) == []
    assert D.kill_frames(feed(100)) == []


def test_an_own_kill_bar_is_one_kill_at_its_arrival():
    f = feed(120)
    put(f, 20, 70, seed=1)
    assert seconds(f) == [2.0]


def test_a_new_own_kill_replacing_the_first_is_a_second_kill():
    f = feed(120)
    put(f, 20, 40, seed=1)
    put(f, 40, 90, seed=2)
    assert seconds(f) == [2.0, 4.0]


def test_the_same_bar_flickering_is_not_counted_twice():
    f = feed(120)
    put(f, 20, 70, seed=1)
    f[30] = feed(1)[0]          # one blurred / dropped sample mid-bar
    assert seconds(f) == [2.0]


def test_a_white_flash_is_not_a_kill():
    f = feed(120)
    f[30:45] = 200              # light above, in and below the slot
    assert D.kill_frames(f) == []


def test_a_light_bar_without_a_red_victim_is_not_kips_kill():
    f = feed(120)
    put(f, 20, 70, seed=1)
    f[20:70, D.SLOT1_ROWS, 230:262] = (40, 90, 210)   # blue name: Kip died
    assert D.kill_frames(f) == []


def test_a_one_sample_flash_of_a_bar_is_ignored():
    f = feed(120)
    put(f, 20, 21, seed=1)
    assert D.kill_frames(f) == []


def test_detect_reads_only_the_feed_crop_and_reports_seconds(monkeypatch, tmp_path):
    clip = tmp_path / "Marvel Rivals 2026.12.02 - 00.00.46.147.DVR.mp4"
    clip.write_bytes(b"original")
    f = feed(100)
    put(f, 15, 60, seed=3)
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=f.tobytes() + b"\x00" * 7)

    monkeypatch.setattr(D.subprocess, "run", fake_run)
    result = D.detect(clip)
    assert result.kills == [1.5]
    assert result.duration == pytest.approx(10.0)
    assert result.method == "light-bar"
    cmd = seen["cmd"]
    assert cmd[cmd.index("-i") + 1] == str(clip)
    assert f"crop={W}:{H}:{D.FEED_X}:{D.FEED_Y}" in cmd[cmd.index("-vf") + 1]
    assert cmd[-1] == "-"                                # output goes to a pipe
    assert clip.read_bytes() == b"original"              # the clip is untouched


def test_labels_cover_at_least_ten_clips():
    data = json.loads((ROOT / "tools" / "montage_labels.json").read_text())
    clips = data["clips"]
    assert len(clips) >= 10
    for name, kills in clips.items():
        assert name.endswith(".mp4") and "_tiktok" not in name
        assert kills == sorted(kills) and all(k >= 0 for k in kills)


def test_scoring_counts_hits_misses_and_extras():
    tp, extra, missed = eval_montage.match([9.5, 20.0, 41.0], [10, 30, 40.5])
    assert (tp, extra, missed) == (2, [20.0], 1)
    s = eval_montage.score({"a": ([9.5, 12.0], [10])})
    assert s["tp"] == 1 and s["fp"] == 1 and s["stray"] == 0
    assert s["precision"] == 0.5 and s["recall"] == 1.0
