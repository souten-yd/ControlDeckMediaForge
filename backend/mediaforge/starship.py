"""艦船工廠（Starship Foundry）の純粋な部分: カタログ・指示文・艦隊の要求・取り付け位置の検証。

契約の正は docs/design-starship-foundry.md。決定論（同じ入力は同じ出力）で、GPU・モデル・ネットを使わない。
画面（/api/v1/starship/*）・agent（/addon/v1/agent/starship/*）・CLI が同じ関数を呼ぶ。
素材の保存・書き出しは starship_outputs.py（既存の sprite_outputs を使う）。
"""

from __future__ import annotations

import copy
import json
import math
import random
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .config import REPOSITORY_ROOT
from .domain import JobRequest

CATALOG_PATH = REPOSITORY_ROOT / "creative/starship.json"
CIVILIZATIONS_PATH = REPOSITORY_ROOT / "creative/civilizations.json"
CONCEPTS_PATH = REPOSITORY_ROOT / "creative/concepts.json"

ID = r"^[a-z][a-z0-9_]{0,31}$"
HEX = r"^#[0-9a-fA-F]{6}$"
EXTRA_MAX = 1500
MAX_CLASSES = 6
MAX_COUNT = 4
MAX_POINTS = 64
KINDS = ("turret", "missile", "engine", "light", "bridge", "hangar", "shield")
ARC_KINDS = ("turret", "missile")


