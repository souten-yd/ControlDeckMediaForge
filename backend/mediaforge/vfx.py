"""手続き型 VFX（Pixelbolt）の裏方。CPU だけ・モデルなし・同じ入力なら同じ画素。

Node.js（runtimes/node-<版>、`./mf.sh node build` で固定の版を用意）で同梱の Pixelbolt
（vendor/pixelbolt）の CLI を配列引数で呼ぶ。入口は 2 つだけ: 同梱の preset の名前、または
JSON のレシピ／ソース（`format` を持つ fx・fluid など）。出力はシート PNG・atlas JSON・
APNG・GIF・フレーム PNG の入った 1 つのフォルダで、後処理・出力（シート＋JSON・RGB565 など）へ渡す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

from .config import REPOSITORY_ROOT
from .sprite_runtime import NODE_VERSION, node_executable

NODE_EXECUTABLE = node_executable()  # 入れる先は sprite_runtime（checkout は runtimes/、bundle は feature data）
PIXELBOLT_CLI = REPOSITORY_ROOT / "vendor" / "pixelbolt" / "bin" / "pixelbolt.js"

# MediaForge 側の preset（Pixelbolt の fx 形式）。vendor（固定の版・触らない）の外に置く。
# 名前 → 説明は presets.json。同じ名前が vendor にあれば vendor が先（上書きしない）。
LOCAL_PRESET_DIR = REPOSITORY_ROOT / "creative" / "vfx-presets"
AUTOTILE_FORMAT = "pixelforge-autotile"
HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
PRESET_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_SOURCE_BYTES = 1024 * 1024
MAX_REPLY_BYTES = 256 * 1024
MAX_SIDE = 256  # VFX は小さい素材。上限を絞って暴走を防ぐ
MAX_FRAMES = 128


class VfxError(RuntimeError):
    code = "vfx_failed"


class VfxUnavailable(VfxError):
    code = "vfx_runtime_missing"


@dataclass(frozen=True)
class VfxResult:
    directory: Path
    name: str
    width: int
    height: int
    frames: int
    animations: dict[str, Any]
    sheet: Path
    atlas: Path
    gifs: list[Path]
    apngs: list[Path]
    warnings: list[str]
    check: dict[str, Any]
    # autotile のときだけ: zip 内の相対パス → 実ファイル（試験マップ・マスク表・.tsx・.tres・タイルのシート）
    autotile_files: dict[str, Path] = field(default_factory=dict)


def _run(args: list[str], *, timeout: float, cwd: Path) -> dict[str, Any]:
    if not NODE_EXECUTABLE.is_file() or not PIXELBOLT_CLI.is_file():
        raise VfxUnavailable("Node runtime is missing; install it from the 2D game assets screen or run ./mf.sh node build")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "NODE_OPTIONS": ""}
    try:
        done = subprocess.run(  # noqa: S603 - 配列引数・固定の実行ファイル
            [str(NODE_EXECUTABLE), str(PIXELBOLT_CLI), *args],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False, cwd=cwd, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise VfxError("vfx timed out") from exc
    except OSError as exc:
        raise VfxError("vfx process failed to start") from exc
    out = done.stdout[:MAX_REPLY_BYTES]
    try:
        reply = json.loads(out.decode("utf-8")) if out.strip() else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        reply = {}
    if done.returncode != 0 or not isinstance(reply, dict) or reply.get("ok") is False:
        detail = reply.get("error") if isinstance(reply, dict) else None
        raise VfxError(str(detail or done.stderr.decode("utf-8", "replace")[-300:] or "vfx failed")[:400])
    return reply


def local_presets() -> dict[str, str]:
    """MediaForge 側の preset（名前 → 1 行の説明）。presets.json に載っていて実ファイルがあるものだけ。"""
    index = LOCAL_PRESET_DIR / "presets.json"
    if not index.is_file():
        return {}
    table = json.loads(index.read_text(encoding="utf-8"))
    return {name: str(text) for name, text in table.items()
            if PRESET_PATTERN.fullmatch(name) and (LOCAL_PRESET_DIR / f"{name}.fx.json").is_file()}


def list_presets(find: str | None = None) -> dict[str, str]:
    """preset の名前 → 1 行の説明（種類・大きさ・枚数・ループか単発か）。Pixelbolt 同梱 + MediaForge 側。"""
    with tempfile.TemporaryDirectory(prefix="mf-vfx-") as work:
        args = ["presets"] + (["--find", find] if find else [])
        reply = _run(args, timeout=30, cwd=Path(work))
    presets = reply.get("presets")
    if not isinstance(presets, dict):
        raise VfxError("preset list is unreadable")
    found = {str(k): str(v) for k, v in presets.items()}
    needle = find.lower() if find else None
    for name, text in local_presets().items():
        if name not in found and (needle is None or needle in name.lower() or needle in text.lower()):
            found[name] = text
    return found


def parse_ramp(ramp: list[str]) -> list[tuple[int, int, int]]:
    """["#rrggbb" or "#rgb", ...]（暗い→明るい）を RGB の並びにする。"""
    if not 2 <= len(ramp) <= 16 or not all(isinstance(c, str) and HEX_COLOR.fullmatch(c) for c in ramp):
        raise VfxError("ramp must be 2..16 colors written as #rgb or #rrggbb")
    out = []
    for color in ramp:
        h = color[1:]
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        out.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
    return out


def _pixels(image: Any) -> list[tuple[int, ...]]:
    return list(image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata())


def apply_ramp(frames: list[Any], ramp: list[str]) -> list[Any]:
    """輝度で段に割り当てて色を塗り替える（形・透明はそのまま。同じ入力は同じ画素）。

    不透明な画素すべて（全コマ）の輝度の最小〜最大を等分して ramp の段へ（最小=ramp[0]=暗、最大=ramp[-1]=明）。
    輝度は Rec.601。全画素が同じ輝度なら中央の段 1 色になる。
    """
    colors = parse_ramp(ramp)
    count = len(colors)

    def luma(px: tuple[int, int, int, int]) -> float:
        return 0.299 * px[0] + 0.587 * px[1] + 0.114 * px[2]

    lows, highs = [], []
    for frame in frames:
        values = [luma(px) for px in _pixels(frame) if px[3]]
        if values:
            lows.append(min(values))
            highs.append(max(values))
    if not lows:
        return [f.copy() for f in frames]
    lo, hi = min(lows), max(highs)
    span = hi - lo
    result = []
    for frame in frames:
        pixels = []
        for px in _pixels(frame):
            if not px[3]:
                pixels.append(px)
                continue
            index = count // 2 if span <= 0 else min(count - 1, int((luma(px) - lo) / span * count))
            pixels.append((*colors[index], px[3]))
        copy = frame.copy()
        copy.putdata(pixels)
        result.append(copy)
    return result


def _vendor_preset_names() -> set[str]:
    folder = PIXELBOLT_CLI.parents[1] / "examples"
    return {p.name.split(".")[0] for p in folder.glob("*.json")}


def render_vfx(
    *,
    out_dir: Path,
    preset: str | None = None,
    source: dict[str, Any] | None = None,
    size: tuple[int, int] | None = None,
    frames: int | None = None,
    gif: bool = True,
    timeout: float = 120.0,
) -> VfxResult:
    """preset か source のどちらか 1 つを描き、out_dir（空か存在しない）へ書く。"""
    if (preset is None) == (source is None):
        raise VfxError("give exactly one of preset or source")
    if preset is not None and not PRESET_PATTERN.fullmatch(preset):
        raise VfxError("preset name is invalid")
    if preset is not None and preset in local_presets() and preset not in _vendor_preset_names():
        source = json.loads((LOCAL_PRESET_DIR / f"{preset}.fx.json").read_text(encoding="utf-8"))
        preset = None
    is_autotile = isinstance(source, dict) and source.get("format") == AUTOTILE_FORMAT
    if is_autotile and (size is not None or frames is not None):
        raise VfxError("an autotile source takes neither size nor frames (set tile in the source)")
    if size is not None and not (1 <= size[0] <= MAX_SIDE and 1 <= size[1] <= MAX_SIDE):
        raise VfxError(f"size must be within 1..{MAX_SIDE}")
    if frames is not None and not 1 <= frames <= MAX_FRAMES:
        raise VfxError(f"frames must be within 1..{MAX_FRAMES}")
    out_dir = Path(os.path.abspath(out_dir))
    if out_dir.exists() and any(out_dir.iterdir()):
        raise VfxError("output directory must be empty")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mf-vfx-") as work_name:
        work = Path(work_name)
        recipe = work / "recipe.json"
        extra_work: dict[str, Path] = {}
        compile_args = ["compile", "--out", str(recipe)]
        if is_autotile:
            # autotile は compile ではなく autotile コマンド（試験マップ・マスク表が出る）で recipe を作る。
            text = json.dumps(source, ensure_ascii=False)
            if len(text.encode("utf-8")) > MAX_SOURCE_BYTES:
                raise VfxError("source is too large")
            src = work / "source.json"
            src.write_text(text, encoding="utf-8")
            masks, testmap = work / "masks.json", work / "testmap.png"
            _run(["autotile", str(src), "--out", str(recipe), "--metadata", str(masks), "--preview", str(testmap)],
                 timeout=timeout, cwd=work)
            extra_work = {"masks.json": masks, "testmap.png": testmap}
            compile_args = []
        elif preset is not None:
            compile_args[1:1] = ["--preset", preset]
        else:
            text = json.dumps(source, ensure_ascii=False)
            if len(text.encode("utf-8")) > MAX_SOURCE_BYTES:
                raise VfxError("source is too large")
            src = work / "source.json"
            src.write_text(text, encoding="utf-8")
            compile_args[1:1] = [str(src)]
        if size is not None:
            compile_args += ["--size", f"{size[0]}x{size[1]}"]
        if frames is not None:
            compile_args += ["--frames", str(frames)]
        if compile_args:
            _run(compile_args, timeout=timeout, cwd=work)
        render_args = ["render", str(recipe), "--out", str(out_dir)] + (["--gif"] if gif else [])
        reply = _run(render_args, timeout=timeout, cwd=work)
        for member, path in extra_work.items():
            if path.is_file():
                shutil.copyfile(path, out_dir / f"autotile-{member}")
    sheet = out_dir / str(reply.get("sheet", ""))
    atlas = out_dir / str(reply.get("atlas", ""))
    for path in (sheet, atlas):
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(out_dir):
            raise VfxError("vfx output is missing")
    tile_files: dict[str, Path] = {}
    if is_autotile:
        name = str(reply["name"])
        for member, path in (("testmap.png", out_dir / "autotile-testmap.png"), ("masks.json", out_dir / "autotile-masks.json"),
                             (f"{name}.png", sheet), (f"{name}.atlas.json", atlas),
                             (f"{name}.tsx", out_dir / f"{name}.tsx"),
                             (f"{name}.tileset.tres", out_dir / f"{name}.tileset.tres")):
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(out_dir):
                tile_files[f"autotile/{member}"] = path
    return VfxResult(
        directory=out_dir,
        name=str(reply["name"]),
        width=int(reply["width"]),
        height=int(reply["height"]),
        frames=int(reply["frames"]),
        animations=dict(reply.get("animations") or {}),
        sheet=sheet,
        atlas=atlas,
        gifs=sorted((out_dir / "gifs").glob("*.gif")),
        apngs=sorted((out_dir / "animations").glob("*.png")),
        warnings=[str(w) for w in reply.get("warnings") or []],
        check=dict(reply.get("check") or {}),
        autotile_files=tile_files,
    )


def load_frames(result: VfxResult, animation: str | None = None) -> tuple[list[Any], list[int]]:
    """シート＋atlas からコマ（RGBA の PIL.Image）と各コマの表示時間(ms)を読み出す。

    実装チームの後処理 `process_frames` と出力 `sprite_outputs.publish` へそのまま渡す形。
    animation を省くと、全コマをシートの並び（atlas の frames の順）で返す。
    """
    from PIL import Image  # core の依存（Pillow）。import を遅らせて純粋な単体利用を軽く保つ

    atlas = json.loads(result.atlas.read_text(encoding="utf-8"))
    table = atlas.get("frames")
    if not isinstance(table, dict) or not table:
        raise VfxError("atlas has no frames")
    names = list(table)
    if animation is not None:
        wanted = (atlas.get("animations") or {}).get(animation)
        listed = wanted.get("frames") if isinstance(wanted, dict) else None
        if not isinstance(listed, list) or not all(isinstance(n, str) and n in table for n in listed):
            raise VfxError("animation is not in the atlas")
        names = list(listed)
    sheet = Image.open(result.sheet).convert("RGBA")
    images: list[Any] = []
    durations: list[int] = []
    for name in names:
        box = table[name]["frame"]
        images.append(sheet.crop((box["x"], box["y"], box["x"] + box["w"], box["y"] + box["h"])))
        durations.append(int(table[name].get("duration") or 100))
    return images, durations
