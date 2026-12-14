"""関節設定（Rig v1）の動きと描画の Python 版。正は frontend/src/game2d-rig.ts の pose() と renderRig()。

メカ工房の書き出し（sheet）を backend で描くために移した。計算は TS と同じ式で、層ごとの絵（layers）を任意で受ける点も同じ。
描画は Pillow だけ（numpy を使わない）: 切り抜きの縁と回した絵は 4 倍で塗って縮めた被覆率・双一次補間で、Chrome の canvas と
画素単位では一致しない（試験は差の平均と大きな差の割合で測る）。座標は px・角度はラジアン（pose の中）。
"""

from __future__ import annotations

import math
import re
from typing import Any

from PIL import Image, ImageChops, ImageDraw

ACTIONS = ("idle", "walk", "attack", "walkAttack")
COUNT = 16
RELEASE = 8
SUPER = 4  # 縁をなめらかにする倍率

Point = tuple[float, float]


def walks(action: str) -> bool:
    return action in ("walk", "walkAttack")


def attacks(action: str) -> bool:
    return action in ("attack", "walkAttack")


def _length(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _angle(a: Point, b: Point) -> float:
    return math.atan2(b[1] - a[1], b[0] - a[0])


def _move(p: Point, a: Point, b: Point, turn: float) -> Point:
    x, y = p[0] - a[0], p[1] - a[1]
    return (b[0] + x * math.cos(turn) - y * math.sin(turn), b[1] + y * math.cos(turn) + x * math.sin(turn))


def _smooth(t: float) -> float:
    return t * t * (3 - 2 * t)


def _sign(value: float) -> float:
    return (value > 0) - (value < 0)


def pose(rig: dict[str, Any], action: str, frame: int) -> dict[str, Any]:
    """1 コマの姿勢（game2d-rig.ts の pose と同じ式）。"""
    legs_rig, arms_rig = rig["legs"], rig["arms"]
    cycle = frame / COUNT
    phase = cycle * 2 * math.pi
    walking = walks(action)
    attack = attacks(action)
    prep = _smooth(min(1, frame / 6)) * _smooth(min(1, max(0, (8 - frame) / 2))) if attack else 0
    recoil = (0.4 if frame == 7 else _smooth((15 - frame) / 7)) if attack and frame >= 7 else 0
    direction = _sign(rig["step"])
    scale = min(rig["width"], rig["height"]) / 512
    sway = 0 if action == "attack" else 0.016 * math.sin(phase)
    pitch = sway + direction * (prep * 0.12 - recoil * 0.076) * (0.75 if walking else 1)
    if walking:
        offset = 7 - 6 * math.cos(phase * len(legs_rig))
    elif attack:
        offset = prep * 32 - recoil * 3
    else:
        offset = 3 * math.sin(phase)
    origin = rig["origin"]
    base = (origin[0], origin[1] + offset * scale)
    root = (base[0] + scale * direction * (recoil * 28 - prep * 17) * (0.36 if walking else 1), base[1])

    def anchor(p: Point) -> Point:
        return _move(p, origin, root, pitch)

    targets = []
    for j, leg in enumerate(legs_rig):
        t = (cycle + j / len(legs_rig)) % 1
        u = min(1, t * len(legs_rig))
        stride = rig["step"] * COUNT
        dx = stride * (_smooth(u) - t - (1 - 1 / len(legs_rig)) / 2) if walking else 0
        lift = rig["lift"] * math.sin(math.pi * u) ** 2 if walking and u < 1 else 0
        foot = (leg["ankle"][0] + dx, leg["ankle"][1] - lift)
        targets.append((foot, lift, _length(leg["hip"], leg["knee"]), _length(leg["knee"], leg["ankle"])))

    # Keep the foot trajectory and game translation, and adjust only the torso height.
    if walking and targets:
        drop, limit = 0.0, 24 * scale
        for leg, (foot, _, a, b) in zip(legs_rig, targets):
            hip = anchor(leg["hip"])
            dy, dx = foot[1] - hip[1], abs(foot[0] - hip[0])
            if dy <= 0:
                limit = 0
                continue
            reach, inner = a + b, abs(a - b)
            limit = min(limit, dy - math.sqrt(max(0, inner * inner - dx * dx)))
            if dx < reach:
                drop = max(drop, dy - math.sqrt(reach * reach - dx * dx))
        root = (root[0], root[1] + max(0, min(drop, limit)))

    legs = []
    for leg, (foot, lift, a, b) in zip(legs_rig, targets):
        hip = anchor(leg["hip"])
        d = max(0.001, _length(hip, foot))
        side = _sign(math.sin(_angle(leg["hip"], leg["knee"]) - _angle(leg["hip"], leg["ankle"]))) or 1
        cosine = (a * a + d * d - b * b) / (2 * a * d)
        bend = math.acos(1 if cosine > 1 - 1e-12 else -1 if cosine < -1 + 1e-12 else cosine)
        theta = _angle(hip, foot) + side * bend
        knee = (hip[0] + a * math.cos(theta), hip[1] + a * math.sin(theta))
        legs.append({"hip": hip, "knee": knee, "foot": foot, "lift": lift,
                     "upper": theta - _angle(leg["hip"], leg["knee"]), "lower": _angle(knee, foot) - _angle(leg["knee"], leg["ankle"])})
    arms = []
    for j, arm in enumerate(arms_rig):
        shoulder = anchor(arm["shoulder"])
        swing = (1 if j % 2 else -1) * (0.19 if walking else 0 if attack else 0.032) * math.sin(phase)
        upper = pitch + swing + direction * (prep * 0.42 - recoil * 0.27)
        elbow = _move(arm["elbow"], arm["shoulder"], shoulder, upper)
        arms.append({"shoulder": shoulder, "elbow": elbow, "upper": upper, "lower": upper + direction * (-prep * 0.35 + recoil * 0.65)})
    return {"root": root, "pitch": pitch, "legs": legs, "arms": arms, "eye": anchor(rig["eye"]), "power": min(1, prep * 0.71 + recoil)}


# ── 検証（parseRig と同じ決まり）──────────────────────────────────────────
_MASK = re.compile(r"^M[MLQCHVZ0-9.,\s-]+Z$")


def _mask_ok(text: Any) -> bool:
    if not isinstance(text, str) or len(text) > 4096 or not _MASK.match(text):
        return False
    for part in text.split("M")[1:]:
        tokens = re.findall(r"[MLQCHVZ]|-?\d+(?:\.\d+)?", part)
        if not tokens or "".join(tokens) != re.sub(r"[,\s]", "", part):
            return False
        i = 0

        def coords(n: int) -> bool:
            nonlocal i
            for _ in range(n):
                if i >= len(tokens):
                    return False
                try:
                    value = float(tokens[i])
                except ValueError:
                    return False
                i += 1
                if abs(value) > 2048:
                    return False
            return True

        if not coords(2):
            return False
        edges = 0
        done = False
        while i < len(tokens):
            op = tokens[i]
            i += 1
            if op == "Z":
                done = i == len(tokens) and edges >= 2
                break
            size = {"L": 2, "Q": 4, "C": 6, "H": 1, "V": 1}.get(op, 0)
            if not size or not coords(size):
                return False
            edges += 1
        if not done:
            return False
    return True


def parse_rig(rig: Any, width: int, height: int) -> bool:
    """Rig v1 として読めるか（game2d-rig.ts の parseRig と同じ決まり。例外でなく真偽を返す）。"""
    try:
        def point(p: Any) -> bool:
            return (isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in p)
                    and 0 <= p[0] < width and 0 <= p[1] < height)

        if not (rig["version"] == 1 and rig["width"] == width and rig["height"] == height and isinstance(rig["margin"], int)
                and rig["margin"] >= 0 and max(width, height) + 2 * rig["margin"] <= 1024):
            return False
        if not (point(rig["origin"]) and point(rig["eye"]) and _mask_ok(rig["body"])):
            return False
        if not (isinstance(rig["step"], int) and 1 <= abs(rig["step"]) <= 64 and isinstance(rig["lift"], int) and 0 < rig["lift"] <= height / 3
                and isinstance(rig["joint"], int) and 1 <= rig["joint"] <= 80):
            return False
        if len(rig["legs"]) not in (2, 4) or len(rig["arms"]) > 4:
            return False
        for leg in rig["legs"]:
            if not (point(leg["hip"]) and point(leg["knee"]) and point(leg["ankle"]) and _length(leg["hip"], leg["knee"]) >= 2
                    and _length(leg["knee"], leg["ankle"]) >= 2 and _mask_ok(leg["upper"]) and _mask_ok(leg["lower"]) and _mask_ok(leg["foot"])
                    and (leg.get("footPivot") is None or point(leg["footPivot"])) and isinstance(leg["behind"], bool)):
                return False
        for arm in rig["arms"]:
            if not (point(arm["shoulder"]) and point(arm["elbow"]) and _length(arm["shoulder"], arm["elbow"]) >= 2
                    and _mask_ok(arm["upper"]) and _mask_ok(arm["lower"]) and isinstance(arm["behind"], bool)):
                return False
        return True
    except (KeyError, TypeError):
        return False


