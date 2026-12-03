"""Montage render: ffmpeg commands, a real end-to-end render, and A/V sync.

The end-to-end test builds a fake 1920x1080 clip where a white flash and a
beep happen together every second, renders two cuts from it, and checks that
in the montage every flash still lands on its beep. Skipped without ffmpeg.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

import tt_edit
from climp.montage.render import (FPS, SAMPLES_PER_FRAME, Piece, join_command, piece_command,
                                  piece_name, render_montage)

SRC = Path("E:/Marvel Rivals/clip.mp4")
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg not installed")


def test_piece_frames_are_exact_at_60fps():
    assert Piece(SRC, 10.0, 13.0).frames == 180
    assert Piece(SRC, 10.0, 10.0).frames == 1
    assert Piece(SRC, 1.0, 2.508).frames == 90


def test_piece_command_reads_the_clip_and_writes_elsewhere():
    dst = Path("C:/work/piece.mov")
    cmd = piece_command(Piece(SRC, 70.9, 73.9), dst, use_nvenc=False)
    i = cmd.index("-i")
    assert cmd[i + 1] == str(SRC)
    assert cmd.count(str(SRC)) == 1                    # the clip is only an input
    assert cmd[-1] == str(dst)
    assert cmd.index("-ss") < i and cmd[cmd.index("-ss") + 1] == "70.900"
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.startswith(tt_edit.BASE_FILTER)       # the same 9:16 layout
    assert "trim=end_frame=180" in graph
    assert f"atrim=end_sample={180 * SAMPLES_PER_FRAME}" in graph
    assert "[0:a:0]" in graph                          # game audio only
    joined = " ".join(cmd)
    assert " ".join(tt_edit.video_args(False)) in joined


def test_piece_command_uses_nvenc_settings_from_tt_edit():
    cmd = piece_command(Piece(SRC, 0, 1), Path("x.mov"), use_nvenc=True)
    assert " ".join(tt_edit.video_args(True)) in " ".join(cmd)


def test_clip_without_audio_gets_silence():
    graph_cmd = piece_command(Piece(SRC, 0, 1), Path("x.mov"), use_nvenc=False, audio=False)
    assert any(a.startswith("anullsrc") for a in graph_cmd)
    assert "[1:a]" in graph_cmd[graph_cmd.index("-filter_complex") + 1]


def test_join_copies_video_and_encodes_audio_once():
    cmd = join_command(Path("list.txt"), Path("out.mp4"))
    assert cmd[cmd.index("-c:v") + 1] == "copy"
    assert cmd[cmd.index("-c:a") + 1] == "aac"


def test_piece_names_change_with_the_cut():
    a = piece_name(0, Piece(SRC, 1, 2), False)
    assert a == piece_name(0, Piece(SRC, 1, 2), False)
    assert a != piece_name(0, Piece(SRC, 1.5, 2.5), False)
    assert a != piece_name(0, Piece(SRC, 1, 2), True)


def test_refuses_to_render_into_the_clips_folder(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"")
    with pytest.raises(ValueError):
        render_montage([Piece(clip, 0, 1)], tmp_path / "work")
    with pytest.raises(ValueError):
        render_montage([], tmp_path / "elsewhere")


# --- end to end ---------------------------------------------------------------

def _make_clip(path: Path) -> None:
    """4 s, 1920x1080 @ 60 fps: white flash + 1 kHz beep at t = 0.5, 1.5, 2.5, 3.5."""
    video = ("color=c=0x202020:s=1920x1080:r=60:d=4,"
             "drawbox=x=0:y=0:w=1920:h=1080:c=white:t=fill:enable='lt(mod(t\\,1)-0.5\\,0.05)*gte(mod(t\\,1)\\,0.5)'")
    audio = "aevalsrc='if(gte(mod(t\\,1)\\,0.5)*lt(mod(t\\,1)\\,0.55)\\,0.8*sin(2*PI*1000*t)\\,0)':s=48000:d=4:c=stereo"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", video, "-f", "lavfi", "-i", audio,
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)],
                   check=True, stdin=subprocess.DEVNULL)


def _flash_frames(path: Path) -> list[int]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "crop=1080:918:0:501,scale=16:16,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    lum = np.frombuffer(raw, np.uint8).reshape(-1, 256).mean(axis=1)
    on = lum > 128
    return [i for i in range(len(on)) if on[i] and (i == 0 or not on[i - 1])]


def _beep_frames(path: Path) -> list[float]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "48000",
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    x = np.abs(np.frombuffer(raw, np.int16).astype(np.float32))
    env = np.convolve(x, np.ones(48) / 48, mode="same") > 3000
    starts = [i for i in range(1, len(env)) if env[i] and not env[i - 1]]
    return [s / SAMPLES_PER_FRAME for s in starts]


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@needs_ffmpeg
def test_end_to_end_render_keeps_sync_at_the_cuts(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    clip = clips / "fake.mp4"
    _make_clip(clip)
    before = (_sha(clip), clip.stat().st_mtime)

    pieces = [Piece(clip, 0.2, 1.8), Piece(clip, 2.2, 3.7)]   # 96 + 90 frames
    out = render_montage(pieces, tmp_path / "work", use_nvenc=False)

    assert (_sha(clip), clip.stat().st_mtime) == before       # original untouched
    assert sorted(p.name for p in clips.iterdir()) == ["fake.mp4"]

    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_entries",
         "stream=codec_type,width,height,r_frame_rate,nb_read_frames,duration", "-of", "json", str(out)],
        capture_output=True, check=True).stdout)["streams"]
    v = next(s for s in probe if s["codec_type"] == "video")
    a = next(s for s in probe if s["codec_type"] == "audio")
    assert (v["width"], v["height"], v["r_frame_rate"]) == (1080, 1920, "60/1")
    assert int(v["nb_read_frames"]) == 186
    assert abs(float(a["duration"]) - 186 / FPS) < 0.03

    # Flashes in the source at 0.5, 1.5 | 2.5, 3.5 s -> montage 0.3, 1.3 | 1.9, 2.9 s.
    flashes = _flash_frames(out)
    assert flashes == pytest.approx([18, 78, 114, 174], abs=1)
    beeps = _beep_frames(out)
    assert len(beeps) == 4
    for f, b in zip(flashes, beeps):
        assert abs(f - b) <= 1.25, (flashes, beeps)          # within ~1 frame (21 ms)

    manifest = json.loads((tmp_path / "work" / "pieces.json").read_text())
    assert [p["out_frame"] for p in manifest["pieces"]] == [0, 96]

    # Running again reuses the finished pieces.
    stamps = {p.name: p.stat().st_mtime for p in (tmp_path / "work").glob("piece_*.mov")}
    render_montage(pieces, tmp_path / "work", use_nvenc=False)
    assert {p.name: p.stat().st_mtime for p in (tmp_path / "work").glob("piece_*.mov")} == stamps
