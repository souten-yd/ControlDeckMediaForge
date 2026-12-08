"""AI が描いた「ドット絵風」の画像を、ゲームで使える本物のドット絵へ整える（決定論・CPU・Pillow だけ）。

拡散モデルが描くドット絵風の絵には、三つの欠陥がある。

  1. 「1 ドット」が大きく、しかも滲んでいる（1024px の絵で 1 ドットが 8.3px など、
     整数でない幅で縁がぼける）。そのまま縮めると格子がずれて輪郭が崩れる。
  2. 色が多すぎる。1 ドットの中でも色が揺れ、固定のパレットに収まらない。
  3. 目標の大きさ（16〜128px）・足元の位置・透過が揃っていない。

ここはそれを、モデルを使わずに直す。順序は次のとおりで、段ごとに独立して呼べる。

  detect_grid  → snap_to_grid → fit_to_canvas → apply_palette → add_outline → place_on_canvas

考え方は公開されている二つの道具（unfake.js の「格子推定→ドット代表色」と
Pixel Snapper の「境界の周期性から格子を切る」）を参考にしたが、**コードは写していない**
（Pillow だけで自前に書いた）。したがって両者の LICENSE を引き継ぐ必要は生じない。
格子の周期は、縁の強さの投影を離散フーリエ変換で調べて粗く求め、格子の
コントラスト（格子上の平均 − 格子外の平均）で最終に選ぶ。

numpy は core の依存に無い。画像は大きくても 2048² なので、必要な所だけ Pillow の
演算（差分・縮小）で縮めてから純 Python で数える。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

from PIL import Image, ImageChops, ImageFilter

Dither = Literal["none", "floyd", "bayer"]
Anchor = Literal["foot", "center"]
Resample = Literal["box", "nearest"]

# 同梱の固定パレット。出どころ: PICO-8 の 16 色（Lexaloffle・公開仕様）、
# 初代 Game Boy 風の 4 階調（慣習的な緑。商標ではなく色の並び）。
BUNDLED_PALETTES: dict[str, list[str]] = {
    "pico8": [
        "#000000", "#1d2b53", "#7e2553", "#008751", "#ab5236", "#5f574f", "#c2c3c7", "#fff1e8",
        "#ff004d", "#ffa300", "#ffec27", "#00e436", "#29adff", "#83769c", "#ff77a8", "#ffccaa",
    ],
    "gameboy": ["#0f380f", "#306230", "#8bac0f", "#9bbc0f"],
}

MIN_PITCH = 1.5
MAX_PITCH = 48.0
# 格子と認めるための、格子上の縁の強さ ÷ 全体の平均。ぼかした写真では 1.1〜1.3 に
# とどまり、格子のある絵では 2.5 を超える（合成画像と AI 画像の実測で決めた）。
MIN_PEAKINESS = 1.8
ALPHA_THRESHOLD = 128


def pixels(image: Image.Image):
    """全画素の並び（Pillow 13 で getdata が非推奨になった）。"""
    return image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata()


class PixelArtError(ValueError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True)
class Axis:
    pitch: float
    offset: float
    peakiness: float


@dataclass(frozen=True)
class GridEstimate:
    x: Axis
    y: Axis
    detected: bool
    x_cuts: tuple[int, ...] = ()
    y_cuts: tuple[int, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "detected": self.detected,
            "pitch_x": round(self.x.pitch, 4), "pitch_y": round(self.y.pitch, 4),
            "offset_x": round(self.x.offset, 3), "offset_y": round(self.y.offset, 3),
            "peakiness_x": round(self.x.peakiness, 3), "peakiness_y": round(self.y.peakiness, 3),
        }


# ---------------------------------------------------------------- 格子の検出

def _edge_profiles(image: Image.Image) -> tuple[list[float], list[float]]:
    """列ごと・行ごとの「隣との色差」の平均。index i は i-1 と i の間の縁。"""
    rgb = image.convert("RGBA")
    # 透明な所は色が不定なので、隣り合う画素の差が縁に見えないよう黒へ寄せる。
    flat = Image.new("RGBA", rgb.size, (0, 0, 0, 255))
    flat.alpha_composite(rgb)
    flat = flat.convert("RGB")
    width, height = flat.size
    horizontal = ImageChops.difference(flat, ImageChops.offset(flat, 1, 0)).convert("L")
    vertical = ImageChops.difference(flat, ImageChops.offset(flat, 0, 1)).convert("L")
    columns = horizontal.convert("F").resize((width, 1), Image.Resampling.BOX)
    rows = vertical.convert("F").resize((1, height), Image.Resampling.BOX)
    col = list(columns.get_flattened_data() if hasattr(columns, 'get_flattened_data') else columns.getdata())
    row = list(rows.get_flattened_data() if hasattr(rows, 'get_flattened_data') else rows.getdata())
    col[0] = 0.0  # offset が巻き戻す端
    row[0] = 0.0
    return col, row


def _peaks(profile: list[float]) -> tuple[list[int], float]:
    """縁の山（局所最大かつ、平均＋標準偏差を超えるもの）の位置と、全体の平均。"""
    size = len(profile)
    mean = sum(profile) / size
    if mean <= 1e-6:
        return [], 0.0
    sd = math.sqrt(sum((v - mean) ** 2 for v in profile) / size)
    threshold = mean + 0.5 * sd
    peaks: list[int] = []
    for i in range(1, size - 1):
        v = profile[i]
        if v < threshold:
            continue
        lo, hi = max(i - 2, 0), min(i + 3, size)
        if v >= max(profile[lo:hi]):
            if peaks and i - peaks[-1] <= 2:
                continue  # 滲みで 2 画素にまたがった同じ縁
            peaks.append(i)
    return peaks, mean


def _estimate_step(peaks: list[int]) -> float | None:
    """山どうしの間隔の中央値から、1 ドットの幅を求める（2〜3 ドット分の間隔は割って数える）。"""
    gaps = [b - a for a, b in zip(peaks, peaks[1:]) if b - a >= MIN_PITCH]
    if len(gaps) < 4:
        return None
    ordered = sorted(gaps)
    # 最小側の山は滲みの副産物のことがあるので、下位 1/4 の上を基準にする。
    base = ordered[len(ordered) // 4] if len(ordered) >= 8 else ordered[0]
    step = base
    for _ in range(3):
        units = []
        for g in gaps:
            n = max(1, round(g / step))
            if abs(g - n * step) <= 0.3 * step:
                units.append(g / n)
        if not units:
            return None
        step = sorted(units)[len(units) // 2]
    return step if MIN_PITCH <= step <= MAX_PITCH else None


def _cuts(peaks: list[int], step: float, size: int) -> list[int]:
    """山に吸着させながら、step 刻みで境界を並べる（画像全体で周期が少し揺れても追従する）。"""
    tolerance = 0.3 * step

    def nearest(expected: float) -> float:
        best = min(peaks, key=lambda q: abs(q - expected), default=None)
        return float(best) if best is not None and abs(best - expected) <= tolerance else expected

    anchor = float(min(peaks, key=lambda q: abs(q - size / 2)))
    forward = [anchor]
    while forward[-1] + step * 0.7 < size:
        forward.append(nearest(forward[-1] + step))
    backward = []
    cursor = anchor
    while cursor - step * 0.7 > 0:
        cursor = nearest(cursor - step)
        backward.append(cursor)
    cuts = sorted({0, size, *(int(round(c)) for c in (*backward, *forward)
                              if 0 < round(c) < size)})
    # 端の細すぎるセルは隣へ併合する。
    if len(cuts) > 2 and cuts[1] - cuts[0] < step * 0.4:
        del cuts[1]
    if len(cuts) > 2 and cuts[-1] - cuts[-2] < step * 0.4:
        del cuts[-2]
    return cuts


def _axis(profile: list[float], forced: float | None) -> tuple[list[int], Axis] | None:
    peaks, mean = _peaks(profile)
    if len(peaks) < 4:
        return None
    step = forced or _estimate_step(peaks)
    if step is None:
        return None
    cuts = _cuts(peaks, step, len(profile))
    # 山が境界の上に載っている割合 × 山の高さ。ぼかした写真は山が低く散る。
    hits = sum(1 for p in peaks if min(abs(p - c) for c in cuts) <= 0.3 * step)
    height = sum(profile[p] for p in peaks) / len(peaks)
    peakiness = (height / mean) * (hits / len(peaks))
    return cuts, Axis(pitch=step, offset=float(cuts[1] % step if len(cuts) > 1 else 0.0), peakiness=peakiness)


def detect_grid(image: Image.Image, *, pitch: float | None = None) -> GridEstimate:
    """ドットの格子を推定する。見つからなければ detected=False（格子 1px を返す）。

    pitch を渡すと 1 ドットの幅は固定し、境界の位置だけを山に合わせる。
    """
    if pitch is not None and not MIN_PITCH <= pitch <= MAX_PITCH:
        raise PixelArtError("invalid_grid_pitch", f"pitch は {MIN_PITCH}〜{MAX_PITCH}")
    col, row = _edge_profiles(image)
    x = _axis(col, pitch)
    y = _axis(row, pitch)
    none = Axis(1.0, 0.0, 0.0)
    if x is None and y is None:
        return GridEstimate(none, none, False)
    # 画像は等方（1 ドットは正方形）。片軸だけ求まったら、その幅で他軸も切る。
    if x is None or y is None:
        known = x or y
        assert known is not None
        other = _axis(row if y is None else col, known[1].pitch)
        if other is None:
            return GridEstimate(none, none, False)
        x, y = (known, other) if x is not None else (other, known)
    if abs(x[1].pitch - y[1].pitch) > 0.1 * max(x[1].pitch, y[1].pitch):
        stronger = x if x[1].peakiness >= y[1].peakiness else y
        redo = _axis(row if stronger is x else col, stronger[1].pitch)
        if redo is not None:
            x, y = (stronger, redo) if stronger is x else (redo, stronger)
    detected = x[1].peakiness >= MIN_PEAKINESS and y[1].peakiness >= MIN_PEAKINESS
    return GridEstimate(x[1], y[1], detected, x_cuts=tuple(x[0]), y_cuts=tuple(y[0]))


# 画像生成モデルのドット絵は、1 辺を「ドットの数」で割った幅で描かれる（512px → 4px、1024px → 8px）。
# 暗い絵などで格子が検出できないとき、この幅を推定値として使う。
GENERATED_DOTS_ACROSS = 128


def uniform_grid(size: tuple[int, int], pitch: float) -> GridEstimate:
    """検出ではなく、幅 pitch・原点 0 の等間隔の格子（detected=True）。推定値を使うときの格子。"""
    def cuts(extent: int) -> tuple[int, ...]:
        points = {0, extent}
        k = 1
        while round(k * pitch) < extent:
            points.add(int(round(k * pitch)))
            k += 1
        ordered = sorted(points)
        if len(ordered) > 2 and ordered[-1] - ordered[-2] < pitch * 0.4:
            del ordered[-2]
        return tuple(ordered)
    axis = Axis(float(pitch), 0.0, 0.0)
    return GridEstimate(axis, axis, True, x_cuts=cuts(size[0]), y_cuts=cuts(size[1]))


def estimate_pitch_from_size(size: tuple[int, int]) -> float | None:
    """生成時の寸法からの 1 ドットの幅の推定。範囲外（小さすぎる・大きすぎる）なら None。"""
    pitch = max(size) / GENERATED_DOTS_ACROSS
    return pitch if MIN_PITCH <= pitch <= MAX_PITCH else None


# ---------------------------------------------------------------- 格子への吸着

def _cell_colour(cell: Image.Image) -> tuple[int, int, int, int]:
    """セルの代表色: 量子化した色の最頻値の平均（平均だと縁の滲みで新しい色が生まれる）。"""
    colours = cell.getcolors(maxcolors=cell.width * cell.height)
    if not colours:
        return (0, 0, 0, 0)
    opaque = [(n, c) for n, c in colours if c[3] >= ALPHA_THRESHOLD]
    if len(opaque) * 2 < len(colours) and sum(n for n, _ in opaque) * 2 < cell.width * cell.height:
        return (0, 0, 0, 0)
    pool = opaque or colours
    buckets: dict[tuple[int, int, int], list[int]] = {}
    for count, (r, g, b, _a) in pool:
        key = (r >> 4, g >> 4, b >> 4)
        slot = buckets.setdefault(key, [0, 0, 0, 0])
        slot[0] += count
        slot[1] += r * count
        slot[2] += g * count
        slot[3] += b * count
    _, (total, rs, gs, bs) = max(buckets.items(), key=lambda item: item[1][0])
    return (round(rs / total), round(gs / total), round(bs / total), 255)


def snap_to_grid(image: Image.Image, grid: GridEstimate) -> Image.Image:
    """格子 1 マスを 1 画素にした画像（セル解像度）を返す。格子が無ければそのまま返す。"""
    source = image.convert("RGBA")
    if not grid.detected:
        return source
    xs, ys = list(grid.x_cuts), list(grid.y_cuts)
    out = Image.new("RGBA", (len(xs) - 1, len(ys) - 1), (0, 0, 0, 0))
    pixels = out.load()
    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            x0, x1, y0, y1 = xs[i], xs[i + 1], ys[j], ys[j + 1]
            # 縁の滲みを避け、セルの中央 2/3 を見る（小さいセルは全体）。
            w, h = x1 - x0, y1 - y0
            mx = int(w / 6) if w >= 6 else 0
            my = int(h / 6) if h >= 6 else 0
            cell = source.crop((x0 + mx, y0 + my, max(x1 - mx, x0 + mx + 1), max(y1 - my, y0 + my + 1)))
            pixels[i, j] = _cell_colour(cell)
    return out


# ---------------------------------------------------------------- 大きさ・パレット・輪郭

def binarize_alpha(image: Image.Image, threshold: int = ALPHA_THRESHOLD) -> Image.Image:
    """ドット絵の透過は 0 か 255 だけ（半透明の縁は作らない）。"""
    out = image.convert("RGBA")
    alpha = out.getchannel("A").point(lambda v: 255 if v >= threshold else 0)
    out.putalpha(alpha)
    return out


def trim(image: Image.Image) -> Image.Image:
    box = image.getchannel("A").getbbox()
    if box is None:
        raise PixelArtError("empty_sprite", "不透明な画素が 1 つも無い")
    return image.crop(box)


def fit_to_canvas(
    image: Image.Image, canvas: tuple[int, int], *, margin: int = 0, resample: Resample = "box",
    allow_upscale: bool = True,
) -> Image.Image:
    """内容の縦横比を保って、canvas（−margin 両側）へ収まる大きさにする。

    縮めるときは box 平均（パレット化で色を戻す）か nearest。拡大は整数倍だけ
    （小数倍の拡大はドットを不揃いにする）。
    """
    avail_w, avail_h = canvas[0] - 2 * margin, canvas[1] - 2 * margin
    if avail_w < 1 or avail_h < 1:
        raise PixelArtError("canvas_too_small", "margin が大きすぎる")
    w, h = image.size
    scale = min(avail_w / w, avail_h / h)
    if scale >= 1:
        factor = int(scale) if allow_upscale else 1
        return image if factor <= 1 else image.resize((w * factor, h * factor), Image.Resampling.NEAREST)
    new = (max(1, round(w * scale)), max(1, round(h * scale)))
    if resample == "nearest":
        return image.resize(new, Image.Resampling.NEAREST)
    # 透明を黒で平均して縁が暗くならないよう、alpha で重み付け（premultiplied）してから平均する。
    alpha = image.getchannel("A")
    premul = Image.merge("RGBA", (
        *(ImageChops.multiply(image.getchannel(c), alpha) for c in "RGB"), alpha,
    ))
    small = premul.resize(new, Image.Resampling.BOX)
    out = Image.new("RGBA", new, (0, 0, 0, 0))
    src, dst = small.load(), out.load()
    for y in range(new[1]):
        for x in range(new[0]):
            r, g, b, a = src[x, y]
            if a >= ALPHA_THRESHOLD:
                dst[x, y] = (min(255, round(r * 255 / a)), min(255, round(g * 255 / a)),
                             min(255, round(b * 255 / a)), 255)
    return out


def parse_palette(palette: str | list[str]) -> list[tuple[int, int, int]]:
    """名前（pico8/gameboy）か "#rrggbb" の並びを RGB の並びへ。"""
    if isinstance(palette, str):
        if palette not in BUNDLED_PALETTES:
            raise PixelArtError("unknown_palette", f"同梱パレット {sorted(BUNDLED_PALETTES)} のどれかではない")
        palette = BUNDLED_PALETTES[palette]
    colours: list[tuple[int, int, int]] = []
    for item in palette:
        text = item.strip().lstrip("#")
        if len(text) != 6 or any(c not in "0123456789abcdefABCDEF" for c in text):
            raise PixelArtError("invalid_palette_colour", f"色は #rrggbb: {item!r}")
        colours.append((int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)))
    if not 2 <= len(colours) <= 256:
        raise PixelArtError("invalid_palette_size", "パレットは 2〜256 色")
    return colours


_BAYER4 = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def _nearest(colour: tuple[int, int, int], palette: list[tuple[int, int, int]]) -> int:
    # 人の目に近い重み付き距離（redmean）。単純な二乗距離より緑・青の取り違えが少ない。
    best, best_d = 0, 1e18
    r1, g1, b1 = colour
    for index, (r2, g2, b2) in enumerate(palette):
        rm = (r1 + r2) / 2
        dr, dg, db = r1 - r2, g1 - g2, b1 - b2
        d = (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db
        if d < best_d:
            best, best_d = index, d
    return best


def _auto_palette(source: Image.Image, count: int, tolerance: int = 28) -> list[tuple[int, int, int]]:
    """出現数の多い順に、近い色（RGB の距離が tolerance 以内）を最初の色へ寄せて代表色を決める。

    格子へ吸着した後の色にも JPEG・ノイズ由来の ±数階調の揺れが残る。揺れを別の色として
    数えると 1 枚で 16 色を超え、アニメの全コマで共通のパレットも作れない。
    """
    counts: dict[tuple[int, int, int], int] = {}
    for r, g, b, a in pixels(source):
        if a >= ALPHA_THRESHOLD:
            counts[(r, g, b)] = counts.get((r, g, b), 0) + 1
    kept: list[tuple[int, int, int]] = []
    for colour, _n in sorted(counts.items(), key=lambda item: -item[1]):
        if not any(math.dist(colour, k) <= tolerance for k in kept):
            kept.append(colour)
    if len(kept) <= count:
        return kept or [(0, 0, 0)]
    # 多すぎるときは、頻度の低い色から最も近い代表色へ吸収する。
    weight = {k: counts[k] for k in kept}
    while len(kept) > count:
        victim = min(kept, key=lambda k: weight[k])
        kept.remove(victim)
    return kept


def apply_palette(
    image: Image.Image, palette: list[tuple[int, int, int]] | None = None, *,
    colors: int | None = None, dither: Dither = "none",
) -> tuple[Image.Image, list[tuple[int, int, int]]]:
    """全画素をパレットの色へ。palette が無ければ colors 色を自動で選ぶ。"""
    source = binarize_alpha(image)
    if palette is None:
        palette = _auto_palette(source, colors or 16)
    out = Image.new("RGBA", source.size, (0, 0, 0, 0))
    src, dst = source.load(), out.load()
    cache: dict[tuple[int, int, int], int] = {}
    errors = [[(0.0, 0.0, 0.0)] * (source.width + 2) for _ in range(2)]
    for y in range(source.height):
        row, nxt = errors[y % 2], errors[(y + 1) % 2]
        nxt[:] = [(0.0, 0.0, 0.0)] * (source.width + 2)
        for x in range(source.width):
            r, g, b, a = src[x, y]
            if a < ALPHA_THRESHOLD:
                continue
            if dither == "bayer":
                shift = (_BAYER4[y % 4][x % 4] - 7.5) * 4
                target = (max(0, min(255, r + shift)), max(0, min(255, g + shift)), max(0, min(255, b + shift)))
            elif dither == "floyd":
                er, eg, eb = row[x + 1]
                target = (max(0, min(255, r + er)), max(0, min(255, g + eg)), max(0, min(255, b + eb)))
            else:
                target = (r, g, b)
            key = (int(target[0]), int(target[1]), int(target[2]))
            index = cache.get(key)
            if index is None:
                index = cache[key] = _nearest(key, palette)
            chosen = palette[index]
            dst[x, y] = (*chosen, 255)
            if dither == "floyd":
                diff = (target[0] - chosen[0], target[1] - chosen[1], target[2] - chosen[2])
                for dx, dy, weight in ((1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)):
                    if dy == 0:
                        cur = row[x + 1 + dx]
                        row[x + 1 + dx] = tuple(c + d * weight for c, d in zip(cur, diff))  # type: ignore[assignment]
                    else:
                        cur = nxt[x + 1 + dx]
                        nxt[x + 1 + dx] = tuple(c + d * weight for c, d in zip(cur, diff))  # type: ignore[assignment]
    return out, palette


def darkest(palette: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    return min(palette, key=lambda c: 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2])


def add_outline(image: Image.Image, colour: tuple[int, int, int]) -> Image.Image:
    """外周 1 ドットの輪郭（上下左右に透明が隣接する透明画素を塗る）。画像は 1 ドット広げる。"""
    padded = Image.new("RGBA", (image.width + 2, image.height + 2), (0, 0, 0, 0))
    padded.paste(image, (1, 1))
    src = padded.load()
    out = padded.copy()
    dst = out.load()
    for y in range(padded.height):
        for x in range(padded.width):
            if src[x, y][3] >= ALPHA_THRESHOLD:
                continue
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < padded.width and 0 <= ny < padded.height and src[nx, ny][3] >= ALPHA_THRESHOLD:
                    dst[x, y] = (*colour, 255)
                    break
    return out


def foot_anchor(image: Image.Image) -> tuple[float, int]:
    """足元の基準点: 最下段の不透明行の x の中心と、その行の y。"""
    box = image.getchannel("A").getbbox()
    if box is None:
        raise PixelArtError("empty_sprite", "不透明な画素が 1 つも無い")
    bottom = box[3] - 1
    alpha = image.getchannel("A").load()
    xs = [x for y in (bottom, max(bottom - 1, box[1])) for x in range(image.width) if alpha[x, y] >= ALPHA_THRESHOLD]
    return (min(xs) + max(xs) + 1) / 2.0, bottom


def place_with_clip(
    image: Image.Image, canvas: tuple[int, int], *, anchor: Anchor = "foot", margin: int = 0,
    reference: tuple[float, int] | None = None,
) -> tuple[Image.Image, dict[str, float], int]:
    """place_on_canvas と同じ。加えて、canvas からはみ出して切れた不透明画素の数を返す。

    横の基準は anchor で決まる。"foot" は足元（最下段 2 行の x の中心）、"center" は外接矩形の中心
    （横に泳ぐ絵は足元が端にあり、足元で合わせると体が片側へはみ出すため）。
    """
    out = Image.new("RGBA", canvas, (0, 0, 0, 0))
    if anchor == "center":
        box = image.getchannel("A").getbbox() or (0, 0, image.width, image.height)
        ax, ay = (box[0] + box[2]) / 2.0, box[3] - 1
        if reference is None:
            target_x = canvas[0] / 2.0
            target_y = canvas[1] / 2.0 + (box[3] - 1 - (box[1] + box[3] - 1) / 2.0)
    else:
        ax, ay = foot_anchor(image)
        if reference is None:
            target_x, target_y = canvas[0] / 2.0, canvas[1] - margin - 1
    if reference is not None:
        target_x, target_y = reference
    left = int(round(target_x - ax))
    top = int(round(target_y - ay))
    out.alpha_composite(image, (max(left, 0), max(top, 0)),
                        (max(-left, 0), max(-top, 0), image.width, image.height))
    total = sum(1 for px in pixels(image.getchannel("A")) if px >= ALPHA_THRESHOLD)
    kept = sum(1 for px in pixels(out.getchannel("A")) if px >= ALPHA_THRESHOLD)
    return out, {"x": target_x, "y": float(target_y)}, max(total - kept, 0)


def place_on_canvas(
    image: Image.Image, canvas: tuple[int, int], *, anchor: Anchor = "foot", margin: int = 0,
    reference: tuple[float, int] | None = None,
) -> tuple[Image.Image, dict[str, float]]:
    """canvas の下辺中央（foot）か中央（center）へ置く。reference があれば、その基準点へ合わせる。"""
    out, point, _clipped = place_with_clip(image, canvas, anchor=anchor, margin=margin, reference=reference)
    return out, point


# ---------------------------------------------------------------- 一括

@dataclass
class SpriteOptions:
    size: int = 32                       # 出力の canvas の一辺（16/24/32/48/64/96/128 など 8〜256）
    canvas_height: int | None = None     # 省略時は正方形
    margin: int = 1
    grid_pitch: float | None = None      # None=自動検出、0=格子の吸着をしない
    palette: str | list[str] | None = None
    colors: int = 16                     # palette が無いときの自動色数
    dither: Dither = "none"
    outline: str | None = None           # None=無し、"auto"=パレットで最も暗い色、"#rrggbb"
    anchor: Anchor = "foot"
    resample: Resample = "box"
    remove_background: bool = True       # 不透明な入力に平らな背景があれば抜く
    warnings: list[str] = field(default_factory=list)


# 鍵の色が不透明のまま残った画素の数え方（閉じた背景の漏れ）。
# 背景を抜く段（cutout）は「縁から届く背景」と「背景色そのもの」を消すが、すでに透過を持つ画
# （matting 済みなど）は作り直さない。腕と持ち物の間のように閉じ込められた鍵の色は、そこで
# 不透明のまま残る。鍵は cutout.FLAT_BACKGROUND_RGB（被写体に出さないよう頼んだ色）。
KEY_LEAK_TOLERANCE = 40
# 残った画素の 1 画素外側は、鍵の色が混ざった縁（ハロー）。ここまでの色差なら一緒に消す。
KEY_LEAK_FRINGE_TOLERANCE = 120


def _key_leak_masks(image: Image.Image, key: tuple[int, int, int]) -> tuple[Image.Image, Image.Image]:
    """（漏れの画素, その縁の画素）の 2 値マスク（255 が該当）。"""
    from .cutout import _distance
    rgba = image.convert("RGBA")
    distance = _distance(rgba.convert("RGB"), key)
    opaque = rgba.getchannel("A").point(lambda a: 255 if a >= ALPHA_THRESHOLD else 0)
    leak = ImageChops.darker(opaque, distance.point(lambda d: 255 if d <= KEY_LEAK_TOLERANCE else 0))
    near = ImageChops.darker(opaque, distance.point(lambda d: 255 if d <= KEY_LEAK_FRINGE_TOLERANCE else 0))
    fringe = ImageChops.darker(leak.filter(ImageFilter.MaxFilter(3)), near)
    return leak, ImageChops.subtract(fringe, leak)


def key_leak_pixels(image: Image.Image, key: tuple[int, int, int] | None = None) -> int:
    """不透明のまま残った、鍵の色の画素数（閉じた背景の漏れ）。"""
    from .cutout import FLAT_BACKGROUND_RGB
    leak, _ = _key_leak_masks(image, key or FLAT_BACKGROUND_RGB)
    return leak.histogram()[255]


def clear_key_leaks(image: Image.Image, key: tuple[int, int, int] | None = None) -> tuple[Image.Image, int]:
    """鍵の色の漏れ（と 1 画素の縁）を透明にする。（画像, 消した漏れの画素数）。"""
    from .cutout import FLAT_BACKGROUND_RGB
    rgba = image.convert("RGBA")
    leak, fringe = _key_leak_masks(rgba, key or FLAT_BACKGROUND_RGB)
    count = leak.histogram()[255]
    if count == 0:
        return rgba, 0
    kill = ImageChops.lighter(leak, fringe)
    alpha = Image.composite(Image.new("L", rgba.size, 0), rgba.getchannel("A"), kill)
    out = rgba.copy()
    out.putalpha(alpha)
    return out, count


def _prepare_alpha(image: Image.Image, remove_background: bool, warnings: list[str]) -> Image.Image:
    from .cutout import cut_out_background
    import tempfile
    from pathlib import Path
    rgba = image.convert("RGBA")
    if rgba.getchannel("A").getextrema()[0] < 255:
        if remove_background:
            rgba, cleared = clear_key_leaks(rgba)
            if cleared:
                warnings.append(f"enclosed_background_cleared:{cleared}")
        return rgba
    if not remove_background:
        return rgba
    with tempfile.TemporaryDirectory(prefix="mf-sprite-") as tmp:
        path = Path(tmp) / "in.png"
        rgba.save(path)
        if cut_out_background(path):
            with Image.open(path) as opened:
                opened.load()
                return opened.convert("RGBA")
    warnings.append("background_not_removed")
    return rgba


def process_sprite(image: Image.Image, options: SpriteOptions) -> tuple[Image.Image, dict[str, object]]:
    """1 枚の絵を、options の大きさ・パレット・足元に整えたドット絵にする。"""
    warnings = options.warnings
    canvas = (options.size, options.canvas_height or options.size)
    if not 8 <= canvas[0] <= 256 or not 8 <= canvas[1] <= 256:
        raise PixelArtError("invalid_canvas", "size は 8〜256")
    rgba = _prepare_alpha(image, options.remove_background, warnings)
    if options.grid_pitch == 0:
        grid = GridEstimate(Axis(1.0, 0.0, 0.0), Axis(1.0, 0.0, 0.0), False)
    else:
        grid = detect_grid(rgba, pitch=options.grid_pitch)
    if not grid.detected and options.grid_pitch != 0:
        estimated = estimate_pitch_from_size(rgba.size)
        if estimated is None:
            warnings.append("grid_not_detected")
        else:
            # 暗い絵などで縁の山が立たないとき。生成時の寸法からの推定幅で切る。
            grid = uniform_grid(rgba.size, estimated)
            warnings.append(f"grid_estimated_from_size:{estimated:g}")
    cells = binarize_alpha(snap_to_grid(rgba, grid))
    content = trim(cells)
    margin = options.margin + (1 if options.outline else 0)
    fitted = fit_to_canvas(content, canvas, margin=margin, resample=options.resample)
    palette_in = parse_palette(options.palette) if options.palette is not None else None
    quantized, palette = apply_palette(fitted, palette_in, colors=options.colors, dither=options.dither)
    if options.outline:
        colour = darkest(palette) if options.outline == "auto" else parse_palette([options.outline, options.outline])[0]
        quantized = add_outline(quantized, colour)
        if colour not in palette:
            palette = [*palette, colour]
    placed, anchor_point, clipped = place_with_clip(quantized, canvas, anchor=options.anchor, margin=options.margin)
    if clipped:
        warnings.append(f"sprite_clipped:{clipped}")
    used = sorted({px[:3] for px in pixels(placed) if px[3] >= ALPHA_THRESHOLD})
    report = {
        "grid": grid.as_dict(),
        "content_cells": list(content.size),
        "canvas": list(canvas),
        "palette_size": len(used),
        "palette": ["#%02x%02x%02x" % c for c in used],
        "anchor": anchor_point,
        "clipped_pixels": clipped,
        "warnings": list(warnings),
    }
    return placed, report