# ── 描画 ─────────────────────────────────────────────────────────────────
def _subpaths(mask: str) -> list[list[Point]]:
    """マスクのパス（M L H V Z。Q・C は端点を結ぶ）を、閉じた折れ線の列にする。"""
    out: list[list[Point]] = []
    for part in mask.split("M")[1:]:
        tokens = re.findall(r"[LQCHVZ]|-?\d+(?:\.\d+)?", part)
        # 先頭の 2 つが開始点
        numbers: list[float] = []
        while tokens and tokens[0] not in "LQCHVZ":
            numbers.append(float(tokens.pop(0)))
        current = (numbers[0], numbers[1])
        points = [current]
        i = 0
        while i < len(tokens):
            op = tokens[i]
            i += 1
            if op == "Z":
                break
            size = {"L": 2, "Q": 4, "C": 6, "H": 1, "V": 1}[op]
            values = [float(v) for v in tokens[i:i + size]]
            i += size
            if op == "H":
                current = (values[0], current[1])
            elif op == "V":
                current = (current[0], values[0])
            else:
                current = (values[-2], values[-1])
            points.append(current)
        out.append(points)
    return out


class _Paths:
    def __init__(self) -> None:
        self._cache: dict[str, list[list[Point]]] = {}

    def get(self, mask: str) -> list[list[Point]]:
        if mask not in self._cache:
            self._cache[mask] = _subpaths(mask)
        return self._cache[mask]


