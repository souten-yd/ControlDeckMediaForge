"""FFmpeg でコマを動画にする・動画からコマを取り出す。

worker_packs/video/ffmpeg.py の流儀（配列引数・timeout・shell を使わない）に従う。core は worker を import しない
ので、ここに同じ流儀で小さく持つ。作業の置き場は呼び出し側が渡す `work` で、書く先は必ずその下（realpath の containment）。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PIL import Image

from ..paths import contained

TIMEOUT_SEC = 300.0
MAX_EXTRACT_FRAMES = 121       # 取り出すコマ数の上限（暴走・巨大な動画の防止）
MAX_EXTRACT_PIXELS = 2048 * 2048


class MediaToolError(RuntimeError):
    pass


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise MediaToolError(f"{name} is not installed")
    return found


def _run(arguments: list[str], timeout: float = TIMEOUT_SEC) -> None:
    try:
        subprocess.run(arguments, check=True, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise MediaToolError(f"video tool timed out after {timeout:g} seconds") from exc
    except subprocess.CalledProcessError as exc:
        raise MediaToolError((exc.stderr or exc.stdout or "video tool failed").strip()[-600:]) from exc


def encode_mp4(frames: list[Image.Image], output: Path, work: Path, fps: int) -> Path:
    """RGB のコマを h264 の mp4 にする（どの端末でも再生できる yuv420p）。"""
    if not frames:
        raise MediaToolError("no frames to encode")
    root = contained(work, work / "encode-src")
    root.mkdir(parents=True, exist_ok=True)
    for index, frame in enumerate(frames):
        frame.convert("RGB").save(contained(root, root / f"{index:04d}.png"))
    target = contained(work, output)
    _run([_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-framerate", str(fps),
          "-i", str(root / "%04d.png"), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "12",
          "-movflags", "+faststart", str(target)])
    shutil.rmtree(root)
    if not target.is_file() or target.stat().st_size <= 0:
        raise MediaToolError("mp4 was not written")
    return target


def extract_frames(video: Path, work: Path, limit: int = MAX_EXTRACT_FRAMES) -> list[Image.Image]:
    """動画の全コマを RGB で取り出す（limit を超える動画は断る）。

    video は store が返した asset の実体（realpath 済み）。書くのは work の下だけ。
    """
    source = video.resolve()
    if not source.is_file():
        raise MediaToolError("video is missing")
    root = contained(work, work / "extract")
    root.mkdir(parents=True, exist_ok=True)
    _run([_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source),
          "-vsync", "0", "-frames:v", str(limit + 1), str(root / "%04d.png")])
    files = sorted(root.glob("*.png"))
    if not files:
        raise MediaToolError("no frames could be extracted")
    if len(files) > limit:
        raise MediaToolError(f"video has more than {limit} frames")
    frames: list[Image.Image] = []
    for path in files:
        with Image.open(contained(root, path)) as opened:
            opened.load()
            if opened.width * opened.height > MAX_EXTRACT_PIXELS:
                raise MediaToolError("video frame is too large")
            frames.append(opened.convert("RGB"))
    shutil.rmtree(root)
    return frames


def encode_webm_alpha(frames: list[Image.Image], output: Path, work: Path, fps: int) -> Path:
    """透過つきの webm（VP9・yuva420p）。"""
    root = contained(work, work / "webm-src")
    root.mkdir(parents=True, exist_ok=True)
    for index, frame in enumerate(frames):
        frame.convert("RGBA").save(contained(root, root / f"{index:04d}.png"))
    target = contained(work, output)
    _run([_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-framerate", str(fps),
          "-i", str(root / "%04d.png"), "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-auto-alt-ref", "0",
          "-b:v", "0", "-crf", "30", str(target)])
    shutil.rmtree(root)
    if not target.is_file() or target.stat().st_size <= 0:
        raise MediaToolError("webm was not written")
    return target


def encode_apng(frames: list[Image.Image], output: Path, fps: int) -> Path:
    """透過つきの APNG（ffmpeg を使わない）。"""
    rgba = [f.convert("RGBA") for f in frames]
    rgba[0].save(output, format="PNG", save_all=True, append_images=rgba[1:], duration=round(1000 / fps), loop=0, disposal=1)
    return output


def has_vp9_alpha() -> bool:
    """この環境の ffmpeg が透過の VP9 を書けるか（試験の skip 用）。"""
    try:
        out = subprocess.run([_tool("ffmpeg"), "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20, check=True).stdout
    except (MediaToolError, subprocess.SubprocessError):
        return False
    return "libvpx-vp9" in out


def probe_video(path: Path) -> dict[str, float | int]:
    """寸法・尺・フレームレートを読む（動画として読めなければ MediaToolError）。"""
    import json
    from fractions import Fraction

    try:
        done = subprocess.run(
            [_tool("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        document = json.loads(done.stdout)
        streams = [s for s in document.get("streams", []) if s.get("codec_type") == "video"]
        video = streams[0]
        rate = float(Fraction(str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1")))
        duration = float(video.get("duration") or document["format"]["duration"])
        return {"width": int(video["width"]), "height": int(video["height"]), "duration_sec": duration, "frame_rate": rate}
    except (subprocess.SubprocessError, ValueError, KeyError, IndexError, ZeroDivisionError) as exc:
        raise MediaToolError("video is not decodable") from exc
