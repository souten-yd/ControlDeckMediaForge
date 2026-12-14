"""メカ工房: 生成した節の絵を揃え、継ぎ手を絵の alpha から幾何だけで置く（LLM を使わない・Pillow のみ）。

- align: 手足・武器の節は、alpha の主軸（PCA）を縦（手足）・横（武器）へ回して向きを揃える（指示文で向きを頼んでも傾いて届くため）。
- place_points: 目録の継ぎ手（id と向き）はそのまま、位置だけを実画像の輪郭へ置き直す。目録の位置は見本の箱の絵に合わせた仮の値で、実画像には合わないため。
  目録の値は「自動で置けないとき（絵が空など）の既定」で、置けた値は部品の hardpoints に保存され、画面の手直しで変えられる。
  - 節（上腕など）: 主軸の上端の中央を plug、下端の中央を次の節の socket。端から太さの何割か内側。
  - 胴: 首は上端の中央・肩は上 2〜3 割の高さ・腰は下端（二脚は左右・四脚の胴長は前後に 2 組）・背中は左端など。
  - 頭: 下端の中央を plug。武器: 握り（下へ出っ張る部分）は検出せず、下端の左寄りを plug にする（画面で直せる）。
- ほかの点（光る点など）は目録の相対位置を輪郭へ写し、絵の外・透明な所なら最も近い不透明な画素へ寄せる。
"""

from __future__ import annotations

import math
from typing import Any

from PIL import Image

ALPHA_FLOOR = 8  # これ以下の不透明度は「何も描かれていない」とみなす
ANALYSIS_SIDE = 128  # 主軸を求める縮小画像の長辺
MIN_ELONGATION = 1.25  # 縦横比がこれ未満の塊は主軸が定まらない（丸い塊は回さない）
MIN_TURN = 2.0  # これ未満の傾きは回さない（補間で縁を荒らすだけ）
EDGE_NEAR = 0.26  # 目録の位置が箱の縁からこの割合以内なら、その縁の継ぎ手とみなす
#: 胴の継ぎ手は名前で縁を決める（四脚の胴長では前の腰の目録の位置が右の縁にも近く、位置だけでは決まらないため）。
TORSO_EDGE = {"neck": "top", "top": "top", "hip": "bottom", "hip_far": "bottom", "hip_rear": "bottom", "hip_rear_far": "bottom", "waist": "bottom",
              "back": "left", "tail": "left", "mount": "right"}


def trim(image: Image.Image) -> Image.Image | None:
    box = image.getchannel("A").point(lambda v: 255 if v > ALPHA_FLOOR else 0).getbbox()
    return image.crop(box) if box else None


def principal_axis(image: Image.Image) -> tuple[float, float]:
    """不透明な画素の主軸の向き（画像の座標で x 軸から時計回りの度・-90〜90）と細長さ（長軸 / 短軸）。"""
    alpha = image.getchannel("A")
    scale = min(1.0, ANALYSIS_SIDE / max(alpha.size))
    small = alpha.resize((max(1, round(alpha.width * scale)), max(1, round(alpha.height * scale))), Image.BILINEAR)
    width = small.width
    data = small.tobytes()
    n = sx = sy = 0.0
    for index, value in enumerate(data):
        if value > ALPHA_FLOOR:
            n += 1
            sx += index % width
            sy += index // width
    if n < 3:
        return 0.0, 1.0
    mx, my = sx / n, sy / n
    cxx = cyy = cxy = 0.0
    for index, value in enumerate(data):
        if value > ALPHA_FLOOR:
            dx, dy = index % width - mx, index // width - my
            cxx += dx * dx
            cyy += dy * dy
            cxy += dx * dy
    cxx, cyy, cxy = cxx / n, cyy / n, cxy / n
    angle = 0.5 * math.degrees(math.atan2(2 * cxy, cxx - cyy))
    mean, spread = (cxx + cyy) / 2, math.hypot((cxx - cyy) / 2, cxy)
    major, minor = mean + spread, max(mean - spread, 1e-6)
    return angle, math.sqrt(major / minor)