def _coverage(size: tuple[int, int], polygons: list[list[Point]]) -> Image.Image:
    """evenodd で塗った被覆率（0〜255）。サブパスごとに塗って排他的論理和（穴は抜ける）。"""
    w, h = size
    big = Image.new("L", (w * SUPER, h * SUPER), 0)
    for polygon in polygons:
        layer = Image.new("L", big.size, 0)
        ImageDraw.Draw(layer).polygon([(x * SUPER, y * SUPER) for x, y in polygon], fill=255)
        big = ImageChops.difference(big, layer)  # 0 / 255 どうしの差 = 排他的論理和
    return big.resize((w, h), Image.BOX)


def _draw_masked(canvas: Image.Image, paths: _Paths, image: Image.Image, mask: str, source: Point, to: Point, turn: float, offset: Point) -> None:
    """canvas.translate(to) → rotate(turn) → translate(-source) の座標で image を mask の中だけ描く（renderRig の draw）。"""
    cos, sin = math.cos(turn), math.sin(turn)
    ox, oy = offset[0] + to[0], offset[1] + to[1]

    def forward(x: float, y: float) -> Point:
        x, y = x - source[0], y - source[1]
        return (ox + x * cos - y * sin, oy + x * sin + y * cos)

    polygons = [[forward(x, y) for x, y in polygon] for polygon in paths.get(mask)]
    # 描く範囲だけに絞る（セル全体を毎回塗らない）
    xs = [p[0] for polygon in polygons for p in polygon]
    ys = [p[1] for polygon in polygons for p in polygon]
    if not xs:
        return
    x0, y0 = max(0, math.floor(min(xs)) - 1), max(0, math.floor(min(ys)) - 1)
    x1, y1 = min(canvas.width, math.ceil(max(xs)) + 1), min(canvas.height, math.ceil(max(ys)) + 1)
    if x1 <= x0 or y1 <= y0:
        return
    region = (x1 - x0, y1 - y0)
    cover = _coverage(region, [[(x - x0, y - y0) for x, y in polygon] for polygon in polygons])
    # 出力 → 入力の逆写像（画素の中心で合わせる）
    # 入力 = R(-turn)·(出力 - (ox, oy)) + source
    a, b = cos, sin
    c, d = -sin, cos
    e = source[0] - (a * ox + b * oy) + a * x0 + b * y0
    f = source[1] - (c * ox + d * oy) + c * x0 + d * y0
    moved = image.convert("RGBa").transform(region, Image.AFFINE, (a, b, e, c, d, f), resample=Image.BILINEAR).convert("RGBA")
    alpha = ImageChops.multiply(moved.getchannel("A"), cover)
    moved.putalpha(alpha)
    canvas.alpha_composite(moved, (x0, y0))


