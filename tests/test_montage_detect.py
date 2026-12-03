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


CH, CW = D.COUNT_H, D.COUNT_W


def counts(n: int) -> np.ndarray:
    """n frames of the top-left corner: dark gameplay, no countdown."""
    rng = np.random.default_rng(1)
    return rng.integers(20, 60, size=(n, CH, CW, 3), dtype=np.uint8)


def show_countdown(frames: np.ndarray, start: int, stop: int, level: float = 1.0) -> None:
    """Crisp yellow "9s"-like blocks, the respawn countdown's colour (250, 209, 44)."""
    colour = (np.array([250, 209, 44]) * level).astype(np.uint8)
    for x0, x1 in ((8, 30), (36, 44), (52, 74), (80, 88)):      # strokes of the digits
        frames[start:stop, 6:80, x0:x1] = colour
    frames[start:stop, 6:16, 8:74] = colour


def show_glow(frames: np.ndarray, start: int, stop: int) -> None:
    """A soft yellow-green screen glow: same hue, but a smooth gradient, no edges."""
    ramp = np.linspace(1.0, 0.1, CW)[None, :, None] * np.linspace(1.0, 0.6, CH)[:, None, None]
    frames[start:stop] = (np.array([250, 209, 44]) * ramp).astype(np.uint8)


def test_the_countdown_makes_a_spectate_span():
    c = counts(300)
    show_countdown(c, 50, 120)
    show_countdown(c, 125, 160, level=0.35)          # dimmed under the scoreboard, after a fade
    assert D.spectate_spans(c) == [(5.0, 16.0)]


def test_a_short_flash_of_yellow_is_not_spectating():
    c = counts(300)
    show_countdown(c, 50, 60)
    assert D.spectate_spans(c) == []


def test_a_soft_yellow_glow_is_not_spectating():
    # Seen on Dec 3 (clip 2026.10.03 17.21): an ultimate's glow lost Kip a double kill.
    c = counts(300)
    show_glow(c, 50, 150)
    assert D.spectate_spans(c) == []


def test_kills_seen_while_spectating_are_dropped(monkeypatch, tmp_path):
    clip = tmp_path / "Marvel Rivals 2026.03.15 - 02.35.28.03.DVR.mp4"
    clip.write_bytes(b"original")
    f, c = feed(300), counts(300)
    put(f, 20, 60, seed=1)                # Kip's own kill at 2.0 s
    show_countdown(c, 90, 200)            # dead from 9 s to 20 s
    put(f, 130, 170, seed=2)              # "his" kill at 13 s: the player he is watching
    put(f, 240, 280, seed=3)              # Kip's own kill at 24 s, after respawning
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        if "-vn" in cmd:                  # the loudness pass: no audio here
            return subprocess.CompletedProcess(cmd, 0, stdout=b"")
        both = np.concatenate([f, c], axis=2)
        return subprocess.CompletedProcess(cmd, 0, stdout=both.tobytes() + b"\x00" * 7)

    monkeypatch.setattr(D.subprocess, "run", fake_run)
    result = D.detect(clip)
    assert result.kills == [2.0, 24.0]
    assert result.spectate_kills == (13.0,)
    assert result.spectate == ((9.0, 20.0),)
    assert result.loudness is None
    assert clip.read_bytes() == b"original"


def test_detect_reads_only_the_two_crops_in_one_pass(monkeypatch, tmp_path):
    clip = tmp_path / "Marvel Rivals 2026.12.02 - 00.00.46.147.DVR.mp4"
    clip.write_bytes(b"original")
    f = feed(100)
    put(f, 15, 60, seed=3)
    both = np.concatenate([f, counts(100)], axis=2)
    audio = (np.sin(np.arange(D.LOUDNESS_RATE * 10) / 5) * 8000).astype(np.int16)
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        if "-vn" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=audio.tobytes())
        return subprocess.CompletedProcess(cmd, 0, stdout=both.tobytes() + b"\x00" * 7)

    monkeypatch.setattr(D.subprocess, "run", fake_run)
    result = D.detect(clip)
    assert result.kills == [1.5]
    assert result.duration == pytest.approx(10.0)
    assert result.method == "light-bar"
    assert len(result.loudness) == 100 and -30 < result.loudness[0] < 0
    video, sound = seen
    assert video[video.index("-i") + 1] == str(clip)
    graph = video[video.index("-filter_complex") + 1]
    assert f"crop={W}:{H}:{D.FEED_X}:{D.FEED_Y}" in graph
    assert f"crop={CW}:{CH}:{D.COUNT_X}:{D.COUNT_Y}" in graph
    assert video[-1] == "-" and sound[-1] == "-"          # output goes to a pipe
    assert "0:a:0?" in sound                              # game audio, track 1 only
    assert clip.read_bytes() == b"original"               # the clip is untouched


def test_the_combined_pass_matches_the_plain_feed_crop():
    """The feed half must be pixel-identical to chunk 1's -vf crop (thresholds were tuned on it)."""
    import shutil
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "test.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=1920x1080:rate=30:duration=1", "-pix_fmt", "yuv420p",
                        str(src)], check=True)
        plain = D.read_feed(src)
        feed_half, count_half = D.read_feed_and_countdown(src)
        assert plain.shape == feed_half.shape and count_half.shape[1:] == (CH, CW, 3)
        assert np.array_equal(plain, feed_half)


def test_labels_list_spectate_kills_and_kills_to_keep():
    data = json.loads((ROOT / "tools" / "montage_labels.json").read_text())
    assert len(data["spectate"]) >= 3
    assert sum(len(v) for v in data["spectate"].values()) >= 5
    assert data["keep"]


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