def align(image: Image.Image, orient: str | None) -> Image.Image:
    """主軸を縦（vertical）または横（horizontal）へ回して、透明な余白を詰める。細長くない・すでに揃っている絵はそのまま。"""
    if orient not in ("vertical", "horizontal"):
        return image
    angle, elongation = principal_axis(image)
    if elongation < MIN_ELONGATION:
        return image
    target = 90.0 if orient == "vertical" else 0.0
    turn = (target - angle + 90.0) % 180.0 - 90.0  # 主軸は向きを持たないので、回す量は最小（-90〜90）
    if abs(turn) < MIN_TURN:
        return image
    rotated = image.rotate(-turn, resample=Image.BICUBIC, expand=True, fillcolor=(0, 0, 0, 0))  # PIL は反時計回りが正
    return trim(rotated) or image


class _Shape:
    """継ぎ手を置くための alpha の見取り図（箱の大きさの絵 1 枚）。"""

    def __init__(self, image: Image.Image) -> None:
        self.w, self.h = image.size
        self.data = image.getchannel("A").tobytes()
        box = image.getchannel("A").point(lambda v: 255 if v > ALPHA_FLOOR else 0).getbbox()
        if box is None:
            raise ValueError("empty")
        self.x0, self.y0, self.x1, self.y1 = box[0], box[1], box[2] - 1, box[3] - 1
        self.bw, self.bh = self.x1 - self.x0 + 1, self.y1 - self.y0 + 1

    def on(self, x: int, y: int) -> bool:
        return 0 <= x < self.w and 0 <= y < self.h and self.data[y * self.w + x] > ALPHA_FLOOR

    def column(self, x: int, radius: int) -> tuple[int, int] | None:
        """x の近く（±radius 列）で不透明な行の範囲（上端, 下端）。"""
        low = high = None
        for cx in range(max(0, x - radius), min(self.w, x + radius + 1)):
            for y in range(self.y0, self.y1 + 1):
                if self.on(cx, y):
                    low = y if low is None else min(low, y)
                    break
            for y in range(self.y1, self.y0 - 1, -1):
                if self.on(cx, y):
                    high = y if high is None else max(high, y)
                    break
        return None if low is None else (low, high)

    def row(self, y: int, radius: int) -> tuple[int, int] | None:
        """y の近く（±radius 行）で不透明な列の範囲（左端, 右端）。"""
        low = high = None
        for cy in range(max(0, y - radius), min(self.h, y + radius + 1)):
            for x in range(self.x0, self.x1 + 1):
                if self.on(x, cy):
                    low = x if low is None else min(low, x)
                    break
            for x in range(self.x1, self.x0 - 1, -1):
                if self.on(x, cy):
                    high = x if high is None else max(high, x)
                    break
        return None if low is None else (low, high)

    def centroid_x(self, y0: int, y1: int) -> float | None:
        total = count = 0
        for y in range(max(0, y0), min(self.h, y1 + 1)):
            for x in range(self.x0, self.x1 + 1):
                if self.on(x, y):
                    total += x
                    count += 1
        return total / count if count else None

    def centroid_y(self, x0: int, x1: int) -> float | None:
        total = count = 0
        for x in range(max(0, x0), min(self.w, x1 + 1)):
            for y in range(self.y0, self.y1 + 1):
                if self.on(x, y):
                    total += y
                    count += 1
        return total / count if count else None

    def snap(self, x: float, y: float) -> tuple[int, int]:
        """絵の中の不透明な最も近い画素へ寄せる。"""
        px, py = min(self.w - 1, max(0, round(x))), min(self.h - 1, max(0, round(y)))
        if self.on(px, py):
            return px, py
        for radius in range(1, max(self.w, self.h)):
            best = None
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    if max(abs(dx), abs(dy)) != radius or not self.on(px + dx, py + dy):
                        continue
                    distance = dx * dx + dy * dy
                    if best is None or distance < best[0]:
                        best = (distance, px + dx, py + dy)
            if best:
                return best[1], best[2]
        return px, py


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _place(shape: _Shape, point: dict[str, Any], segment: dict[str, Any], part: dict[str, Any]) -> tuple[float, float]:
    """継ぎ手 1 つの新しい位置。point は目録の値（相対位置の手がかり）。"""
    seg_w, seg_h = segment["width"], segment["height"]
    fx, fy = _clamp(point["x"] / seg_w, 0, 1), _clamp(point["y"] / seg_h, 0, 1)
    x = shape.x0 + fx * (shape.bw - 1)
    y = shape.y0 + fy * (shape.bh - 1)
    pid, role, slot, variant = point["id"], point.get("role"), part["slot"], part.get("variant")
    is_socket = point.get("kind") == "socket"
    radius_x, radius_y = max(1, round(0.03 * shape.bw)), max(1, round(0.03 * shape.bh))

    if slot == "weapon":
        if is_socket and role == "plug":  # 握り: 下端の左寄り（近接は左端の中央）。握りの検出はせず、画面で直せる
            if variant == "melee":
                return shape.x0 + 0.12 * shape.bw, shape.centroid_y(shape.x0, shape.x0 + max(1, round(0.12 * shape.bw))) or y
            gx = shape.x0 + 0.22 * shape.bw
            column = shape.column(round(gx), radius_x)
            if column is None:
                return x, y
            thick = column[1] - column[0] + 1
            return gx, column[1] - 0.3 * thick
        # 銃口・レンズなど: 右端の中央
        right = shape.centroid_y(shape.x1 - max(1, round(0.06 * shape.bw)), shape.x1)
        return shape.x1 - 2, right if right is not None else y

    near = min((fx, "left"), (1 - fx, "right"), (fy, "top"), (1 - fy, "bottom"))
    edge = near[1] if near[0] <= EDGE_NEAR and is_socket else None
    if slot == "torso" and pid in TORSO_EDGE:
        edge = TORSO_EDGE[pid]
    vertical_limb = segment.get("orient") == "vertical"
    if slot == "head" and is_socket and role == "plug":
        edge, fx = "bottom", 0.5
        x = shape.x0 + 0.5 * (shape.bw - 1)
    elif slot == "torso" and pid == "neck" and variant != "long":
        edge = "top"
        x = shape.x0 + 0.5 * (shape.bw - 1)
    if slot == "torso" and pid.startswith("shoulder"):
        edge, y = None, shape.y0 + _clamp(fy, 0.2, 0.3) * (shape.bh - 1)  # 上 2〜3 割の高さ
    if edge in ("top", "bottom"):
        if vertical_limb:  # 手足の節は主軸が縦: 端の帯の重心を通る
            band = max(1, round(0.12 * shape.bh))
            cx = shape.centroid_x(shape.y0, shape.y0 + band) if edge == "top" else shape.centroid_x(shape.y1 - band, shape.y1)
            if cx is not None:
                x = cx
        column = shape.column(round(x), radius_x)
        if column is None:
            return shape.snap(x, y)
        span = shape.row(column[0] if edge == "top" else column[1], radius_y)
        thick = (span[1] - span[0] + 1) if span else shape.bw
        inset = _clamp(0.35 * thick, 2, 0.15 * shape.bh)
        return x, (column[0] + inset if edge == "top" else column[1] - inset)
    if edge in ("left", "right"):
        row = shape.row(round(y), radius_y)
        if row is None:
            return shape.snap(x, y)
        column = shape.column(row[0] if edge == "left" else row[1], radius_x)
        thick = (column[1] - column[0] + 1) if column else shape.bh
        inset = _clamp(0.35 * thick, 2, 0.15 * shape.bw)
        return (row[0] + inset if edge == "left" else row[1] - inset), y
    row = shape.row(round(y), radius_y)
    if row is not None:
        x = _clamp(x, row[0], row[1])
    return x, y


def place_points(image: Image.Image, segment: dict[str, Any], part: dict[str, Any]) -> list[dict[str, Any]]:
    """節 1 枚の継ぎ手を実画像の輪郭へ置き直す。segment・part は目録の節と部品の型。絵が空なら目録の値のまま返す。"""
    points = [dict(point) for point in segment["points"]]
    try:
        shape = _Shape(image)
    except ValueError:
        return points
    for point in points:
        x, y = _place(shape, point, segment, part)
        px, py = shape.snap(x, y)
        point["x"], point["y"] = _clamp(px, 0, shape.w - 1), _clamp(py, 0, shape.h - 1)
    return points