def _stroke(canvas: Image.Image, a: Point, b: Point, width: float, color: tuple[int, int, int]) -> None:
    """丸い端の線（renderRig の link）。"""
    pad = width / 2 + 2
    x0, y0 = max(0, math.floor(min(a[0], b[0]) - pad)), max(0, math.floor(min(a[1], b[1]) - pad))
    x1, y1 = min(canvas.width, math.ceil(max(a[0], b[0]) + pad)), min(canvas.height, math.ceil(max(a[1], b[1]) + pad))
    if x1 <= x0 or y1 <= y0:
        return
    w, h = x1 - x0, y1 - y0
    big = Image.new("L", (w * SUPER, h * SUPER), 0)
    draw = ImageDraw.Draw(big)
    pa, pb = ((a[0] - x0) * SUPER, (a[1] - y0) * SUPER), ((b[0] - x0) * SUPER, (b[1] - y0) * SUPER)
    radius = width / 2 * SUPER
    draw.line([pa, pb], fill=255, width=max(1, round(width * SUPER)))
    for px, py in (pa, pb):
        draw.ellipse([px - radius, py - radius, px + radius, py + radius], fill=255)
    cover = big.resize((w, h), Image.BOX)
    layer = Image.new("RGBA", (w, h), color + (255,))
    layer.putalpha(cover)
    canvas.alpha_composite(layer, (x0, y0))


def _glow(canvas: Image.Image, rig: dict[str, Any], eye: Point, power: float, offset: Point) -> None:
    """攻撃の発光（放射状の勾配・加算）。"""
    radius = 4 * rig["joint"]
    size = max(2, math.ceil(radius * 2))
    t = Image.radial_gradient("L").resize((size, size), Image.BICUBIC)  # 中心 0・距離 d で d·√2（半径で 255/√2）
    stops = [(0.0, (255, 255, 255, 1.0)), (0.17, (255, 163, 49, 0xAB / 255)), (1.0, (255, 84, 0, 0.0))]

    def color(position: float) -> tuple[float, float, float, float]:
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            if position <= p1:
                k = (position - p0) / (p1 - p0)
                return tuple(c0[i] + (c1[i] - c0[i]) * k for i in range(4))  # type: ignore[return-value]
        return (255, 84, 0, 0.0)

    luts = [[0] * 256 for _ in range(4)]
    for level in range(256):
        r, g, b, a = color(level / (255 / math.sqrt(2)))  # radial_gradient は端（半径）で 255/√2
        for channel, value in enumerate((r * a * power, g * a * power, b * a * power, 255 * a * power)):
            luts[channel][level] = max(0, min(255, round(value)))
    channels = [t.point(luts[i]) for i in range(4)]
    # 勾配は premultiplied の値（被覆・power 込み）を各チャンネルに持つ。fillRect(0, 0, width, height) の中だけを、加算（lighter）で足す
    glow = Image.merge("RGBa", channels)
    layer = Image.new("RGBa", canvas.size, (0, 0, 0, 0))
    cx, cy = round(offset[0] + eye[0] - size / 2), round(offset[1] + eye[1] - size / 2)
    layer.paste(glow, (cx, cy))
    box = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(box).rectangle([offset[0], offset[1], offset[0] + rig["width"] - 1, offset[1] + rig["height"] - 1], fill=255)
    layer = Image.composite(layer, Image.new("RGBa", canvas.size, (0, 0, 0, 0)), box)
    lit = ImageChops.add(canvas.convert("RGBa"), layer).convert("RGBA")
    canvas.paste(lit)


