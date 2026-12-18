"""意匠の目録（creative/mech-flow.json）と、肉付けの prompt の組み立て。

prompt の組み立ては `build_prompt` の 1 つだけ。系統・型を足すときは目録を書き足す
（proxy.PAR の形と対応させる。試験が系統・型の全組み合わせで両方が揃うことを確かめる）。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..config import REPOSITORY_ROOT
from .common import SYSTEMS, TYPES

CATALOG_PATH = REPOSITORY_ROOT / "creative/mech-flow.json"


class DesignError(ValueError):
    pass


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    try:
        value = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DesignError(f"mech-flow design catalog is unreadable: {exc}") from exc
    if value.get("schema_version") != "media-forge.mech-flow-designs@1":
        raise DesignError("mech-flow design catalog has an unknown schema_version")
    missing = [f"system:{s}" for s in SYSTEMS if s not in value.get("systems", {})]
    missing += [f"type:{t}" for t in TYPES if t not in value.get("types", {})]
    if missing:
        raise DesignError("mech-flow design catalog lacks " + ", ".join(missing))
    return value


def build_prompt(system: str, typ: str, extra: str = "") -> str:
    """休み姿勢の図形を、その系統・型のメカへ肉付けする文。extra は利用者の一言（末尾に足す）。"""
    data = catalog()
    if system not in data["systems"] or typ not in data["types"]:
        raise DesignError(f"unknown mech: {system}/{typ}")
    s = data["systems"][system]
    text = data["template"].format(
        style=s["style"], type=data["types"][typ]["text"], weapon=s["weapon"], silhouette=s["silhouette"],
        avoid=data["avoid"], background=data["background"])
    return f"{text} {extra.strip()}"[:8000] if extra.strip() else text[:8000]


def animate_intent(system: str, typ: str, action: str) -> str:
    """動画の生成の文（動きの手本は動画の入力で渡す。文は見た目と静止カメラの指定）。"""
    data = catalog()
    spec = data["animate"]
    if system not in data["systems"] or typ not in data["types"] or action not in spec["motions"]:
        raise DesignError(f"unknown mech motion: {system}/{typ}/{action}")
    return spec["template"].format(
        label=data["systems"][system]["label_en"], type_label=data["types"][typ]["label_en"],
        motion=spec["motions"][action], background=data["background"])[:8000]

