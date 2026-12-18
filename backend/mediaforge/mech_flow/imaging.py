"""緑の背景（#00b140）を抜く・候補を採点する。PIL だけ（core の venv に numpy は無い）。CPU・決定論。

評価（whole-first）の key_alpha / despill / cool_score を、numpy 無しで移した。
色の距離は最大の差（チャンネルごとの差の最大）で測る（評価はユークリッド距離）。閾値は同じ尺度に直してある。
"""

from __future__ import annotations

import statistics
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .. import matting
from ..config import REPOSITORY_ROOT
from ..cutout import apply_matte
from ..paths import contained
from .common import BG, H, W


def _clip_line(lo: float, hi: float, invert: bool):
    """値 v を lo..hi で 0..255 に伸ばす表（invert なら反転）。"""
    table = []
    for v in range(256):
        t = min(1.0, max(0.0, (v - lo) / (hi - lo)))
        table.append(round((1 - t if invert else t) * 255))
    return table


def key_alpha(image: Image.Image, lo: int = 40, hi: int = 110) -> Image.Image:
    """背景（緑）を抜いた alpha（L）。

    (1) 緑の優勢度 gd = G - max(R, B) が大きい所（影も含む）と (2) 縁の中央値の色に近い所、の両方を背景とみなす。
    生成の背景は #00b140 ちょうどではない（明るい緑・暗い青緑へ寄る）ため、縁の色も見る。
    """
    rgb = image.convert("RGB")
    r, g, b = rgb.split()
    gd = ImageChops.subtract(g, ImageChops.lighter(r, b))          # 負は 0 に切れる（緑でない = 前景）
    a_gd = gd.point(_clip_line(lo, hi, True))
    strips = [rgb.crop(box) for box in ((0, 0, rgb.width, 8), (0, rgb.height - 8, rgb.width, rgb.height),
                                        (0, 0, 8, rgb.height), (rgb.width - 8, 0, rgb.width, rgb.height))]
    bg = tuple(int(statistics.median(b"".join(strip.getchannel(i).tobytes() for strip in strips))) for i in range(3))
    diff = ImageChops.lighter(ImageChops.lighter(
        ImageChops.difference(r, Image.new("L", rgb.size, bg[0])),
        ImageChops.difference(g, Image.new("L", rgb.size, bg[1]))),
        ImageChops.difference(b, Image.new("L", rgb.size, bg[2])))
    a_d = diff.point(_clip_line(20, 55, False))
    greenish = bg[1] - max(bg[0], bg[2]) > 25
    return ImageChops.darker(a_gd, a_d) if greenish else a_d


def despill(image: Image.Image, alpha: Image.Image) -> Image.Image:
    """縁の緑かぶりを削る（縁だけ G を max(R, B) + 12 に抑える）。"""
    r, g, b = image.convert("RGB").split()
    limit = ImageChops.lighter(r, b).point([min(255, v + 12) for v in range(256)])
    edge = alpha.point([255 if v < 250 else 0 for v in range(256)])
    g2 = Image.composite(ImageChops.darker(g, limit), g, edge)
    return Image.merge("RGB", (r, g2, b))


def cutout(image: Image.Image) -> Image.Image:
    """背景を抜いた RGBA。"""
    alpha = key_alpha(image)
    out = despill(image, alpha).convert("RGBA")
    out.putalpha(alpha)
    return out


def cutout_frames(frames: list[Image.Image], work: Path, *, runtime_python: Path | None,
                  weights: Path | None) -> tuple[list[Image.Image], dict[str, Any]]:
    """動画のコマの背景を抜く。jobs の `_cut_out` と同じ道: 形の推定（BiRefNet・CPU）→ 使えないコマだけクロマキー。

    推定は全コマを 1 process でまとめて回す（起動を枚数ぶん払わない）。経路ごと使えなければ全コマがクロマキー、
    一部のコマだけ失敗したらそのコマだけクロマキー。どちらの道でも縁の緑を despill する。
    戻りの report は、方法ごとのコマ数・退避したコマの番号と理由（段の記録と provenance に残す）。
    """
    count = len(frames)
    methods = ["chroma"] * count
    reasons: dict[int, str] = {}
    results: list[Image.Image | None] = [None] * count
    unavailable: str | None = None
    root = contained(work, work / "matte")
    root.mkdir(parents=True, exist_ok=True)
    pairs = [(root / f"src-{i:04d}.png", root / f"mask-{i:04d}.png") for i in range(count)]
    try:
        for frame, (src, _) in zip(frames, pairs):
            frame.convert("RGBA").save(src)
        errors = matting.matte_masks(pairs, runtime_python=runtime_python, model_path=weights, repository_root=REPOSITORY_ROOT)
    except matting.MattingUnavailable as exc:
        unavailable, errors = str(exc)[:300], ["matting unavailable"] * count
    for i, (src, mask) in enumerate(pairs):
        if errors[i] is not None:
            reasons[i] = str(errors[i])
        elif apply_matte(src, mask):
            with Image.open(src) as opened:
                opened.load()
                matted = opened.convert("RGBA")
            results[i] = despill(matted.convert("RGB"), matted.getchannel("A")).convert("RGBA")
            results[i].putalpha(matted.getchannel("A"))
            methods[i] = "matte"
        else:
            reasons[i] = "matte rejected by apply_matte"
    for i in range(count):
        if results[i] is None:
            results[i] = cutout(frames[i])
    report = {"matte": methods.count("matte"), "chroma": methods.count("chroma"),
              "matting": "unavailable: " + unavailable if unavailable else "used",
              "chroma_frames": {str(i): reasons.get(i, "") for i in range(count) if methods[i] == "chroma"}}
    return [r for r in results if r is not None], report


