"""TikTok edit: turn a 16:9 game clip into a 9:16 vertical video.

Layout only -- blurred background, the gameplay band, the kill feed and the
voice-chat box. No captions: they were removed because the speech-to-text step
could hang the upload worker and stall the whole queue.
"""

import os
import subprocess
from pathlib import Path

NO_WINDOW = 0x08000000 if os.name == "nt" else 0

BASE_FILTER = (
    "[0:v]split=4[a][b][c][d];"
    "[a]scale=540:960:force_original_aspect_ratio=increase,crop=540:960,"
    "boxblur=12:2,scale=1080:1920[bg];"
    "[b]crop=1263:1073:310:1,scale=1080:918:flags=lanczos[fg];"
    "[c]crop=380:86:1505:28,scale=494:112:flags=lanczos[kf];"
    "[d]crop=178:49:44:156,scale=266:74:flags=lanczos[vc];"
    "[bg][fg]overlay=0:501[t1];"
    "[t1][kf]overlay=496:377[t2];"
    "[t2][vc]overlay=40:412,fps=60"
)


def video_args(use_nvenc: bool = True) -> list[str]:
    """Encoder settings shared by the clip edit and the montage."""
    if use_nvenc:
        return ["-c:v", "h264_nvenc", "-preset", "p7", "-rc", "vbr",
                "-cq", "18", "-b:v", "40M", "-maxrate", "50M", "-bufsize", "80M"]
    return ["-c:v", "libx264", "-preset", "slow", "-crf", "17"]


def make_tiktok(src, dst=None, use_nvenc: bool = True) -> Path:
    src = Path(src).resolve()
    dst = Path(dst).resolve() if dst else src.with_name(src.stem + "_tiktok.mp4")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.mp4")

    vf = BASE_FILTER + ",format=yuv420p[v]"

    video = video_args(use_nvenc)

    cmd = ["ffmpeg", "-y", "-i", str(src),
           "-filter_complex", vf, "-map", "[v]", "-map", "0:a?",
           *video, "-c:a", "aac", "-b:a", "320k",
           "-movflags", "+faststart", str(tmp)]
    subprocess.run(cmd, check=True, cwd=str(dst.parent),
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    os.replace(tmp, dst)
    return dst


if __name__ == "__main__":
    import sys
    print(make_tiktok(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