def render_rig(source: Image.Image | None, rig: dict[str, Any], action: str, layers: dict[str, Any] | None = None) -> tuple[Image.Image, int, int]:
    """16 コマ（4 列）のシートを描く。`layers` は renderRig の RigLayerImages（body・legs[i].upper/lower/foot・arms[i].upper/lower の PIL 画像）。
    層を渡さなかったものは `source`（全部を重ねた絵）から切り抜く。戻り値は (シート, コマの幅, コマの高さ)。"""
    margin = rig["margin"]
    w, h = rig["width"] + margin * 2, rig["height"] + margin * 2
    sheet = Image.new("RGBA", (w * 4, h * 4), (0, 0, 0, 0))
    paths = _Paths()
    layers = layers or {}
    blank = source if source is not None else Image.new("RGBA", (rig["width"], rig["height"]), (0, 0, 0, 0))

    def layer_of(*keys: Any) -> Image.Image:
        node: Any = layers
        for key in keys:
            if node is None:
                return blank
            try:
                node = node[key]
            except (KeyError, IndexError, TypeError):
                return blank
        return node if isinstance(node, Image.Image) else blank

    offset = (float(margin), float(margin))
    for i in range(COUNT):
        p = pose(rig, action, i)
        cell = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        for behind in (True, False):
            if not behind:
                _draw_masked(cell, paths, layer_of("body"), rig["body"], rig["origin"], p["root"], p["pitch"], offset)
            for j, leg in enumerate(rig["legs"]):
                if leg["behind"] != behind:
                    continue
                v = p["legs"][j]
                _link(cell, rig, v["hip"], v["hip"], offset)
                _link(cell, rig, v["knee"], _move(leg["knee"], leg["ankle"], v["foot"], v["lower"]), offset)
                _draw_masked(cell, paths, layer_of("legs", j, "foot"), leg["foot"], leg.get("footPivot") or leg["ankle"], v["foot"], 0, offset)
                _draw_masked(cell, paths, layer_of("legs", j, "lower"), leg["lower"], leg["ankle"], v["foot"], v["lower"], offset)
                _draw_masked(cell, paths, layer_of("legs", j, "upper"), leg["upper"], leg["hip"], v["hip"], v["upper"], offset)
            for j, arm in enumerate(rig["arms"]):
                if arm["behind"] != behind:
                    continue
                v = p["arms"][j]
                _link(cell, rig, v["shoulder"], v["elbow"], offset)
                _draw_masked(cell, paths, layer_of("arms", j, "lower"), arm["lower"], arm["elbow"], v["elbow"], v["lower"], offset)
                _draw_masked(cell, paths, layer_of("arms", j, "upper"), arm["upper"], arm["shoulder"], v["shoulder"], v["upper"], offset)
        if p["power"]:
            _glow(cell, rig, p["eye"], p["power"], offset)
        sheet.paste(cell, (i % 4 * w, i // 4 * h))
    return sheet, w, h


def _link(canvas: Image.Image, rig: dict[str, Any], a: Point, b: Point, offset: Point) -> None:
    shifted_a, shifted_b = (a[0] + offset[0], a[1] + offset[1]), (b[0] + offset[0], b[1] + offset[1])
    for factor, color in zip((1.5, 0.87, 0.48), ((0x17, 0x15, 0x18), (0x50, 0x47, 0x40), (0x25, 0x25, 0x28))):
        _stroke(canvas, shifted_a, shifted_b, rig["joint"] * factor, color)