# ── 採点 ───────────────────────────────────────────────────────────────
def _grow(mask: Image.Image, steps: int) -> Image.Image:
    for _ in range(steps):
        mask = mask.filter(ImageFilter.MaxFilter(3))
    return mask


def _shrink(mask: Image.Image, steps: int) -> Image.Image:
    for _ in range(steps):
        mask = mask.filter(ImageFilter.MinFilter(3))
    return mask


def _count(mask: Image.Image) -> int:
    return mask.histogram()[255]


def _binary(image: Image.Image, threshold: int) -> Image.Image:
    return image.point([255 if v > threshold else 0 for v in range(256)])


def score_candidate(candidate: Image.Image, labels: Image.Image, weapon_box: list[int]) -> dict[str, Any]:
    """肉付けの候補 1 枚の採点。

    cov     簡易図形の芯（収縮した輪郭）のうち機体が埋めた割合。高いほど輪郭が合っている。
    weapon  武器の棒の領域のうち機体が出ている割合。
    green   図形から離れた所が緑の背景である割合。
    spill   図形の外にはみ出した機体の面積（図形の近傍に対する比）。小さいほどよい。
    bg_std  図形から離れた所の色のばらつき。小さいほど単色の背景。
    total   上の合成（大きいほどよい。順位づけ専用の目安で、見た目の良さそのものではない）。
    """
    if candidate.size != (W, H):
        candidate = candidate.resize((W, H), Image.LANCZOS)
    rgb = candidate.convert("RGB")
    shape = _binary(labels, 0)
    core = _shrink(shape, 3)
    near = _grow(shape, 25)
    outside = ImageChops.invert(near)
    body = _binary(key_alpha(rgb), 128)
    core_n = max(1, _count(core))
    cov = _count(ImageChops.darker(body, core)) / core_n
    x0, x1, y0, y1 = weapon_box_clamped(weapon_box)
    wbox = body.crop((x0, y0, x1, y1))
    weapon = _count(wbox) / max(1, wbox.width * wbox.height)
    r, g, b = rgb.split()
    green_mask = _binary(ImageChops.subtract(g, ImageChops.lighter(r, b)), 60)
    out_n = max(1, _count(outside))
    green = _count(ImageChops.darker(green_mask, outside)) / out_n
    stat = ImageStat.Stat(rgb, mask=outside)
    bg_std = sum(stat.stddev) / 3
    spill = _count(ImageChops.darker(body, outside)) / max(1, _count(near))
    total = cov + 0.5 * weapon + 0.3 * green - 0.5 * min(1.0, spill) - 0.002 * bg_std
    return {"cov": round(cov, 3), "weapon": round(weapon, 3), "green": round(green, 3),
            "bg_std": round(bg_std, 1), "spill": round(spill, 3), "total": round(total, 4)}


def weapon_box_clamped(box: list[int]) -> tuple[int, int, int, int]:
    x0, x1, y0, y1 = box
    x0, x1 = max(0, min(W - 1, x0)), max(1, min(W, x1))
    y0, y1 = max(0, min(H - 1, y0)), max(1, min(H, y1))
    return x0, max(x0 + 1, x1), y0, max(y0 + 1, y1)


def best_candidate(scores: list[dict[str, Any]]) -> int:
    """total が最大の候補の番号（同点は番号の小さい方）。"""
    return max(range(len(scores)), key=lambda i: (scores[i]["total"], -i))


def on_background(rgba: Image.Image) -> Image.Image:
    """透過の絵を緑の背景へ載せる（見比べ・動画の入力用）。"""
    base = Image.new("RGBA", rgba.size, BG + (255,))
    base.alpha_composite(rgba)
    return base.convert("RGB")
