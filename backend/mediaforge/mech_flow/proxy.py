"""簡易図形（箱・棒）の機体を手続きで描く（proxy）。純 Python と PIL だけ（core の venv に numpy は無い）。GPU なし。

評価（whole-first）の proxy.py と cool_common.py の古代文明の形を移した。系統 3 × 型 3 の機体を、
休み姿勢の絵・歩きなどの手本の動画のコマ・部位のラベル図として出す。同じ入力なら必ず同じ絵になる（乱数なし）。

- 系統（system）: far_future（超未来）/ clockwork（軍用重装）/ ancient（古代文明）
- 型（type）: biped（二脚）/ quad（四脚）/ reverse（逆関節）

far_future は輪郭に特徴を足す（背の浮遊する光輪・大きな肩の翼状の板）。肉付けの文（creative/mech-flow.json）の
silhouette と対応する。
"""

from __future__ import annotations

import math
from typing import Any

from PIL import Image, ImageDraw

from . import rig as rigmod
from .common import BG, FRAME_COUNT, GROUND, H, MARGIN, SYSTEMS, TYPES, W

Point = tuple[float, float]
Poly = list[Point]


# ── 図形 ────────────────────────────────────────────────────────────────
def _ellipse(c: Point, rx: float, ry: float, n: int = 40) -> Poly:
    return [(c[0] + rx * math.cos(2 * math.pi * i / n), c[1] + ry * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _box(c: Point, w: float, h: float) -> Poly:
    return [(c[0] - w / 2, c[1] - h / 2), (c[0] + w / 2, c[1] - h / 2), (c[0] + w / 2, c[1] + h / 2), (c[0] - w / 2, c[1] + h / 2)]


def _stadium(c: Point, w: float, h: float, n: int = 10) -> Poly:
    r = min(w, h) / 2
    pts: Poly = []
    if w >= h:
        for i in range(n + 1):
            a = -math.pi / 2 + math.pi * i / n
            pts.append((c[0] + w / 2 - r + r * math.cos(a), c[1] + r * math.sin(a)))
        for i in range(n + 1):
            a = math.pi / 2 + math.pi * i / n
            pts.append((c[0] - w / 2 + r + r * math.cos(a), c[1] + r * math.sin(a)))
    else:
        for i in range(n + 1):
            a = math.pi + math.pi * i / n
            pts.append((c[0] + r * math.cos(a), c[1] - h / 2 + r + r * math.sin(a)))
        for i in range(n + 1):
            a = math.pi * i / n
            pts.append((c[0] + r * math.cos(a), c[1] + h / 2 - r + r * math.sin(a)))
    return pts


def _cap(a: Point, b: Point, t: float, n: int = 6) -> Poly:
    """a-b を結ぶ太さ t の棒（両端が丸い）。"""
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    pts: Poly = []
    for i in range(n + 1):
        q = ang - math.pi / 2 + math.pi * i / n
        pts.append((b[0] + t / 2 * math.cos(q), b[1] + t / 2 * math.sin(q)))
    for i in range(n + 1):
        q = ang + math.pi / 2 + math.pi * i / n
        pts.append((a[0] + t / 2 * math.cos(q), a[1] + t / 2 * math.sin(q)))
    return pts


def _shape(kind: str, c: Point, w: float, h: float) -> Poly:
    return {"ellipse": lambda: _ellipse(c, w / 2, h / 2), "box": lambda: _box(c, w, h),
            "capsule": lambda: _stadium(c, w, h)}[kind]()


def _ik(hip: Point, ank: Point, a: float, b: float, bend: str) -> Point:
    """2 節の脚の膝の位置。bend は膝の向き（fwd=前・back=後ろ・up=上）。"""
    dx, dy = ank[0] - hip[0], ank[1] - hip[1]
    d = min(max(math.hypot(dx, dy), abs(a - b) + 1), a + b - 1)
    k = (a * a - b * b + d * d) / (2 * d)
    hh = math.sqrt(max(0, a * a - k * k))
    ux, uy = dx / math.hypot(dx, dy), dy / math.hypot(dx, dy)
    base = (hip[0] + ux * k, hip[1] + uy * k)
    c1 = (base[0] - uy * hh, base[1] + ux * hh)
    c2 = (base[0] + uy * hh, base[1] - ux * hh)
    pick = {"fwd": lambda p, q: p[0] > q[0], "back": lambda p, q: p[0] < q[0], "up": lambda p, q: p[1] < q[1]}[bend]
    return c1 if pick(c1, c2) else c2


# ── 系統ごとの形の決め方 ──────────────────────────────────────────────
_CLOCKWORK = dict(
    shape="box", thick=30, a=70, b=72, tw=150, th=132, head=("box", 70, 58), foot=(78, 26), weapon=64, arm_t=22, ua=56, fa=50,
    q_len=240, q_h=130, q_leg=(78, 84, 30), q_bend="fwd", q_hips=(-80, -30, 50, 100), q_spread=(-18, -14, 18, 14))

PAR: dict[str, dict[str, Any]] = {
    "far_future": dict(
        shape="capsule", thick=13, a=118, b=124, tw=78, th=170, head=("ellipse", 38, 36), foot=(46, 10), weapon=100, arm_t=13, ua=78, fa=70,
        q_len=270, q_h=62, q_leg=(150, 160, 11), q_bend="fwd", q_hips=(-90, -50, 50, 90), q_spread=(-30, -20, 30, 20),
        features=("halo", "wings"), rev_scale=0.78),
    # 軍用重装: 角張った箱の機体
    "clockwork": dict(_CLOCKWORK, features=()),
    # 古代文明: 角の立った威厳のある立ち姿（背が高い胴・広い肩・太い脚）
    "ancient": dict(
        _CLOCKWORK, shape="box", thick=26, a=84, b=86, tw=130, th=165, head=("box", 56, 50), foot=(70, 22), weapon=92, arm_t=20, ua=62, fa=56,
        q_len=270, q_h=110, q_leg=(100, 108, 26), q_hips=(-90, -35, 55, 105), q_spread=(-26, -20, 26, 20), features=()),
}


def _extras(system: str, torso: tuple[str, Point, float, float]) -> list[dict[str, Any]]:
    """輪郭に足す飾りの図形。胴と一緒に動く。layer は back=胴より奥・front=胴より手前。"""
    out: list[dict[str, Any]] = []
    _, c, w, h = torso
    top = c[1] - h / 2
    if "halo" in PAR[system]["features"]:
        # 背の浮遊する光輪: 背中から離れて浮く、縦長の薄い輪（塗りつぶしの楕円）
        out.append({"id": "body.halo", "layer": "back", "poly": _ellipse((c[0] - w * 0.62, c[1] - h * 0.18), 9, h * 0.62, 32)})
    if "wings" in PAR[system]["features"]:
        # 大きな肩の翼状の板: 肩から後ろ上へ大きく反る
        x, y = c[0], top
        ww = min(w, 170.0)  # 四脚の長い胴でも翼が伸びすぎない
        hh = max(h, 90.0)
        out.append({"id": "body.wing", "layer": "front", "poly": [
            (x + ww * 0.10, y + 8), (x - ww * 0.15, y - 6), (x - ww * 0.95, y - hh * 0.34), (x - ww * 0.62, y - hh * 0.04),
            (x - ww * 0.30, y + hh * 0.20), (x + ww * 0.02, y + hh * 0.20)]})
    return out


def make_spec(system: str, typ: str) -> dict[str, Any]:
    """系統と型から機体の形（各関節・各部位の位置）を決める。"""
    if system not in PAR or typ not in TYPES:
        raise ValueError(f"unknown mech: {system}/{typ}")
    p = PAR[system]
    cx = 384
    parts: dict[str, Any] = {"legs": [], "arms": [], "system": system, "type": typ}
    t = p["thick"]
    fw, fh = p["foot"]
    if typ in ("biped", "reverse"):
        th, tw = p["th"], p["tw"]
        a, b = p["a"], p["b"]
        if typ == "reverse":
            # 逆関節は脚を折って高く立つ。背の高い系統は脚を縮めて、頭と飾りが画面の上に出ないようにする。
            a, b = a * p.get("rev_scale", 1.0), b * p.get("rev_scale", 1.0)
        f_len = 0.55 * (a + b)
        if typ == "reverse":
            hip_y = GROUND - (a * math.cos(math.radians(50)) + b * math.cos(math.radians(30)) + f_len * math.cos(math.radians(25)))
        else:
            hip_y = GROUND - fh - (a + b) * 0.93
        cy = hip_y - th * 0.38
        parts["torso"] = (p["shape"], (cx, cy), tw, th)
        head_c = (cx + tw * 0.12, cy - th / 2 - p["head"][2] * 0.22)
        parts["head"] = (p["head"][0], head_c, p["head"][1], p["head"][2])
        for near, off in ((True, +30), (False, -34)):
            hip = (cx + (6 if near else -6), hip_y + (0 if near else 4))
            if typ == "reverse":
                knee = (hip[0] + a * math.sin(math.radians(50)), hip[1] + a * math.cos(math.radians(50)))
                ank = (knee[0] - b * math.sin(math.radians(30)) + (off * 0.5), knee[1] + b * math.cos(math.radians(30)))
                knee = (knee[0] + off * 0.25, knee[1])
                toe = (ank[0] + f_len * math.sin(math.radians(25)), ank[1] + f_len * math.cos(math.radians(25)))
                foot = [(ank[0] - 12, ank[1] - 6), (ank[0] + 12, ank[1] - 6), (toe[0] + 22, toe[1] - 2),
                        (toe[0] + 22, toe[1] + 6), (toe[0] - 14, toe[1] + 6), (ank[0] - 12, ank[1] + 10)]
            else:
                ank = (hip[0] + off, GROUND - fh / 2)
                knee = _ik(hip, ank, a, b, "fwd")
                foot = _box((ank[0] + fw * 0.2, ank[1]), fw, fh)
            parts["legs"].append(dict(hip=hip, knee=knee, ankle=ank, t=t, foot=foot, near=near, name="near" if near else "far"))
        sh_y = cy - th * 0.28
        for near, dx in ((True, 0), (False, -16)):
            sh = (cx + tw * 0.12 + dx, sh_y)
            el = (sh[0] - 8, sh[1] + p["ua"])
            hand = (el[0] + p["fa"], el[1] - 10)
            parts["arms"].append(dict(shoulder=sh, elbow=el, hand=hand, t=p["arm_t"] * (1 if near else 0.85),
                                      weapon=p["weapon"] if near else 0, near=near))
    else:  # quad
        length, body_h = p["q_len"], p["q_h"]
        a, b, lt = p["q_leg"]
        hipx, spr = p["q_hips"], p["q_spread"]
        belly = GROUND - (a + b) * 0.80
        cy = belly - body_h / 2 + 10
        parts["torso"] = (p["shape"], (cx, cy), length, body_h)
        hs = p["head"]
        parts["head"] = (hs[0], (cx + length / 2 + hs[1] * 0.05, cy - 4), hs[1] * 0.9, hs[2] * 0.9)
        order = [("hind", True, hipx[0], spr[0]), ("fore", True, hipx[2], spr[2]),
                 ("hind", False, hipx[1], spr[1]), ("fore", False, hipx[3], spr[3])]
        for role, near, hx, sp in order:
            hip = (cx + hx + (0 if near else 22), belly + (0 if near else 4))
            ank = (hip[0] + sp + (0 if near else 10), GROUND - 10)
            # 評価で選んだ形のまま: 古代文明は四脚の全脚が前に曲がる（q_bend）。他は後ろ脚だけ後ろへ。
            bend = p["q_bend"] if system == "ancient" else ("back" if role == "hind" else "fwd")
            knee = _ik(hip, ank, a, b, bend)
            parts["legs"].append(dict(hip=hip, knee=knee, ankle=ank, t=lt, foot=_box((ank[0] + 8, ank[1]), fw * 0.7 + 10, 18),
                                      near=near, name=f"{role}-{'near' if near else 'far'}"))
        for k in range(1 if system != "clockwork" else 2):
            sh = (cx + length * 0.2 - k * 30, cy - body_h / 2 + 6)
            el = (sh[0] + 14, sh[1] - p["ua"] * 0.5)
            hand = (el[0] + p["fa"], el[1] - 4)
            parts["arms"].append(dict(shoulder=sh, elbow=el, hand=hand, t=p["arm_t"],
                                      weapon=p["weapon"] * (1.1 if k == 0 else 0.8), near=(k == 0)))
    parts["extras"] = _extras(system, parts["torso"])
    return parts


def rig_of_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """spec から Rig v1 の関節設定を作る（pose に渡す。形の mask は手本の描画では使わない）。"""
    stub = "M0,0L2,0L2,2L0,2Z"
    legs = [dict(hip=list(leg["hip"]), knee=list(leg["knee"]), ankle=list(leg["ankle"]), behind=not leg["near"],
                 footPivot=list(leg["ankle"]), upper=stub, lower=stub, foot=stub) for leg in spec["legs"]]
    arms = [dict(shoulder=list(a["shoulder"]), elbow=list(a["elbow"]), behind=not a["near"], upper=stub, lower=stub)
            for a in spec["arms"]]
    cx = spec["torso"][1]
    first = spec["arms"][0]
    eye = (first["hand"][0] + first["weapon"], first["hand"][1])
    return dict(version=1, width=W, height=H, margin=MARGIN, origin=[cx[0], cx[1]], eye=list(eye), body=stub,
                step=5, lift=18, joint=3, legs=legs, arms=arms)


def rest_polys(spec: dict[str, Any]) -> dict[str, list[Poly]]:
    """部位ごとの休みの姿勢の多角形。"""
    out: dict[str, list[Poly]] = {"body": [_shape(*spec["torso"]), _shape(*spec["head"])]}
    for j, leg in enumerate(spec["legs"]):
        out[f"leg{j}.upper"] = [_cap(leg["hip"], leg["knee"], leg["t"])]
        out[f"leg{j}.lower"] = [_cap(leg["knee"], leg["ankle"], leg["t"] * 0.88)]
        out[f"leg{j}.foot"] = [leg["foot"]]
    for j, a in enumerate(spec["arms"]):
        out[f"arm{j}.upper"] = [_cap(a["shoulder"], a["elbow"], a["t"])]
        lower = [_cap(a["elbow"], a["hand"], a["t"] * 0.9)]
        if a["weapon"] > 0:
            wl, wt = a["weapon"], a["t"] * 1.25
            hx, hy = a["hand"]
            lower.append([(hx - 14, hy - wt / 2), (hx + wl, hy - wt / 2 + 2), (hx + wl, hy + wt / 2 - 2), (hx - 14, hy + wt / 2)])
        out[f"arm{j}.lower"] = lower
    for extra in spec["extras"]:
        out[extra["id"]] = [extra["poly"]]
    return out


def _turn(p: Point, src: Point, dst: Point, ang: float) -> Point:
    c, s = math.cos(ang), math.sin(ang)
    x, y = p[0] - src[0], p[1] - src[1]
    return (dst[0] + x * c - y * s, dst[1] + y * c + x * s)


def frame_polys(spec: dict[str, Any], rig: dict[str, Any], action: str, frame: int) -> tuple[list[tuple[str, list[Poly], bool]], dict[str, Any]]:
    """1 コマの部位の多角形（描く順）。[(部位 id, 多角形の列, 手前か)] と姿勢。

    描く順: 光輪 → 奥の脚・腕 → 胴 → 翼 → 手前の脚・腕。
    """
    p = rigmod.pose(rig, action, frame)
    rest = rest_polys(spec)
    org = rig["origin"]

    def body_tf(q: Point) -> Point:
        return rigmod.move(q, org, p["root"], p["pitch"])

    def leg_polys(j: int) -> list[tuple[str, list[Poly]]]:
        leg, v = spec["legs"][j], p["legs"][j]
        up = [[_turn(q, leg["hip"], v["hip"], v["upper"]) for q in poly] for poly in rest[f"leg{j}.upper"]]
        lo = [[_turn(q, leg["ankle"], v["foot"], v["lower"]) for q in poly] for poly in rest[f"leg{j}.lower"]]
        ft = [[(q[0] - leg["ankle"][0] + v["foot"][0], q[1] - leg["ankle"][1] + v["foot"][1]) for q in poly] for poly in rest[f"leg{j}.foot"]]
        return [(f"leg{j}.upper", up), (f"leg{j}.lower", lo), (f"leg{j}.foot", ft)]

    def arm_polys(j: int) -> list[tuple[str, list[Poly]]]:
        a, v = spec["arms"][j], p["arms"][j]
        up = [[_turn(q, a["shoulder"], v["shoulder"], v["upper"]) for q in poly] for poly in rest[f"arm{j}.upper"]]
        lo = [[_turn(q, a["elbow"], v["elbow"], v["lower"]) for q in poly] for poly in rest[f"arm{j}.lower"]]
        return [(f"arm{j}.lower", lo), (f"arm{j}.upper", up)]

    seq: list[tuple[str, list[Poly], bool]] = []
    for extra in spec["extras"]:
        if extra["layer"] == "back":
            seq.append((extra["id"], [[body_tf(q) for q in poly] for poly in rest[extra["id"]]], False))
    for behind in (True, False):
        if not behind:
            seq.append(("body", [[body_tf(q) for q in poly] for poly in rest["body"]], True))
            for extra in spec["extras"]:
                if extra["layer"] == "front":
                    seq.append((extra["id"], [[body_tf(q) for q in poly] for poly in rest[extra["id"]]], True))
        for j, leg in enumerate(spec["legs"]):
            if (not leg["near"]) == behind:
                seq += [(pid, polys, leg["near"]) for pid, polys in leg_polys(j)]
        for j, a in enumerate(spec["arms"]):
            if (not a["near"]) == behind:
                seq += [(pid, polys, a["near"]) for pid, polys in arm_polys(j)]
    return seq, p


def _shade(pid: str, near: bool) -> tuple[int, int, int]:
    if pid == "body":
        return (150, 150, 150)
    if pid == "body.halo":
        return (225, 225, 225)
    if pid == "body.wing":
        return (190, 190, 190)
    kind = pid.split(".")[1]
    v = {"upper": 185, "lower": 200, "foot": 120}[kind]
    if not near:
        v = int(v * 0.58)
    if pid.startswith("arm") and kind == "lower":
        v = 170 if near else 100
    return (v, v, v)


def render_proxy(spec: dict[str, Any], rig: dict[str, Any], action: str, frame: int) -> tuple[Image.Image, Image.Image, list[str]]:
    """(RGB 画像（緑の背景）, ラベル画像（L）, 部位名)。ラベルは見える部位の番号（0=背景）で、names[i-1] が名前。"""
    seq, _ = frame_polys(spec, rig, action, frame)
    ss = 2
    img = Image.new("RGB", (W * ss, H * ss), BG)
    lab = Image.new("L", (W * ss, H * ss), 0)
    d, dl = ImageDraw.Draw(img), ImageDraw.Draw(lab)
    names: list[str] = []
    for pid, polys, near in seq:
        if pid not in names:
            names.append(pid)
        col = _shade(pid, near)
        for poly in polys:
            pts = [(x * ss, y * ss) for x, y in poly]
            d.polygon(pts, fill=col, outline=tuple(int(c * 0.5) for c in col), width=2)
            dl.polygon(pts, fill=names.index(pid) + 1)
    img = img.resize((W, H), Image.LANCZOS)
    return img, lab.resize((W, H), Image.NEAREST), names


def weapon_box(spec: dict[str, Any]) -> list[int]:
    """休み姿勢の武器の棒の領域 [x0, x1, y0, y1]（手より先。採点で「武器が出ているか」を見る）。"""
    a = spec["arms"][0]
    x0, x1 = int(a["hand"][0] + 10), int(a["hand"][0] + a["weapon"] - 4)
    y = int(a["hand"][1])
    return [x0, x1, max(0, y - 4), y + 5]


def drive_frames(spec: dict[str, Any], action: str, count: int = FRAME_COUNT) -> list[Image.Image]:
    """手本の動画のコマ。歩きなどは 16 コマの周期を繰り返す。"""
    rig = rig_of_spec(spec)
    return [render_proxy(spec, rig, action, k % 16)[0] for k in range(count)]


def all_mechs() -> list[tuple[str, str]]:
    return [(s, t) for s in SYSTEMS for t in TYPES]
