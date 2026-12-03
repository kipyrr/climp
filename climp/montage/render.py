"""Render a montage: Climp's 9:16 edit of each cut, joined with hard cuts.

Two ffmpeg steps:

1. Each cut ("piece") is rendered on its own straight from the original clip,
   seeking with ``-ss``/``-t`` on the input, so the clip is only ever read.
   Same layout and video encoder as tt_edit.py: 1080x1920, 60 fps. Every
   piece is exactly N frames long and its audio exactly N * 800 samples
   (48 kHz / 60 fps), kept as PCM, so sound and picture end on the same
   instant at every join.
2. The pieces are joined with ffmpeg's concat demuxer. Video is copied (no
   second encode, no quality loss). Audio is encoded to AAC once for the whole
   montage, so no per-piece AAC priming silence builds up into drift.

Only the first audio track is used: ShadowPlay's game sound. Some clips carry
a second (mic) track, which the montage leaves out.

Finished pieces are named after a hash of what they contain and reused, so an
interrupted render picks up where it stopped. ffmpeg runs below normal
priority so the game and the upload worker keep the machine.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
BELOW_NORMAL = 0x00004000 if os.name == "nt" else 0

FPS = 60
SAMPLE_RATE = 48000
SAMPLES_PER_FRAME = SAMPLE_RATE // FPS   # 800
INPUT_PAD_S = 0.5                       # decode a little past the cut; trimmed exactly
RENDER_VERSION = 1                      # bump when the piece recipe changes

Progress = Callable[[int, int], None]


class Cancelled(Exception):
    """The render was stopped between pieces."""


def _tt_edit():
    try:
        import tt_edit
    except ImportError:  # running outside the repo root
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        import tt_edit
    return tt_edit


@dataclass(frozen=True)
class Piece:
    src: Path
    start: float
    end: float

    @property
    def frames(self) -> int:
        return max(1, round((self.end - self.start) * FPS))

    @property
    def seconds(self) -> float:
        return self.frames / FPS


def _ffprobe_for(ffmpeg: str) -> str:
    p = Path(ffmpeg)
    if p.parent == Path("."):
        return "ffprobe"
    return str(p.with_name(p.name.replace("ffmpeg", "ffprobe")))


def _popen_kwargs() -> dict:
    kw: dict = {"stdin": subprocess.DEVNULL, "creationflags": NO_WINDOW | BELOW_NORMAL}
    if os.name != "nt":
        kw["preexec_fn"] = lambda: os.nice(10)
    return kw


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **_popen_kwargs())
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip()[-600:]
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {tail}")


def has_audio(src: Path, ffmpeg: str = "ffmpeg") -> bool:
    cmd = [_ffprobe_for(ffmpeg), "-v", "error", "-select_streams", "a",
           "-show_entries", "stream=index", "-of", "csv=p=0", str(src)]
    out = subprocess.run(cmd, capture_output=True, check=True, creationflags=NO_WINDOW,
                         stdin=subprocess.DEVNULL).stdout
    return bool(out.strip())


def piece_command(piece: Piece, dst: Path, use_nvenc: bool = True, audio: bool = True,
                  ffmpeg: str = "ffmpeg") -> list[str]:
    """ffmpeg command for one piece. The source appears only after ``-i``."""
    tt = _tt_edit()
    n = piece.frames
    span = f"{piece.seconds + INPUT_PAD_S:.3f}"
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-y",
           "-ss", f"{piece.start:.3f}", "-t", span, "-i", str(piece.src)]
    if audio:
        a_in = "[0:a:0]"
    else:
        cmd += ["-f", "lavfi", "-t", span, "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]
        a_in = "[1:a]"
    graph = (
        tt.BASE_FILTER
        + f",tpad=stop=-1:stop_mode=clone,format=yuv420p,trim=end_frame={n},setpts=N/({FPS}*TB)[v];"
        + f"{a_in}aresample={SAMPLE_RATE},aformat=sample_fmts=s16:channel_layouts=stereo,"
        + f"apad,atrim=end_sample={n * SAMPLES_PER_FRAME},asetpts=N/SR/TB[a]"
    )
    return cmd + ["-filter_complex", graph, "-map", "[v]", "-map", "[a]",
                  *tt.video_args(use_nvenc), "-c:a", "pcm_s16le", str(dst)]


def join_command(list_file: Path, dst: Path, ffmpeg: str = "ffmpeg") -> list[str]:
    return [ffmpeg, "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0",
            "-i", str(list_file), "-map", "0:v", "-map", "0:a",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "320k",
            "-movflags", "+faststart", str(dst)]


def piece_name(index: int, piece: Piece, use_nvenc: bool) -> str:
    key = f"{RENDER_VERSION}|{piece.src}|{piece.start:.3f}|{piece.frames}|{use_nvenc}"
    return f"piece_{index:03d}_{hashlib.sha1(key.encode()).hexdigest()[:10]}.mov"


def _check_work_dir(work_dir: Path, pieces: Sequence[Piece]) -> None:
    work = work_dir.resolve()
    for p in pieces:
        folder = Path(p.src).resolve().parent
        if work == folder or folder in work.parents:
            raise ValueError(f"refusing to render inside the clips folder: {work}")


def render_montage(pieces: Sequence[Piece], work_dir: Path, use_nvenc: bool = True,
                   ffmpeg: str = "ffmpeg", progress: Progress | None = None,
                   cancel: Callable[[], bool] | None = None) -> Path:
    """Render ``pieces`` in order into ``work_dir/montage.mp4`` and return its path.

    Reads the source clips only. Writes only inside ``work_dir``.
    """
    if not pieces:
        raise ValueError("nothing to render")
    work_dir = Path(work_dir)
    _check_work_dir(work_dir, pieces)
    work_dir.mkdir(parents=True, exist_ok=True)

    audio_cache: dict[Path, bool] = {}
    names: list[str] = []
    out_at = 0
    manifest = []
    total = len(pieces)
    for i, piece in enumerate(pieces):
        if cancel and cancel():
            raise Cancelled(f"stopped after {i} of {total} pieces")
        src = Path(piece.src)
        if src not in audio_cache:
            audio_cache[src] = has_audio(src, ffmpeg)
        name = piece_name(i, piece, use_nvenc)
        dst = work_dir / name
        if not dst.exists():
            tmp = dst.with_name(dst.stem + ".part.mov")
            try:
                _run(piece_command(piece, tmp, use_nvenc, audio_cache[src], ffmpeg))
            except RuntimeError:
                if not use_nvenc:
                    raise
                # No NVENC here (or it is busy): CPU for this and every later piece.
                use_nvenc = False
                name = piece_name(i, piece, use_nvenc)
                dst = work_dir / name
                tmp = dst.with_name(dst.stem + ".part.mov")
                if not dst.exists():
                    _run(piece_command(piece, tmp, use_nvenc, audio_cache[src], ffmpeg))
            if tmp.exists():
                os.replace(tmp, dst)
        names.append(name)
        manifest.append({"src": str(src), "start": piece.start, "end": piece.end,
                         "frames": piece.frames, "out_frame": out_at, "file": name})
        out_at += piece.frames
        if progress:
            progress(i + 1, total)

    (work_dir / "pieces.json").write_text(json.dumps(
        {"fps": FPS, "frames": out_at, "pieces": manifest}, indent=1), encoding="utf-8")
    list_file = work_dir / "pieces.txt"
    list_file.write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")
    out = work_dir / "montage.mp4"
    tmp = work_dir / "montage.part.mp4"
    _run(join_command(list_file, tmp, ffmpeg))
    os.replace(tmp, out)
    return out
