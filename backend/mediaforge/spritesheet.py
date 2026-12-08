"""複数コマ（アニメ・方向別）を、ゲームへ渡せる形にする（決定論・CPU・Pillow だけ）。

出すもの
  - スプライトシート PNG（等間隔の格子）
  - Aseprite 互換の JSON（`frames` 配列・`meta.frameTags`・足元の基準点を `meta.slices` の pivot で）
  - プレビューの GIF と APNG
  - ループの継ぎ目・色のぶれ・足元のずれの検査

形式の出どころ: Aseprite の「Export Sprite Sheet」JSON（array 形式）の公開された書き方に合わせた。
Aseprite 自体のコードや画像は使っていない。
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import Any

from PIL import Image

from . import pixelart as pa
from .pixelart import ALPHA_THRESHOLD, PixelArtError, SpriteOptions, pixels

APP_URL = "https://github.com/souten-yd/ControlDeckMediaForge"


# ---------------------------------------------------------------- 全コマの一括整形

def process_frames(
    images: list[Image.Image], options: SpriteOptions, *, align: str = "foot",
) -> tuple[list[Image.Image], dict[str, Any]]:
    """全コマを同じ大きさ・同じパレット・同じ縮尺にそろえる。

    1 コマずつ整えると、縮尺（コマごとに内容の大きさが違う）とパレット（コマごとに
    違う色が選ばれる）が揺れて、再生したときにちらつく。ここでは
      - 格子の幅は全コマの中央値へ固定して吸着し、
      - 縮尺は全コマの内容の最大寸法から 1 つだけ決め、
      - パレットは全コマの画素から 1 つだけ決める。
    align="foot": 各コマの足元の基準点を同じ場所へ置く。"none": 元の絵の中の位置を保つ
    （全コマの外接枠で切り出す）。
    """
    if not images:
        raise PixelArtError("no_frames", "コマが 1 枚も無い")
    if len(images) > 256:
        raise PixelArtError("too_many_frames", "コマは 256 枚まで")
    warnings: list[str] = []
    canvas = (options.size, options.canvas_height or options.size)
    rgba = [pa._prepare_alpha(im, options.remove_background, warnings) for im in images]

    # 1. 格子の幅を全コマで 1 つに。
    pitch = options.grid_pitch
    grids = []
    if pitch != 0:
        grids = [pa.detect_grid(im, pitch=pitch) for im in rgba]
        found = sorted(g.x.pitch for g in grids if g.detected)
        if found and pitch is None:
            pitch = found[len(found) // 2]
            grids = [pa.detect_grid(im, pitch=pitch) for im in rgba]
            if len(found) < len(rgba):
                # 検出できなかったコマ（暗い絵など）は、ほかのコマの幅の等間隔の格子で切る。
                grids = [g if g.detected else pa.uniform_grid(im.size, pitch) for im, g in zip(rgba, grids, strict=True)]
                warnings.append(f"grid_estimated_from_other_frames:{pitch:g}")
        elif not found:
            estimated = pa.estimate_pitch_from_size(rgba[0].size)
            if estimated is None:
                warnings.append("grid_not_detected")
            else:
                pitch = estimated
                grids = [pa.uniform_grid(im.size, pitch) for im in rgba]
                warnings.append(f"grid_estimated_from_size:{estimated:g}")
    cells = []
    for im, grid in zip(rgba, grids or [None] * len(rgba), strict=True):
        cells.append(pa.binarize_alpha(pa.snap_to_grid(im, grid) if grid is not None else im))

    # 2. 縮尺を 1 つに（全コマの内容の最大寸法）。
    boxes = [c.getchannel("A").getbbox() for c in cells]
    if any(b is None for b in boxes):
        raise PixelArtError("empty_sprite", "不透明な画素が無いコマがある")
    margin = options.margin + (1 if options.outline else 0)
    avail_w, avail_h = canvas[0] - 2 * margin, canvas[1] - 2 * margin
    if align == "none":
        union = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                 max(b[2] for b in boxes), max(b[3] for b in boxes))
        contents = [c.crop(union) for c in cells]
        ref_w, ref_h = union[2] - union[0], union[3] - union[1]
    else:
        contents = [c.crop(b) for c, b in zip(cells, boxes, strict=True)]
        ref_w = max(c.width for c in contents)
        ref_h = max(c.height for c in contents)
    scale = min(avail_w / ref_w, avail_h / ref_h)
    fitted = []
    for content in contents:
        if scale >= 1:
            factor = int(scale)
            fitted.append(content if factor <= 1 else
                          content.resize((content.width * factor, content.height * factor), Image.Resampling.NEAREST))
        else:
            size = (max(1, round(content.width * scale)), max(1, round(content.height * scale)))
            holder = Image.new("RGBA", (round(ref_w * scale) if align == "none" else size[0],
                                        round(ref_h * scale) if align == "none" else size[1]), (0, 0, 0, 0))
            piece = pa.fit_to_canvas(content, size, margin=0, resample=options.resample, allow_upscale=False)
            if align == "none":
                holder.alpha_composite(piece, (0, 0))
                fitted.append(holder)
            else:
                fitted.append(piece)

    # 3. パレットを 1 つに。
    if options.palette is not None:
        palette: list[tuple[int, int, int]] | None = pa.parse_palette(options.palette)
    else:
        mosaic = Image.new("RGBA", (sum(f.width for f in fitted), max(f.height for f in fitted)), (0, 0, 0, 0))
        x = 0
        for f in fitted:
            mosaic.paste(f, (x, 0))
            x += f.width
        palette = pa._auto_palette(mosaic, options.colors)
    quantized = [pa.apply_palette(f, palette, dither=options.dither)[0] for f in fitted]
    outline_colour = None
    if options.outline:
        assert palette is not None
        outline_colour = pa.darkest(palette) if options.outline == "auto" else pa.parse_palette(
            [options.outline, options.outline])[0]
        quantized = [pa.add_outline(f, outline_colour) for f in quantized]

    # 4. 置く。align=foot は各コマの足元を同じ点へ、none は同じ左上へ。
    placed: list[Image.Image] = []
    anchors: list[dict[str, float]] = []
    clipped_total = 0
    reference: tuple[float, int] | None = None
    for f in quantized:
        if align == "none":
            frame = Image.new("RGBA", canvas, (0, 0, 0, 0))
            left, top = (canvas[0] - f.width) // 2, canvas[1] - margin - f.height
            frame.alpha_composite(f, (left, max(top, 0)))
            ax, ay = pa.foot_anchor(frame)
            placed.append(frame)
            anchors.append({"x": ax, "y": float(ay)})
            continue
        frame, point, clipped = pa.place_with_clip(f, canvas, anchor=options.anchor, margin=options.margin,
                                                   reference=reference)
        clipped_total += clipped
        if reference is None:
            reference = (point["x"], int(point["y"]))
        placed.append(frame)
        anchors.append(point)
    if clipped_total:
        warnings.append(f"sprite_clipped:{clipped_total}")
    used = sorted({px[:3] for f in placed for px in pixels(f) if px[3] >= ALPHA_THRESHOLD})
    return placed, {
        "clipped_pixels": clipped_total,
        "grid_pitch": None if not grids else round(pitch or 1.0, 3),
        "canvas": list(canvas),
        "scale": round(scale, 4),
        "frame_count": len(placed),
        "palette_size": len(used),
        "palette": ["#%02x%02x%02x" % c for c in used],
        "anchors": anchors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------- シートと Aseprite JSON

@dataclass(frozen=True)
class Tag:
    name: str
    start: int
    end: int
    direction: str = "forward"   # forward / reverse / pingpong


def build_sheet(
    frames: list[Image.Image], *, columns: int | None = None, padding: int = 0,
    names: list[str] | None = None, durations_ms: list[int] | int = 100,
    tags: list[Tag] | None = None, pivot: dict[str, float] | None = None,
    image_name: str = "sheet.png",
) -> tuple[Image.Image, dict[str, Any]]:
    """等間隔の格子のシートと、Aseprite 互換 JSON（array 形式）。"""
    if not frames:
        raise PixelArtError("no_frames", "コマが 1 枚も無い")
    w, h = frames[0].size
    if any(f.size != (w, h) for f in frames):
        raise PixelArtError("frame_size_mismatch", "コマの大きさが揃っていない")
    count = len(frames)
    cols = columns or min(count, 8)
    rows = math.ceil(count / cols)
    sheet = Image.new("RGBA", (cols * w + (cols - 1) * padding, rows * h + (rows - 1) * padding), (0, 0, 0, 0))
    entries = []
    durations = durations_ms if isinstance(durations_ms, list) else [durations_ms] * count
    if len(durations) != count:
        raise PixelArtError("duration_count_mismatch", "durations の数がコマ数と違う")
    for index, frame in enumerate(frames):
        x, y = (index % cols) * (w + padding), (index // cols) * (h + padding)
        sheet.paste(frame, (x, y))
        entries.append({
            "filename": (names[index] if names else f"frame {index}"),
            "frame": {"x": x, "y": y, "w": w, "h": h},
            "rotated": False, "trimmed": False,
            "spriteSourceSize": {"x": 0, "y": 0, "w": w, "h": h},
            "sourceSize": {"w": w, "h": h},
            "duration": int(durations[index]),
        })
    meta: dict[str, Any] = {
        "app": APP_URL, "version": "1.0", "image": image_name, "format": "RGBA8888",
        "size": {"w": sheet.width, "h": sheet.height}, "scale": "1",
        "frameTags": [{"name": t.name, "from": t.start, "to": t.end, "direction": t.direction}
                      for t in (tags or [])],
        "slices": [],
    }
    if pivot is not None:
        px, py = int(round(pivot["x"])), int(round(pivot["y"]))
        meta["slices"].append({
            "name": "anchor", "color": "#0000ffff",
            "keys": [{"frame": 0, "bounds": {"x": 0, "y": 0, "w": w, "h": h}, "pivot": {"x": px, "y": py}}],
        })
    return sheet, {"frames": entries, "meta": meta}


def render_gif(frames: list[Image.Image], durations_ms: list[int] | int = 100) -> bytes:
    """GIF（透過あり・無限ループ）。256 色を超えるパレットは GIF では持てない。"""
    durations = durations_ms if isinstance(durations_ms, list) else [durations_ms] * len(frames)
    # 全コマの共通パレットを先に作る（コマごとの量子化はちらつく）。0 番を透明にする。
    colours = sorted({px[:3] for f in frames for px in pixels(f) if px[3] >= ALPHA_THRESHOLD})
    if len(colours) > 255:
        raise PixelArtError("palette_too_large_for_gif", "GIF は 255 色まで（パレットを固定する）")
    flat = [0, 0, 0]
    for c in colours:
        flat.extend(c)
    palette_image = Image.new("P", (1, 1))
    palette_image.putpalette(flat + [0] * (768 - len(flat)))
    lookup = {c: i + 1 for i, c in enumerate(colours)}
    paletted = []
    for f in frames:
        p = Image.new("P", f.size, 0)
        p.putpalette(flat + [0] * (768 - len(flat)))
        src, dst = f.load(), p.load()
        for y in range(f.height):
            for x in range(f.width):
                r, g, b, a = src[x, y]
                dst[x, y] = lookup[(r, g, b)] if a >= ALPHA_THRESHOLD else 0
        paletted.append(p)
    buffer = io.BytesIO()
    paletted[0].save(buffer, format="GIF", save_all=True, append_images=paletted[1:],
                     duration=durations, loop=0, transparency=0, disposal=2, optimize=False)
    return buffer.getvalue()


def render_apng(frames: list[Image.Image], durations_ms: list[int] | int = 100) -> bytes:
    durations = durations_ms if isinstance(durations_ms, list) else [durations_ms] * len(frames)
    buffer = io.BytesIO()
    frames[0].save(buffer, format="PNG", save_all=True, append_images=frames[1:],
                   duration=durations, loop=0, disposal=1, blend=0)
    return buffer.getvalue()


RGB565_KEY = 0xF81F  # マゼンタ。透明画素をこの値で埋める（M5GFX の pushImage の透過色に渡す）


def render_rgb565(image: Image.Image, *, key: int = RGB565_KEY) -> tuple[bytes, dict[str, Any]]:
    """RGB565 のリトルエンディアン生バイト（行優先・パディング無し）と、寸法などの JSON。

    M5Stack（ESP32）の画面へそのまま送れる形。ドット絵は透過が 0/255 だけなので、
    透明画素は key で埋める。不透明画素が偶然 key と等しくなる場合は 1 階調ずらす
    （透明と誤認させない）。
    """
    out = bytearray()
    shifted = 0
    for r, g, b, a in pixels(image.convert("RGBA")):
        if a < ALPHA_THRESHOLD:
            value = key
        else:
            value = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            if value == key:
                value ^= 0x0020
                shifted += 1
        out += value.to_bytes(2, "little")
    return bytes(out), {
        "format": "RGB565_LE", "width": image.width, "height": image.height,
        "bytes": len(out), "stride_bytes": image.width * 2,
        "transparent_key": f"0x{key:04X}", "key_collisions_shifted": shifted,
    }


# ---------------------------------------------------------------- 検査

# 閉じた背景の漏れの不合格線。
LEAK_FAIL_PIXELS = 8
LEAK_FAIL_RATIO = 0.005
# 差分の版（被弾・ダメージなど）が基準から動いてよい量。重ねて差し替えるので 1 画素まで。
VARIANT_TOLERANCE_PX = 1.0
# 合わせ直すときに動かしてよい上限（キャンバスの辺に対する割合）。これを超えるなら別物の絵。
VARIANT_MAX_SHIFT_RATIO = 0.125


def _corner_alphas(frame: Image.Image) -> list[int]:
    a = frame.convert("RGBA").getchannel("A")
    w, h = a.size
    return [a.getpixel(c) for c in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]


def _opaque_box(frame: Image.Image) -> tuple[int, int, int, int] | None:
    return frame.convert("RGBA").getchannel("A").point(lambda a: 255 if a >= ALPHA_THRESHOLD else 0).getbbox()


def _centre(box: tuple[int, int, int, int]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def variant_offset(base: Image.Image, variant: Image.Image) -> tuple[float, float] | None:
    """基準に対する差分の版の、不透明な外接矩形の中心のずれ（x, y）。片方が空なら None。"""
    bb, vb = _opaque_box(base), _opaque_box(variant)
    if bb is None or vb is None:
        return None
    (bx, by), (vx, vy) = _centre(bb), _centre(vb)
    return (vx - bx, vy - by)


def align_variant(base: Image.Image, variant: Image.Image) -> tuple[Image.Image, tuple[int, int]]:
    """差分の版を、基準の外接矩形の中心へ整数画素だけ動かして合わせる。（画像, 動かした量）。

    拡縮・回転はしない（ドットが崩れる）。ずれが小さい（VARIANT_TOLERANCE_PX 以内）か、
    大きすぎる（キャンバスの辺の 1/8 超。別物の絵）ときは動かさない。
    """
    offset = variant_offset(base, variant)
    if offset is None:
        return variant, (0, 0)
    dx, dy = round(-offset[0]), round(-offset[1])
    limit = max(base.size) * VARIANT_MAX_SHIFT_RATIO
    if (abs(offset[0]) <= VARIANT_TOLERANCE_PX and abs(offset[1]) <= VARIANT_TOLERANCE_PX) \
            or abs(offset[0]) > limit or abs(offset[1]) > limit or (dx, dy) == (0, 0):
        return variant, (0, 0)
    shifted = Image.new("RGBA", variant.size, (0, 0, 0, 0))
    shifted.alpha_composite(variant.convert("RGBA"), (dx, dy))
    return shifted, (dx, dy)


def inspect_variants(base: Image.Image, variants: list[Image.Image]) -> list[dict[str, Any]]:
    """差分の版（被弾・ダメージなど）が基準と同じ場所・大きさか。基準へ重ねて差し替えるための関門。

    出どころ: kitepon/sprite-forge-mcp（MIT・fdb346d）の「ダメージ版は基準と canvas 完全一致・
    外接矩形の中心差 1.0px 以内」。考え方だけを参考にし、コードは写していない。
    """
    results: list[dict[str, Any]] = []
    sizes_equal = all(v.size == base.size for v in variants)
    results.append({"validator": "sprite.variant_canvas", "status": "passed" if sizes_equal else "failed",
                    "base": list(base.size), "variants": [list(v.size) for v in variants]})
    if not sizes_equal:
        return results
    worst = 0.0
    worst_size = 0
    empty = False
    bb = _opaque_box(base)
    for v in variants:
        off = variant_offset(base, v)
        vb = _opaque_box(v)
        if off is None or bb is None or vb is None:
            empty = True
            continue
        worst = max(worst, abs(off[0]), abs(off[1]))
        worst_size = max(worst_size, abs((vb[2] - vb[0]) - (bb[2] - bb[0])), abs((vb[3] - vb[1]) - (bb[3] - bb[1])))
    status = "failed" if empty or worst > VARIANT_TOLERANCE_PX else "passed"
    results.append({"validator": "sprite.variant_alignment", "status": status,
                    "max_centre_offset_px": round(worst, 2), "tolerance_px": VARIANT_TOLERANCE_PX,
                    "max_size_delta_px": worst_size, **({"reason": "empty_frame"} if empty else {})})
    return results


def _differing(a: Image.Image, b: Image.Image) -> int:
    pa_, pb = a.load(), b.load()
    count = 0
    for y in range(a.height):
        for x in range(a.width):
            u, v = pa_[x, y], pb[x, y]
            ua, va = u[3] >= ALPHA_THRESHOLD, v[3] >= ALPHA_THRESHOLD
            if ua != va or (ua and u[:3] != v[:3]):
                count += 1
    return count


def _mean_colour(f: Image.Image) -> tuple[float, float, float] | None:
    px = [p for p in pixels(f) if p[3] >= ALPHA_THRESHOLD]
    if not px:
        return None
    n = len(px)
    return (sum(p[0] for p in px) / n, sum(p[1] for p in px) / n, sum(p[2] for p in px) / n)


def inspect_frames(frames: list[Image.Image], *, loop: bool = True) -> list[dict[str, Any]]:
    """アニメの検査。各項目は {check, status(passed/warning/failed), ...}。"""
    results: list[dict[str, Any]] = []

    def add(check: str, status: str, **detail: Any) -> None:
        results.append({"validator": f"sprite.{check}", "status": status, **detail})

    sizes = {f.size for f in frames}
    add("frame_size", "passed" if len(sizes) == 1 else "failed", sizes=[list(s) for s in sorted(sizes)])
    if len(sizes) != 1:
        return results
    colours = sorted({px[:3] for f in frames for px in pixels(f) if px[3] >= ALPHA_THRESHOLD})
    add("palette", "passed" if len(colours) <= 64 else "warning", colors=len(colours))
    translucent = sum(1 for f in frames for px in pixels(f) if 0 < px[3] < 255)
    add("binary_alpha", "passed" if translucent == 0 else "warning", translucent_pixels=translucent)
    # 閉じた背景の漏れ（鍵の色が不透明のまま残る）。1 画素でも目に付くので、数画素なら警告、
    # 8 画素以上か不透明の 0.5% 以上なら不合格。
    leak = sum(pa.key_leak_pixels(f) for f in frames)
    opaque = sum(1 for f in frames for px in pixels(f) if px[3] >= ALPHA_THRESHOLD)
    leak_failed = leak >= LEAK_FAIL_PIXELS or (opaque and leak / opaque >= LEAK_FAIL_RATIO)
    add("enclosed_background", "passed" if leak == 0 else "failed" if leak_failed else "warning",
        leaked_pixels=leak)
    corners = [f for f in frames if _corner_alphas(f) != [0, 0, 0, 0]]
    add("transparent_corners", "passed" if not corners else "warning", frames_with_opaque_corner=len(corners))
    anchors = []
    for f in frames:
        try:
            anchors.append(pa.foot_anchor(f))
        except PixelArtError:
            anchors.append(None)
    if any(a is None for a in anchors):
        add("empty_frame", "failed")
    else:
        drift = max(abs(a[1] - anchors[0][1]) for a in anchors)  # type: ignore[index]
        add("foot_drift", "passed" if drift <= 1 else "warning", max_vertical_drift_px=drift)
    means = [_mean_colour(f) for f in frames]
    if all(m is not None for m in means) and len(means) > 1:
        overall = tuple(sum(m[i] for m in means) / len(means) for i in range(3))  # type: ignore[index]
        worst = max(math.dist(m, overall) for m in means)  # type: ignore[arg-type]
        add("color_shift", "passed" if worst <= 20 else "warning", max_mean_colour_distance=round(worst, 2))
    if len(frames) > 1:
        steps = [_differing(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]
        typical = sorted(steps)[len(steps) // 2]
        if loop:
            seam = _differing(frames[-1], frames[0])
            # 継ぎ目の差が、普通の隣り合うコマの差の 1.5 倍＋数画素を超えたら、跳ねて見える。
            limit = typical * 1.5 + 3
            add("loop_seam", "passed" if seam <= limit else "warning",
                seam_difference_px=seam, typical_step_px=typical)
        if steps and max(steps) > typical * 3 + 8:
            add("jump", "warning", max_step_px=max(steps), typical_step_px=typical)
        identical = sum(1 for i in range(len(frames) - 1) if steps[i] == 0)
        if identical:
            add("duplicate_frames", "warning", adjacent_identical=identical)
    return results
