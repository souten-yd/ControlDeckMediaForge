"""関節設定（Rig v1）の動きの式。正は frontend/src/game2d-rig.ts の pose()。

簡易図形の手本の動画を描くのに要る `pose` だけを持つ。旧メカ工房（#712 の mech_rig.py）には依存しない。
座標は px・角度はラジアン。
"""

from __future__ import annotations

import math
from typing import Any

from .common import CYCLE

Point = tuple[float, float]


def walks(action: str) -> bool:
    return action in ("walk", "walkAttack")


def attacks(action: str) -> bool:
    return action in ("attack", "walkAttack")


def _length(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _angle(a: Point, b: Point) -> float:
    return math.atan2(b[1] - a[1], b[0] - a[0])


def move(p: Point, a: Point, b: Point, turn: float) -> Point:
    """a を中心に turn 回して b へ置く。"""
    x, y = p[0] - a[0], p[1] - a[1]
    return (b[0] + x * math.cos(turn) - y * math.sin(turn), b[1] + y * math.cos(turn) + x * math.sin(turn))


def _smooth(t: float) -> float:
    return t * t * (3 - 2 * t)


def _sign(value: float) -> float:
    return (value > 0) - (value < 0)


def pose(rig: dict[str, Any], action: str, frame: int) -> dict[str, Any]:
    """1 コマの姿勢。frame は 0..CYCLE-1（周期）。"""
    legs_rig, arms_rig = rig["legs"], rig["arms"]
    cycle = (frame % CYCLE) / CYCLE
    frame = frame % CYCLE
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
        return move(p, origin, root, pitch)

    legs = []
    for j, leg in enumerate(legs_rig):
        t = (cycle + j / len(legs_rig)) % 1
        u = min(1, t * len(legs_rig))
        stride = rig["step"] * CYCLE
        dx = stride * (_smooth(u) - t - (1 - 1 / len(legs_rig)) / 2) if walking else 0
        lift = rig["lift"] * math.sin(math.pi * u) ** 2 if walking and u < 1 else 0
        foot = (leg["ankle"][0] + dx, leg["ankle"][1] - lift)
        hip = anchor(leg["hip"])
        a, b = _length(leg["hip"], leg["knee"]), _length(leg["knee"], leg["ankle"])
        d = max(0.001, _length(hip, foot))
        side = _sign(math.sin(_angle(leg["hip"], leg["knee"]) - _angle(leg["hip"], leg["ankle"]))) or 1
        bend = math.acos(max(-1, min(1, (a * a + d * d - b * b) / (2 * a * d))))
        theta = _angle(hip, foot) + side * bend
        knee = (hip[0] + a * math.cos(theta), hip[1] + a * math.sin(theta))
        legs.append({"hip": hip, "knee": knee, "foot": foot, "lift": lift,
                     "upper": theta - _angle(leg["hip"], leg["knee"]),
                     "lower": _angle(knee, foot) - _angle(leg["knee"], leg["ankle"])})
    arms = []
    for j, arm in enumerate(arms_rig):
        shoulder = anchor(arm["shoulder"])
        swing = (1 if j % 2 else -1) * (0.19 if walking else 0 if attack else 0.032) * math.sin(phase)
        upper = pitch + swing + direction * (prep * 0.42 - recoil * 0.27)
        elbow = move(arm["elbow"], arm["shoulder"], shoulder, upper)
        arms.append({"shoulder": shoulder, "elbow": elbow, "upper": upper,
                     "lower": upper + direction * (-prep * 0.35 + recoil * 0.65)})
    return {"root": root, "pitch": pitch, "legs": legs, "arms": arms, "eye": anchor(rig["eye"]),
            "power": min(1, prep * 0.71 + recoil)}