class StarshipError(ValueError):
    """呼び出し側が直せる入力・カタログの誤り。`code` は HTTP の detail.code へそのまま出す。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


# ── カタログ ─────────────────────────────────────────────────────────────
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Label(_Strict):
    ja: str = Field(min_length=1, max_length=80)
    en: str = Field(min_length=1, max_length=80)


class Doctrine(_Strict):
    ja: str = Field(min_length=1, max_length=200)
    en: str = Field(min_length=1, max_length=200)


GROUPS = ("human", "future", "ancient", "alien")


class Faction(_Strict):
    id: str = Field(pattern=ID)
    group: Literal["human", "future", "ancient", "alien"]
    label: Label
    doctrine: Doctrine
    prompt: str = Field(min_length=20, max_length=1500)
    palette: list[Annotated[str, Field(pattern=HEX)]] = Field(min_length=2, max_length=8)
    emissive: str = Field(pattern=HEX)


class Civilization(_Strict):
    """メカと艦で共通の「文明の目録」の 1 項目（creative/civilizations.json）。艦は ship_prompt、メカ工房は mech_prompt を使う。"""

    id: str = Field(pattern=ID)
    group: Literal["human", "future", "ancient", "alien"]
    label: Label
    doctrine: Doctrine
    palette: list[Annotated[str, Field(pattern=HEX)]] = Field(min_length=2, max_length=8)
    emissive: str = Field(pattern=HEX)
    motifs: str = Field(min_length=20, max_length=600)
    ship_prompt: str = Field(min_length=20, max_length=1500)
    mech_prompt: str = Field(min_length=20, max_length=1500)
    projectile: str = Field(default="an invented electromagnetic accelerator", min_length=10, max_length=200)  # メカの「実弾」の言い換え（実在の銃器に似せない・文明の言葉）


class CivilizationList(_Strict):
    version: Literal[1]
    civilizations: list[Civilization] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def unique_ids(self) -> "CivilizationList":
        ids = [item.id for item in self.civilizations]
        if len(set(ids)) != len(ids):
            raise ValueError("civilizations ids must be unique")
        return self


DEFAULT_TYPE = "space_warship"


class ShipType(_Strict):
    """艦の種類（宇宙戦闘艦・着陸艦・地上戦艦・移動要塞など）。艦級（大きさの梯子）とは別の軸。
    既定（space_warship）の prompt は空で、指示文に何も足さない（既存の指示文を 1 文字も変えない）。"""

    id: str = Field(pattern=ID)
    label: Label
    doctrine: Doctrine
    prompt: str = Field(max_length=800)
    classes: list[Annotated[str, Field(pattern=ID)]] = Field(min_length=1, max_length=16)
    default_view: str = Field(pattern=ID)
    hardpoint_hints: dict[Literal["turret", "missile", "engine", "light", "bridge", "hangar", "shield"], Doctrine] = Field(default_factory=dict)

    @model_validator(mode="after")
    def prompt_rule(self) -> "ShipType":
        # 12/14 までは既定の種類だけ空だった。LoRA 比較で宇宙戦闘艦が海上の軍艦に寄ったため、既定にも「宇宙空間の艦」の断片を持たせた。
        if not self.prompt:
            raise ValueError("every type needs a prompt fragment")
        return self


class ShipClass(_Strict):
    id: str = Field(pattern=ID)
    label: Label
    prompt: str = Field(min_length=20, max_length=800)
    length_m: int = Field(ge=10, le=10000)
    hardpoints: dict[str, list[int]]

    @field_validator("hardpoints")
    @classmethod
    def ranges(cls, value: dict[str, list[int]]) -> dict[str, list[int]]:
        for kind, pair in value.items():
            if kind not in KINDS or len(pair) != 2 or not 0 <= pair[0] <= pair[1] <= MAX_POINTS:
                raise ValueError(f"hardpoints.{kind} must be [min, max] within 0..{MAX_POINTS}")
        return value


class View(_Strict):
    id: str = Field(pattern=ID)
    label: Label
    prompt: str = Field(min_length=20, max_length=600)
    width: int = Field(ge=256, le=2048, multiple_of=16)
    height: int = Field(ge=256, le=2048, multiple_of=16)


class Common(_Strict):
    prompt: str = Field(min_length=20, max_length=800)


class Catalog(_Strict):
    version: Literal[1]
    factions: list[Faction] = Field(min_length=1, max_length=32)
    types: list[ShipType] = Field(min_length=1, max_length=16)
    classes: list[ShipClass] = Field(min_length=1, max_length=16)
    views: list[View] = Field(min_length=1, max_length=8)
    common: Common

    @model_validator(mode="after")
    def unique_ids(self) -> "Catalog":
        for name in ("factions", "types", "classes", "views"):
            ids = [item.id for item in getattr(self, name)]
            if len(set(ids)) != len(ids):
                raise ValueError(f"{name} ids must be unique")
        if DEFAULT_TYPE not in [item.id for item in self.types]:
            raise ValueError("the default type is missing")
        class_ids = {item.id for item in self.classes}
        view_ids = {item.id for item in self.views}
        for item in self.types:
            if not set(item.classes) <= class_ids or item.default_view not in view_ids:
                raise ValueError(f"type {item.id} refers to an unknown class or view")
        return self


@lru_cache(maxsize=1)
def _civilization_list() -> CivilizationList:
    try:
        return CivilizationList.model_validate_json(CIVILIZATIONS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as exc:
        raise StarshipError("civilizations_invalid", str(exc)[:300]) from exc


def civilizations() -> list[dict[str, Any]]:
    """文明の目録（メカと艦で共通）。検証済みの写しを返す。mech_prompt はメカ工房が使う（艦工廠は使わない）。"""
    return copy.deepcopy([item.model_dump(mode="json") for item in _civilization_list().civilizations])


@lru_cache(maxsize=1)
def _catalog_model() -> Catalog:
    """starship.json の factions は目録の id の並び。中身（文・配色）は目録から作り、ここに重複を持たない。"""
    try:
        raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        by_id = {item.id: item for item in _civilization_list().civilizations}
        factions = []
        for faction_id in raw.get("factions", []):
            if not isinstance(faction_id, str) or faction_id not in by_id:
                raise StarshipError("starship_catalog_invalid", f"unknown civilization: {faction_id}")
            item = by_id[faction_id]
            factions.append({**item.model_dump(mode="json", exclude={"ship_prompt", "mech_prompt", "motifs", "projectile"}), "prompt": item.ship_prompt})
        return Catalog.model_validate({**raw, "factions": factions})
    except StarshipError:
        raise
    except (OSError, ValueError, ValidationError) as exc:
        raise StarshipError("starship_catalog_invalid", str(exc)[:300]) from exc


# ── SF 原画プリセット（旧 frontend/src/game2d-concept.tsx の originals・briefFor）────────────
STAGES = ("original", "profile", "contact", "pass")


@lru_cache(maxsize=1)
def _concepts() -> dict[str, Any]:
    try:
        data = json.loads(CONCEPTS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StarshipError("starship_concepts_invalid", str(exc)[:300]) from exc
    if data.get("version") != 1 or tuple(data.get("stages", ())) != STAGES:
        raise StarshipError("starship_concepts_invalid", "version or stages mismatch")
    for key, item in data["originals"].items():
        if item["gait"] not in data["poses"]:
            raise StarshipError("starship_concepts_invalid", f"{key}: unknown gait {item['gait']}")
    return data


def concept_brief(kind: str, stage: str, extra: str = "") -> str:
    """指示文。`[段の文, extra を trim したもの]` の空でないものを改行で結ぶ（旧 TS と同じ組み立て）。"""
    data = _concepts()
    if kind not in data["originals"]:
        raise StarshipError("unknown_concept", f"concept must be one of {sorted(data['originals'])}")
    if stage not in STAGES:
        raise StarshipError("unknown_stage", f"stage must be one of {list(STAGES)}")
    if not isinstance(extra, str) or len(extra) > EXTRA_MAX:
        raise StarshipError("invalid_starship_request", f"extra must be text of at most {EXTRA_MAX} characters")
    return "\n".join(part for part in (_concept_stage_text(kind, stage), extra.strip()) if part)


def _concept_stage_text(kind: str, stage: str) -> str:
    data = _concepts()
    item = data["originals"][kind]
    if stage == "original":
        return item["prompt"]
    pose = data["profile_pose"] if stage == "profile" else data["poses"][item["gait"]][stage]
    return " ".join(data["edit_template"]).format(subject=item["subject"], keep=item["keep"], pose=pose)


def concepts_catalog() -> dict[str, Any]:
    """画面へ配る SF 原画の表。段ごとの文は組み立て済み（追加の指定は concept_brief と同じく改行で足す）。"""
    data = _concepts()
    return {
        "stages": list(STAGES),
        "extra_join": "\n",
        "items": [
            {"id": key, "subject": item["subject"], "gait": item["gait"],
             "briefs": {stage: _concept_stage_text(key, stage) for stage in STAGES}}
            for key, item in data["originals"].items()
        ],
    }


# ── 公開関数 ─────────────────────────────────────────────────────────────
def catalog() -> dict[str, Any]:
    """§3 のカタログ（検証済みの写し。呼び出し側が書き換えても本体は変わらない）＋ SF 原画の表。"""
    value = _catalog_model().model_dump(mode="json")
    value["concepts"] = concepts_catalog()
    return copy.deepcopy(value)


class BriefRequest(_Strict):
    faction: str = Field(pattern=ID)
    type: str = Field(default=DEFAULT_TYPE, pattern=ID)
    ship_class: str = Field(pattern=ID)
    view: str = Field(pattern=ID)
    extra: str = Field(default="", max_length=EXTRA_MAX)


def _pick(items: list[Any], item_id: str, code: str) -> Any:
    for item in items:
        if item.id == item_id:
            return item
    raise StarshipError(code, f"{item_id!r} is not in the catalog: {[i.id for i in items]}")


def _validated(model: type[BaseModel], value: Any) -> Any:
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise StarshipError("invalid_starship_request", _first_error(exc)) from exc


def _first_error(exc: ValidationError) -> str:
    error = exc.errors()[0]
    return f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"[:300]


def _type_for(cat: Catalog, type_id: str, ship_class: str) -> ShipType:
    ship_type = _pick(cat.types, type_id, "unknown_ship_type")
    if ship_class not in ship_type.classes:
        raise StarshipError("ship_class_not_for_type", f"{ship_type.id} has no class {ship_class}")
    return ship_type


def _prompt(cat: Catalog, faction: Faction, ship_class: ShipClass, view: View, extra: str, ship_type: ShipType | None = None) -> str:
    parts = [
        f"Concept art of {faction.prompt}.",
        *([f"Vessel type: {ship_type.prompt}."] if ship_type and ship_type.prompt else []),
        f"Ship class: {ship_class.prompt}.",
        f"Camera: {view.prompt}.",
        cat.common.prompt + ("" if cat.common.prompt.endswith(".") else "."),
    ]
    if extra.strip():
        parts.append(f"Additional direction: {extra.strip()}")
    return " ".join(parts)


def fit_size(width: int, height: int, envelope: dict[str, Any] | None) -> tuple[int, int]:
    """生成の大きさをモデルの limits（max_width / max_height / max_pixels。無ければ max_side・multiple_of）へ収める。
    縦横比を保って縮めるだけ（広げない）で、16 などの倍数へ切り下げる。envelope が無ければそのまま（既存の応答を変えない）。"""
    if not envelope:
        return width, height
    multiple = int(envelope.get("multiple_of") or 16)
    side = int(envelope.get("max_side") or 0) or None
    max_w = int(envelope.get("max_width") or side or width)
    max_h = int(envelope.get("max_height") or side or height)
    max_px = int(envelope.get("max_pixels") or (side * side if side else width * height))
    scale = min(1.0, max_w / width, max_h / height, math.sqrt(max_px / (width * height)))
    w, h = max(multiple, int(width * scale) // multiple * multiple), max(multiple, int(height * scale) // multiple * multiple)
    while (w > max_w or h > max_h or w * h > max_px) and (w > multiple or h > multiple):
        if w >= h and w > multiple:
            w -= multiple
        else:
            h -= multiple
    return w, h


def brief(faction: str, ship_class: str, view: str, extra: str = "", type: str = DEFAULT_TYPE, envelope: dict[str, Any] | None = None) -> dict[str, Any]:
    """勢力・艦級・視点（・種類）から指示文と画像の大きさを組む（決定論）。種類を省くと space_warship。"""
    request = _validated(BriefRequest, {"faction": faction, "ship_class": ship_class, "view": view, "extra": extra, "type": type})
    cat = _catalog_model()
    f = _pick(cat.factions, request.faction, "unknown_faction")
    c = _pick(cat.classes, request.ship_class, "unknown_ship_class")
    v = _pick(cat.views, request.view, "unknown_view")
    t = _type_for(cat, request.type, c.id)
    width, height = fit_size(v.width, v.height, envelope)
    return {"prompt": _prompt(cat, f, c, v, request.extra, t), "width": width, "height": height}


class FleetRequest(_Strict):
    faction: str = Field(pattern=ID)
    type: str = Field(default=DEFAULT_TYPE, pattern=ID)
    classes: list[Annotated[str, Field(pattern=ID)]] = Field(min_length=1, max_length=MAX_CLASSES)
    view: str = Field(pattern=ID)
    count: int = Field(default=1, ge=1, le=MAX_COUNT)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1000)
    extra: str = Field(default="", max_length=EXTRA_MAX)
    model_id: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("classes")
    @classmethod
    def distinct(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("classes must not repeat")
        return value


@dataclass(frozen=True)
class FleetItem:
    ship_class: str
    index: int          # 艦級の中の通し番号（0 始まり）
    seed: int
    request: JobRequest


def fleet_requests(faction: str, classes: list[str], view: str, count: int = 1, seed: int | None = None,
                   extra: str = "", model_id: str | None = None, batch_id: str | None = None,
                   type: str = DEFAULT_TYPE, envelope: dict[str, Any] | None = None) -> list[FleetItem]:
    """勢力 1 つ × 艦級 n × 枚数 k の image.generate を並べる。seed は通し番号 i で seed+i（決定論）。

    model_id があれば model_policy="manual"、無ければ "auto"（公開 API はモデル名を必須にしない）。"""
    value = _validated(FleetRequest, {"faction": faction, "classes": classes, "view": view, "count": count,
                                      "seed": seed, "extra": extra, "model_id": model_id, "type": type})
    cat = _catalog_model()
    f = _pick(cat.factions, value.faction, "unknown_faction")
    v = _pick(cat.views, value.view, "unknown_view")
    width, height = fit_size(v.width, v.height, envelope)  # 目録の views はモデルの生成上限を超えうる（1344×768）。上限へ縦横比のまま収める
    # seed を省略すると呼ぶたびに別の絵になる（乱数）。使った seed は各 job に残り、応答にも出る（再現できる）。
    base_seed = value.seed if value.seed is not None else random.randrange(0, 2**31 - 1000)
    ships = [_pick(cat.classes, name, "unknown_ship_class") for name in value.classes]
    types = {ship.id: _type_for(cat, value.type, ship.id) for ship in ships}
    items: list[FleetItem] = []
    for ship in ships:
        text = _prompt(cat, f, ship, v, value.extra, types[ship.id])
        for index in range(value.count):
            item_seed = base_seed + len(items)
            policy: dict[str, Any] = ({"model_policy": "manual", "model_id": value.model_id}
                                      if value.model_id else {"model_policy": "auto"})
            request = JobRequest.model_validate({
                "operation": "image.generate", "intent": text, **policy,
                "constraints": {"width": width, "height": height, "seed": item_seed,
                                "asset_brief": {"role": "general"},
                                "starship": {"faction": f.id, "ship_class": ship.id, "view": v.id, "index": index,
                                             **({"type": value.type} if value.type != DEFAULT_TYPE else {}),
                                             **({"batch_id": batch_id} if batch_id else {})}},
            })
            items.append(FleetItem(ship.id, index, item_seed, request))
    return items


# ── 取り付け位置（hardpoints v1）──────────────────────────────────────────
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class Point(_Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    # "socket" はメカ工房の継ぎ手（設計書 design-mech-workshop §4）。艦の画面は出さないが、検証は同じ入れ物で行う（追加のみ）。
    kind: Literal["turret", "missile", "engine", "light", "bridge", "hangar", "shield", "socket"]
    x: Number
    y: Number
    angle: Number = 0
    size: Number = Field(default=16, ge=1, le=512)
    arc: Number | None = Field(default=None, ge=0, le=360)
    role: Literal["plug", "socket"] | None = None
    accepts: list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{0,63}$")]] | None = Field(default=None, min_length=1, max_length=16)
    layer: Literal["over", "under"] | None = None


class Hardpoints(_Strict):
    version: Literal[1]
    width: int = Field(ge=1, le=16384)
    height: int = Field(ge=1, le=16384)
    bow: list[Number] = Field(min_length=2, max_length=2)
    points: list[Point] = Field(max_length=MAX_POINTS)


def _num(value: float) -> int | float:
    value = round(float(value), 2)
    return int(value) if value == int(value) else value


def validate_hardpoints(doc: Any, width: int, height: int) -> dict[str, Any]:
    """§5 の取り付け位置を検証して正規化する（角度は四捨五入して 0〜359 の整数に畳み、arc の既定を補い、数は小数 2 桁）。

    座標は 0 ≤ x ≤ width-1・0 ≤ y ≤ height-1（画素の位置）。angle は 0〜359 の整数へ丸める。doc の width/height は渡された画像の大きさと一致していること。"""
    if not isinstance(doc, dict):
        raise StarshipError("invalid_hardpoints", "hardpoints must be an object")
    if not (isinstance(width, int) and isinstance(height, int) and not isinstance(width, bool)
            and not isinstance(height, bool) and width >= 1 and height >= 1):
        raise StarshipError("invalid_hardpoints", "width and height must be positive integers")
    try:
        value = Hardpoints.model_validate(doc)
    except ValidationError as exc:
        raise StarshipError("invalid_hardpoints", _first_error(exc)) from exc
    if (value.width, value.height) != (width, height):
        raise StarshipError("hardpoints_size_mismatch",
                            f"doc is {value.width}x{value.height} but the image is {width}x{height}")

    def inside(x: float, y: float) -> bool:
        return 0 <= x <= width - 1 and 0 <= y <= height - 1

    if not inside(*value.bow):
        raise StarshipError("hardpoint_out_of_image", "bow is outside the image")
    seen: set[str] = set()
    points: list[dict[str, Any]] = []
    plugs = 0
    for point in value.points:
        if point.id in seen:
            raise StarshipError("duplicate_hardpoint_id", point.id)
        seen.add(point.id)
        if not inside(point.x, point.y):
            raise StarshipError("hardpoint_out_of_image", f"{point.id} is outside the image")
        if point.arc is not None and point.kind not in ARC_KINDS and point.kind != "socket":
            raise StarshipError("invalid_hardpoints", f"arc is only for {' and '.join(ARC_KINDS)} and socket ({point.id})")
        if point.kind == "socket":
            if point.role is None:
                raise StarshipError("invalid_hardpoints", f"a socket needs role plug or socket ({point.id})")
            plugs += point.role == "plug"
            if plugs > 1:
                raise StarshipError("invalid_hardpoints", f"at most one plug per image ({point.id})")
        elif point.role is not None or point.accepts is not None or point.layer is not None:
            raise StarshipError("invalid_hardpoints", f"role, accepts and layer are only for kind socket ({point.id})")
        entry: dict[str, Any] = {
            "id": point.id, "kind": point.kind, "x": _num(point.x), "y": _num(point.y),
            "angle": int(math.floor(point.angle + 0.5)) % 360, "size": _num(point.size),
        }
        if point.kind in ARC_KINDS:
            entry["arc"] = _num(360 if point.arc is None else point.arc)
        if point.kind == "socket":
            entry["role"] = point.role
            if point.arc is not None:
                entry["arc"] = _num(point.arc)
            if point.accepts is not None:
                entry["accepts"] = list(point.accepts)
            if point.layer is not None:
                entry["layer"] = point.layer
        points.append(entry)
    return {"version": 1, "width": width, "height": height,
            "bow": [_num(value.bow[0]), _num(value.bow[1])], "points": points}


def hardpoints_json(doc: dict[str, Any]) -> bytes:
    """正規化した doc の保存形（キー順固定・UTF-8・末尾改行）。"""
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


# ── HTTP の入力（hardpoints の保存・書き出し）──────────────────────────────
ASSET_PATTERN = r"^asset_[0-9a-f]{32}$"


class HardpointsSaveRequest(_Strict):
    asset_id: str = Field(pattern=ASSET_PATTERN)
    doc: dict[str, Any]


class ExportItem(_Strict):
    asset_id: str = Field(pattern=ASSET_PATTERN)
    hardpoints: dict[str, Any] | None = None


class ExportRequest(_Strict):
    items: list[ExportItem] = Field(min_length=1, max_length=24)
    sizes: list[Annotated[int, Field(strict=True, ge=8, le=512)]] | None = Field(default=None, max_length=4)
    formats: list[Literal["png", "json", "sprite", "sheet"]] | None = Field(default=None, max_length=4)


def parse_request(model: type[BaseModel], value: Any) -> Any:
    """HTTP の入力を検証する。誤りは StarshipError(invalid_starship_request)。"""
    return _validated(model, value)
