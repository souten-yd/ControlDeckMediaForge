"""メカ工房（Mech Workshop）の純粋な部分: 部品の目録・指示文・設計図の検証・組み立て・関節設定（Rig v1）への書き出し・動きの目安。

契約の正は docs/design-mech-workshop.md。計算の正は frontend/src/mech-logic.ts で、この文書の assemble / to_rig / motion_report は
その移植（決定論・GPU もモデルもネットも使わない）。TS で作った結果を fixture にして試験で突き合わせる（tests/fixtures/mech/）。
画面（/api/v1/mech/*）・agent（/addon/v1/agent/mech/*）・RPC（mech.*）・CLI が同じ関数を呼ぶ。
素材の保存・書き出しは mech_outputs.py（既存の sprite_outputs.publish を使う）。名前の付け方は艦船工廠（starship.py）にそろえる。
"""

from __future__ import annotations

import copy
import json
import math
import random
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import mech_rig, starship
from .config import REPOSITORY_ROOT
from .domain import JobRequest
from .starship import Doctrine, Label, StarshipError

CATALOG_PATH = REPOSITORY_ROOT / "creative/parts.json"
ID = r"^[a-z][a-z0-9_]{0,63}$"
PART_ID = r"^[A-Za-z0-9_-]{1,64}$"
EXTRA_MAX = 1500
MAX_ITEMS = 12
MAX_COUNT = 3
#: 部品 1 個を生成する画像の大きさ（既存の size envelope の内。生成後に節ごとの大きさへ揃える）。
GENERATION_SIZE = (768, 768)
#: 節の向き（orient）ごとの生成の大きさ。縦長の手足は縦長の絵へ、横長の武器は横長の絵へ頼む（上限はモデルの limits で縮める・fit_generation）。
ORIENT_SIZE = {"vertical": (576, 1024), "horizontal": (1024, 576)}
FAR_SHADE = 0.62


class MechError(ValueError):
    """呼び出し側が直せる入力・目録の誤り。`code` は HTTP の detail.code へそのまま出す。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


# ── 数値（TS の Math.round と同じ丸め）────────────────────────────────────
def _round_half_up(value: float) -> int:
    return math.floor(value + 0.5)


def r2(value: float) -> float:
    return _round_half_up(value * 100) / 100


def clamp(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def normal_angle(angle: float) -> int:
    value = _round_half_up(angle if isinstance(angle, (int, float)) and math.isfinite(angle) else 0)
    return ((value % 360) + 360) % 360


# ── 目録（creative/parts.json）────────────────────────────────────────────
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Variant(_Strict):
    id: str = Field(pattern=ID)
    label: Label


class Slot(_Strict):
    id: str = Field(pattern=ID)
    label: Label
    group: Literal["frame", "weapon", "special"]
    variants: list[Variant] | None = None


class Family(_Strict):
    id: str = Field(pattern=ID)
    label: Label
    doctrine: Doctrine
    prompt: str = Field(min_length=3, max_length=400)


class Default(_Strict):
    on: bool
    family: str = Field(pattern=ID)


class Mount(_Strict):
    id: str = Field(pattern=ID)
    slot: str = Field(pattern=ID)
    z: int | float
    variant: str | None = Field(default=None, pattern=ID)
    parent: str | None = Field(default=None, pattern=ID)
    socket: str | None = Field(default=None, pattern=ID)
    mirror: str | None = Field(default=None, pattern=ID)
    behind: bool | None = None
    required: bool | None = None
    default: Default | None = None


class Canvas(_Strict):
    width: int = Field(ge=64, le=1024)
    height: int = Field(ge=64, le=1024)
    margin: int = Field(ge=0, le=512)


class Root(_Strict):
    mount: str = Field(pattern=ID)
    socket: str = Field(pattern=ID)
    at: list[int | float] = Field(min_length=2, max_length=2)


class Motion(_Strict):
    step: int = Field(ge=1, le=64)
    lift: int = Field(ge=1, le=512)
    joint: int = Field(ge=1, le=80)


class Frame(_Strict):
    id: str = Field(pattern=ID)
    label: Label
    doctrine: Doctrine
    prompt: str = Field(min_length=3, max_length=400)
    gait: Literal["legs", "chassis"]
    canvas: Canvas
    scale: int | float = Field(gt=0, le=4)
    root: Root
    origin: list[str]
    legs: list[str]
    arms: list[str]
    motion: Motion
    mounts: list[Mount] = Field(min_length=1, max_length=32)


class Lora(_Strict):
    id: str = Field(min_length=1, max_length=200)
    strength: float = Field(ge=0, le=2)


class Recipe(_Strict):
    id: str = Field(pattern=ID)
    label: Label
    base: str = Field(min_length=1, max_length=200)
    loras: list[Lora] = Field(max_length=2)
    template: Literal["single", "sheet", "reference"]
    license: str = Field(min_length=1, max_length=40)
    trial: bool


class RecipeRow(_Strict):
    slot: str
    family: str
    recipe: str = Field(pattern=ID)


class TemplateSegment(_Strict):
    id: str = Field(pattern=ID)
    width: int = Field(ge=8, le=1024)
    height: int = Field(ge=8, le=1024)
    attach: str | None = None
    points: list[dict[str, Any]] = Field(max_length=64)
    prompt: str | None = Field(default=None, min_length=10, max_length=900)  # 節 1 枚を別に生成するときの指示（無ければ部品の prompt）
    orient: Literal["vertical", "horizontal"] | None = None  # 生成後に主軸をこの向きへ回して揃える（手足の節は縦・武器は横）


class PartTemplate(_Strict):
    id: str = Field(pattern=ID)
    slot: str = Field(pattern=ID)
    variant: str | None = Field(default=None, pattern=ID)
    family: str = Field(pattern=ID)
    label: Label
    prompt: str = Field(min_length=10, max_length=600)
    translucent: Literal[True] | None = None  # 発光・半透明の部品。背景を色で抜くと縁が荒れるので、Klein Alpha の経路の候補（印だけ・今は使わない）
    segments: list[TemplateSegment] = Field(min_length=1, max_length=4)


class Templates(_Strict):
    single: str = Field(max_length=1200)
    sheet: str = Field(max_length=1200)
    reference: str = Field(max_length=1200)


class Common(_Strict):
    prompt: str = Field(min_length=20, max_length=800)


class Catalog(_Strict):
    version: Literal[1]
    slots: list[Slot] = Field(min_length=1, max_length=32)
    families: list[Family] = Field(min_length=1, max_length=16)
    frames: list[Frame] = Field(min_length=1, max_length=16)
    recipes: list[Recipe] = Field(min_length=1, max_length=16)
    recipe_table: list[RecipeRow] = Field(min_length=1, max_length=64)
    templates: Templates
    common: Common
    parts: list[PartTemplate] = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def consistent(self) -> "Catalog":
        for name in ("slots", "families", "frames", "recipes", "parts"):
            ids = [item.id for item in getattr(self, name)]
            if len(set(ids)) != len(ids):
                raise ValueError(f"{name} ids must be unique")
        slots = {slot.id: slot for slot in self.slots}
        families = {family.id for family in self.families}
        recipes = {recipe.id: recipe for recipe in self.recipes}
        for row in self.recipe_table:
            if row.recipe not in recipes or (row.slot != "*" and row.slot not in slots) or (row.family != "*" and row.family not in families):
                raise ValueError(f"recipe_table row refers to an unknown id: {row}")
        if not any(row.slot == "*" and row.family == "*" for row in self.recipe_table):
            raise ValueError("recipe_table needs a * / * row")
        for recipe in self.recipes:
            if "{part}" not in getattr(self.templates, recipe.template):
                raise ValueError(f"template {recipe.template} must contain {{part}}")
        by_template = {part.id: part for part in self.parts}
        for part in self.parts:
            slot = slots.get(part.slot)
            if slot is None or part.family not in families:
                raise ValueError(f"part {part.id} refers to an unknown slot or family")
            if part.variant is not None and part.variant not in {v.id for v in slot.variants or []}:
                raise ValueError(f"part {part.id} has a variant its slot does not list")
            for index, segment in enumerate(part.segments):
                doc = segment_doc({"id": segment.id, "width": segment.width, "height": segment.height, "points": segment.points})
                try:
                    clean = validate_segment_doc(doc)
                except MechError as exc:
                    raise ValueError(f"part {part.id}.{segment.id}: {exc}") from exc
                plugs = [p for p in clean["points"] if p["kind"] == "socket" and p.get("role") == "plug"]
                if part.slot != "torso" and index == 0 and not plugs:
                    raise ValueError(f"part {part.id} has no plug on its first segment")
                if index > 0:
                    if not plugs:
                        raise ValueError(f"part {part.id}.{segment.id} has no plug")
                    if not any(p["id"] == segment.attach and p.get("role") == "socket"
                               for before in part.segments[:index] for p in before.points if p.get("kind") == "socket"):
                        raise ValueError(f"part {part.id}.{segment.id} attaches to a socket that does not exist")
        for frame in self.frames:
            mounts = {mount.id: mount for mount in frame.mounts}
            if len(mounts) != len(frame.mounts) or frame.root.mount not in mounts:
                raise ValueError(f"frame {frame.id}: mounts must be unique and contain the root")
            for mount in frame.mounts:
                if mount.slot not in slots or (mount.mirror and mount.mirror not in mounts) or (mount.parent and mount.parent not in mounts):
                    raise ValueError(f"frame {frame.id}.{mount.id} refers to an unknown id")
                if mount.default and mount.default.family not in families:
                    raise ValueError(f"frame {frame.id}.{mount.id} default family is unknown")
                if mount.parent:
                    parent = mounts[mount.parent]
                    for template in self.parts:
                        if template.slot == parent.slot and (parent.slot not in STRUCTURAL or not parent.variant or template.variant == parent.variant):
                            if not any(p.get("id") == mount.socket and p.get("role") == "socket" for seg in template.segments for p in seg.points):
                                raise ValueError(f"frame {frame.id}.{mount.id}: {template.id} has no socket {mount.socket}")
            for ref in (*frame.legs, *frame.arms):
                if ref not in mounts:
                    raise ValueError(f"frame {frame.id}: unknown limb mount {ref}")
        if not by_template:
            raise ValueError("no parts")
        return self


STRUCTURAL = frozenset({"torso", "leg"})


@lru_cache(maxsize=1)
def _catalog_model() -> Catalog:
    try:
        return Catalog.model_validate_json(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError) as exc:
        raise MechError("mech_catalog_invalid", str(exc)[:300]) from exc


@lru_cache(maxsize=1)
def _catalog_dict() -> dict[str, Any]:
    return _catalog_model().model_dump(mode="json", exclude_none=True)


def raw_catalog() -> dict[str, Any]:
    """検証済みの目録（parts.json の中身）の写し。計算（assemble など）はこの辞書を使う。"""
    _catalog_model()
    return copy.deepcopy(_catalog_dict())


def civilizations() -> list[dict[str, Any]]:
    """画面へ配る文明の一覧（id・group・label・doctrine・palette・emissive）。文の中身（motifs・mech_prompt）は brief が使う。"""
    try:
        items = starship.civilizations()
    except StarshipError as exc:
        raise MechError("mech_catalog_invalid", str(exc)) from exc
    return [{key: item[key] for key in ("id", "group", "label", "doctrine", "palette", "emissive")} for item in items]


def catalog() -> dict[str, Any]:
    """§7 の目録: parts.json の中身 ＋ civilizations。"""
    return {**raw_catalog(), "civilizations": civilizations()}


def _civilization(civilization_id: str) -> dict[str, Any]:
    for item in starship.civilizations():
        if item["id"] == civilization_id:
            return item
    raise MechError("unknown_civilization", f"{civilization_id!r} is not in the civilization catalog")


def _template(cat: dict[str, Any], template_id: str) -> dict[str, Any]:
    for item in cat["parts"]:
        if item["id"] == template_id:
            return item
    raise MechError("unknown_part_template", f"{template_id!r} is not in the part catalog")


def _frame(cat: dict[str, Any], frame_id: str) -> dict[str, Any]:
    for item in cat["frames"]:
        if item["id"] == frame_id:
            return item
    raise MechError("unknown_frame", f"{frame_id!r} is not a frame: {[f['id'] for f in cat['frames']]}")


# ── 目録の取り出し（mech-logic.ts と同じ）─────────────────────────────────
def templates_for(cat: dict[str, Any], mount: dict[str, Any]) -> list[dict[str, Any]]:
    """型が決める枠（胴と脚）は、型の variant だけを出す。ほかの枠は variant を利用者が選ぶ。"""
    return [part for part in cat["parts"] if part["slot"] == mount["slot"]
            and (mount["slot"] not in STRUCTURAL or not mount.get("variant") or part.get("variant") == mount["variant"])]


def default_template(cat: dict[str, Any], mount: dict[str, Any]) -> str:
    items = templates_for(cat, mount)
    same = [part for part in items if part.get("variant") == mount["variant"]] if mount.get("variant") else items
    pool = same or items
    default_family = (mount.get("default") or {}).get("family")
    pick = next((p for p in pool if p["family"] == default_family), None) or next((p for p in pool if p["family"] == "standard"), None) or (pool[0] if pool else None)
    return pick["id"] if pick else ""


def own_mounts(frame: dict[str, Any]) -> list[dict[str, Any]]:
    return [mount for mount in frame["mounts"] if not mount.get("mirror")]


def recipe_for(cat: dict[str, Any], slot: str, family: str) -> str:
    """生成の組: 枠と系統がともに合う行 → 枠 → 系統 → "*"（設計書 §3）。"""
    table = cat.get("recipe_table") or []

    def find(s: str, f: str) -> str | None:
        return next((row["recipe"] for row in table if row["slot"] == s and row["family"] == f), None)

    return find(slot, family) or find(slot, "*") or find("*", family) or find("*", "*") or "default"


def segment_doc(segment: dict[str, Any]) -> dict[str, Any]:
    """目録の節（または同じ形の辞書）から、継ぎ手の入れ物（hardpoints v1）を作る。"""
    width, height = segment["width"], segment["height"]
    return {"version": 1, "width": width, "height": height, "bow": [width - 1, _round_half_up(height / 2)],
            "points": [dict(point) for point in segment["points"]]}


def empty_blueprint(civilization: str, frame: dict[str, Any]) -> dict[str, Any]:
    return {"version": 1, "civilization": civilization, "frame": frame["id"],
            "mounts": {mount["id"]: {"part": None} for mount in own_mounts(frame)}, "motion": dict(frame["motion"])}


def template_record(template: dict[str, Any], civilization: str, part_id: str, asset: Any = None) -> dict[str, Any]:
    """作りたての部品の記録（継ぎ手は目録の初期値）。画面の templateRecord と同じ形。"""
    pick = asset or (lambda segment: f"{part_id}-{segment}")
    record: dict[str, Any] = {"part_id": part_id, "template": template["id"], "civilization": civilization, "slot": template["slot"]}
    if template.get("variant"):
        record["variant"] = template["variant"]
    record.update(family=template["family"], state="ready", segments=[
        {"id": s["id"], "asset_id": pick(s["id"]), **({"attach": s["attach"]} if s.get("attach") else {}), "hardpoints": segment_doc(s)}
        for s in template["segments"]])
    return record


# ── 継ぎ手（部品の絵 1 枚分）──────────────────────────────────────────────
def plug_of(doc: dict[str, Any]) -> dict[str, Any] | None:
    return next((p for p in doc["points"] if p.get("kind") == "socket" and p.get("role") == "plug"), None)


def socket_of(doc: dict[str, Any], point_id: str) -> dict[str, Any] | None:
    return next((p for p in doc["points"] if p.get("kind") == "socket" and p.get("role") == "socket" and p.get("id") == point_id), None)


def validate_segment_doc(doc: Any) -> dict[str, Any]:
    """部品の絵 1 枚の継ぎ手を検証して正規化する（hardpoints v1 ＋ socket。座標は絵の中・plug は 1 つまで）。誤りは MechError(invalid_hardpoints)。"""
    if not isinstance(doc, dict) or not isinstance(doc.get("width"), int) or not isinstance(doc.get("height"), int) or isinstance(doc.get("width"), bool):
        raise MechError("invalid_hardpoints", "a segment document needs integer width and height")
    try:
        return starship.validate_hardpoints(doc, doc["width"], doc["height"])
    except StarshipError as exc:
        raise MechError("invalid_hardpoints", f"{exc.code}: {exc}"[:300]) from exc


# ── 指示文 ────────────────────────────────────────────────────────────────
class BriefRequest(_Strict):
    civilization: str = Field(pattern=ID)
    template: str = Field(pattern=ID)
    extra: str = Field(default="", max_length=EXTRA_MAX)


def _validated(model: type[BaseModel], value: Any) -> Any:
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        error = exc.errors()[0]
        raise MechError("invalid_mech_request", f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"[:300]) from exc


def parse_request(model: type[BaseModel], value: Any) -> Any:
    """HTTP の入力を検証する。誤りは MechError(invalid_mech_request)。"""
    return _validated(model, value)


def _prompt(cat: dict[str, Any], civilization: dict[str, Any], template: dict[str, Any], extra: str, segment: dict[str, Any] | None = None) -> tuple[str, str]:
    """(部品の指示文, 生成の組の id)。文明の motifs を使う（mech_prompt は機体全体の文で、部品の文には入れない）。
    segment を渡すと、その節 1 枚だけを描く指示（節の prompt）になる。{projectile} は文明ごとの架空の射出機構の言葉。"""
    recipe_id = recipe_for(cat, template["slot"], template["family"])
    recipe = next(item for item in cat["recipes"] if item["id"] == recipe_id)
    family = next(item for item in cat["families"] if item["id"] == template["family"])
    text = cat["templates"][recipe["template"]]
    part = ((segment or {}).get("prompt") or template["prompt"]).replace("{projectile}", civilization.get("projectile") or "an invented electromagnetic accelerator")
    for key, value in (("{motifs}", civilization["motifs"]), ("{part}", part), ("{family}", family["prompt"]), ("{common}", cat["common"]["prompt"])):
        text = text.replace(key, value)
    if not text.endswith("."):
        text += "."
    if extra.strip():
        text += f" Additional direction: {extra.strip()}"
    return text, recipe_id


def fit_generation(width: int, height: int, envelope: dict[str, Any] | None) -> tuple[int, int]:
    """生成の大きさをモデルの limits（max_width / max_height / max_pixels・無ければ max_side）へ収める。縦横比は保ち、決め打ちの数字は使わない。"""
    return starship.fit_size(width, height, envelope)


def segment_size(segment: dict[str, Any], envelope: dict[str, Any] | None = None) -> tuple[int, int]:
    width, height = ORIENT_SIZE.get(segment.get("orient") or "", GENERATION_SIZE)
    return fit_generation(width, height, envelope)


def brief(civilization: str, template: str, extra: str = "", envelope: dict[str, Any] | None = None) -> dict[str, Any]:
    """文明と部品の型から、部品の指示文・生成の大きさ・生成の組を組む（決定論）。mech_prompt は機体全体の参照画用に別に返す。
    segments は節ごとの指示と大きさ（節は別々に生成する。1 節の部品は部品の指示と同じ）。"""
    request = _validated(BriefRequest, {"civilization": civilization, "template": template, "extra": extra})
    cat = _catalog_dict()
    civ = _civilization(request.civilization)
    part = _template(cat, request.template)
    prompt, recipe = _prompt(cat, civ, part, request.extra)
    segments = []
    for segment in part["segments"]:
        text, _ = _prompt(cat, civ, part, request.extra, segment)
        width, height = segment_size(segment, envelope)
        segments.append({"id": segment["id"], "prompt": text, "width": width, "height": height})
    return {"prompt": prompt, "width": GENERATION_SIZE[0], "height": GENERATION_SIZE[1], "recipe": recipe, "mech_prompt": civ["mech_prompt"], "segments": segments}


# ── 部品の生成の要求 ──────────────────────────────────────────────────────
class PartItem(_Strict):
    template: str = Field(pattern=ID)
    count: int = Field(default=1, ge=1, le=MAX_COUNT)


class PartsRequest(_Strict):
    civilization: str = Field(pattern=ID)
    items: list[PartItem] = Field(min_length=1, max_length=MAX_ITEMS)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1000)
    extra: str = Field(default="", max_length=EXTRA_MAX)
    model_id: str | None = Field(default=None, min_length=1, max_length=200)


@dataclass(frozen=True)
class SegmentJob:
    segment: str
    request: JobRequest


@dataclass(frozen=True)
class PartJob:
    """部品 1 個 = 節の数だけの image.generate の job（手足は節ごとに別々に作る）。"""
    part_id: str
    template: str
    index: int
    seed: int
    jobs: list[SegmentJob]


def _recipe_base(cat: dict[str, Any], recipe_id: str) -> str | None:
    return next(item for item in cat["recipes"] if item["id"] == recipe_id).get("base") or None


def default_model_id() -> str | None:
    """生成の組が使う土台のモデル（呼び手が決めないとき）。大きさの上限を引くのに使う。"""
    return _recipe_base(_catalog_dict(), recipe_for(_catalog_dict(), "*", "*"))


def new_part_id() -> str:
    return f"part_{random.SystemRandom().getrandbits(128):032x}"


def part_requests(civilization: str, items: list[dict[str, Any]], seed: int | None = None, extra: str = "",
                  model_id: str | None = None, batch_id: str | None = None, envelope: dict[str, Any] | None = None) -> list[PartJob]:
    """部品 1 個 = 節ごとの image.generate の job（1 節の部品は 1 件）。seed は部品の通し番号 i で seed+i、節 k は seed+i+1000k（決定論）。
    背景は単色で頼み、抜くのは既存の後処理（alpha_intent required）。大きさは節の向きで決め、envelope（モデルの limits）に収める。"""
    value = _validated(PartsRequest, {"civilization": civilization, "items": items, "seed": seed, "extra": extra, "model_id": model_id})
    cat = _catalog_dict()
    civ = _civilization(value.civilization)
    base_seed = value.seed if value.seed is not None else random.randrange(0, 2**31 - 1000)
    parts: list[PartJob] = []
    for item in value.items:
        template = _template(cat, item.template)
        for index in range(item.count):
            part_id = new_part_id()
            item_seed = base_seed + len(parts)
            jobs: list[SegmentJob] = []
            for position, segment in enumerate(template["segments"]):
                text, recipe = _prompt(cat, civ, template, value.extra, segment)
                # model_id を呼び手が決めないときは recipe の base を使う。記録するだけで
                # 別のモデルが選ばれると、台帳の「Klein 4B」と実物が食い違う。未導入なら
                # manual routing が model_unavailable で止まる（黙って別モデルへ落とさない）。
                model = value.model_id or _recipe_base(cat, recipe)
                policy: dict[str, Any] = ({"model_policy": "manual", "model_id": model} if model else {"model_policy": "auto"})
                width, height = segment_size(segment, envelope)
                request = JobRequest.model_validate({
                    "operation": "image.generate", "intent": text, **policy,
                    "constraints": {"width": width, "height": height, "seed": item_seed + 1000 * position,
                                    "asset_brief": {"role": "general", "alpha_intent": "required"},
                                    "mech": {"civilization": civ["id"], "template": template["id"], "slot": template["slot"], "family": template["family"],
                                             "recipe": recipe, "part_id": part_id, "index": index, "segment": segment["id"], "segment_index": position,
                                             **({"variant": template["variant"]} if template.get("variant") else {}),
                                             **({"batch_id": batch_id} if batch_id else {})}},
                })
                jobs.append(SegmentJob(segment["id"], request))
            parts.append(PartJob(part_id, template["id"], index, item_seed, jobs))
    return parts


# ── 設計図 ────────────────────────────────────────────────────────────────
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class BlueprintMount(_Strict):
    part: str | None = Field(pattern=PART_ID)
    angle: Number | None = Field(default=None, ge=-360, le=360)
    scale: Number | None = Field(default=None, gt=0, le=4)
    behind: bool | None = None
    z: Number | None = Field(default=None, ge=-1000, le=1000)


class BlueprintMotion(_Strict):
    step: int = Field(ge=1, le=64)
    lift: int = Field(ge=1, le=512)
    joint: int = Field(ge=1, le=80)


class BlueprintModel(_Strict):
    version: Literal[1]
    id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    name: str = Field(default="", max_length=80)
    civilization: str = Field(pattern=ID)
    frame: str = Field(pattern=ID)
    mounts: dict[str, BlueprintMount]
    motion: BlueprintMotion


def validate_blueprint(value: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """設計図を検証して正規化する。(正規化した設計図, 型) を返す。型に無い取り付け口・写しの取り付け口は受けない。
    型の取り付け口のうち書かれていないものは `{part: null}` で補う。誤りは MechError(invalid_blueprint / unknown_civilization / unknown_frame)。"""
    try:
        model = BlueprintModel.model_validate(value)
    except ValidationError as exc:
        error = exc.errors()[0]
        raise MechError("invalid_blueprint", f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"[:300]) from exc
    cat = _catalog_dict()
    _civilization(model.civilization)
    frame = _frame(cat, model.frame)
    own = {mount["id"]: mount for mount in own_mounts(frame)}
    unknown = [key for key in model.mounts if key not in own]
    if unknown:
        raise MechError("invalid_blueprint", f"mounts {unknown} are not mounts of the frame {frame['id']} (mirrors follow their source): {sorted(own)}")
    mounts: dict[str, Any] = {}
    for mount_id in own:
        item = model.mounts.get(mount_id)
        mounts[mount_id] = {"part": None} if item is None else item.model_dump(mode="json", exclude_none=True)
        # An empty mount still needs its required part key in exported blueprints.
        mounts[mount_id].setdefault("part", None)
    out: dict[str, Any] = {"version": 1, "id": model.id, "name": model.name, "civilization": model.civilization, "frame": frame["id"],
                           "mounts": mounts, "motion": model.motion.model_dump(mode="json")}
    if out["id"] is None:
        del out["id"]
    return out, frame


# ── 組み立て（mech-logic.ts の assemble の移植）─────────────────────────────
def matrix(anchor: tuple[float, float], rotation: float, scale: float, pivot: tuple[float, float]) -> list[float]:
    """pivot（部品の絵の中の点）を anchor（canvas）へ置き、そこを中心に回して縮める行列 [a, b, c, d, e, f]。"""
    rad = math.radians(rotation)
    a, b = scale * math.cos(rad), scale * math.sin(rad)
    return [a, b, -b, a, anchor[0] - (a * pivot[0] - b * pivot[1]), anchor[1] - (b * pivot[0] + a * pivot[1])]


def apply(m: list[float], x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _chain(segments: list[dict[str, Any]], anchor: tuple[float, float], rotation: float, scale: float, root_pivot: tuple[float, float]) -> list[dict[str, Any]] | None:
    out: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        if index == 0:
            out.append({"segment": segment, "matrix": matrix(anchor, rotation, scale, root_pivot), "rotation": rotation})
            continue
        plug = plug_of(segment["hardpoints"])
        parent, socket = -1, None
        at = index - 1
        while at >= 0 and socket is None:
            socket = socket_of(segments[at]["hardpoints"], segment.get("attach") or "")
            if socket is not None:
                parent = at
            at -= 1
        if plug is None or socket is None:
            return None
        point = apply(out[parent]["matrix"], socket["x"], socket["y"])
        turn = out[parent]["rotation"] + socket["angle"] - plug["angle"]
        out.append({"segment": segment, "matrix": matrix(point, turn, scale, (plug["x"], plug["y"])), "rotation": turn,
                    "joint": {"socket": socket, "plug": plug, "parent": parent, "at": point}})
    return out


def bounds(items: list[dict[str, Any]]) -> tuple[float, float, float, float]:
    x0 = y0 = math.inf
    x1 = y1 = -math.inf
    for item in items:
        for x, y in ((0, 0), (item["width"], 0), (item["width"], item["height"]), (0, item["height"])):
            px, py = apply(item["matrix"], x, y)
            x0, y0, x1, y1 = min(x0, px), min(y0, py), max(x1, px), max(y1, py)
    return (x0, y0, x1, y1)


def assemble(blueprint: dict[str, Any], frame: dict[str, Any], parts: dict[str, dict[str, Any] | None]) -> dict[str, Any]:
    """設計図と部品の継ぎ手から、組んだ姿（placed・joints・lights・problems・ground）を出す。"""
    placed: list[dict[str, Any]] = []
    joints: list[dict[str, Any]] = []
    problems: list[dict[str, str]] = []
    done: dict[str, list[dict[str, Any]]] = {}
    skipped: set[str] = set()
    pending = list(frame["mounts"])
    limbs = {**{mid: "leg" for mid in frame["legs"]}, **{mid: "arm" for mid in frame["arms"]}}
    mount_ids = {m["id"] for m in frame["mounts"]}

    def fail(mount: dict[str, Any], code: str) -> None:
        problems.append({"code": code, "mount": mount["id"]})
        skipped.add(mount["id"])

    guard = 0
    while pending and guard < 200:
        guard += 1
        mount = pending.pop(0)
        if mount.get("parent") and mount["parent"] not in done:
            if mount["parent"] in skipped or mount["parent"] not in mount_ids:
                skipped.add(mount["id"])
            else:
                pending.append(mount)
            continue
        chosen = blueprint["mounts"].get(mount.get("mirror") or mount["id"])
        record = parts.get(chosen["part"]) if chosen and chosen.get("part") else None
        if not chosen or not chosen.get("part"):
            if mount.get("required"):
                fail(mount, "missing")
            else:
                skipped.add(mount["id"])
            continue
        if not record or record.get("state") != "ready" or not record.get("segments"):
            fail(mount, "not_ready")
            continue
        scale = chosen.get("scale", frame["scale"])
        offset = chosen.get("angle", 0)
        behind = bool(mount.get("behind")) if mount.get("mirror") else bool(chosen["behind"] if "behind" in chosen else mount.get("behind"))
        link = None
        if not mount.get("parent"):
            at = socket_of(record["segments"][0]["hardpoints"], frame["root"]["socket"])
            if at is None:
                fail(mount, "no_socket")
                continue
            anchor, rotation, pivot = tuple(frame["root"]["at"]), offset, (at["x"], at["y"])
        else:
            host = done[mount["parent"]]
            parent_record = parts[host[0]["part"]]
            socket = parent = None
            for item in host:
                socket = socket_of(parent_record["segments"][item["index"]]["hardpoints"], mount.get("socket") or "")
                if socket is not None:
                    parent = item
                    break
            plug = plug_of(record["segments"][0]["hardpoints"])
            if socket is None or parent is None:
                fail(mount, "no_socket")
                continue
            if plug is None:
                fail(mount, "no_plug")
                continue
            if socket.get("accepts") and record["slot"] not in socket["accepts"]:
                problems.append({"code": "rejected", "mount": mount["id"]})
            anchor = apply(parent["matrix"], socket["x"], socket["y"])
            rotation = parent["rotation"] + socket["angle"] - plug["angle"] + offset
            pivot = (plug["x"], plug["y"])
            link = {"parent": parent, "socket": socket, "plug": plug}
        links = _chain(record["segments"], anchor, rotation, scale, pivot)
        if links is None:
            fail(mount, "no_plug")
            continue
        limb = limbs.get(mount["id"])
        carried = link["parent"]["layer"] if link and "mount" in link["parent"]["layer"] else None
        z = chosen.get("z", mount["z"])
        items = []
        for index, item in enumerate(links):
            if limb:
                layer = {"kind": limb, "mount": mount["id"], "index": index}
            elif carried:
                layer = dict(carried)
            else:
                layer = {"kind": "chassis" if frame["gait"] == "chassis" and mount["slot"] == "leg" else "body"}
            items.append({
                "key": f"{mount['id']}.{item['segment']['id']}", "mount": mount["id"], "segment": item["segment"]["id"], "index": index,
                "part": record["part_id"], "asset_id": item["segment"]["asset_id"], "width": item["segment"]["hardpoints"]["width"],
                "height": item["segment"]["hardpoints"]["height"], "matrix": item["matrix"], "rotation": item["rotation"], "scale": scale,
                "behind": link["parent"]["behind"] if carried else behind,
                "shade": FAR_SHADE if mount.get("mirror") and mount.get("behind") else 1,
                "z": link["parent"]["z"] + 0.5 - index * 0.01 if carried else z * 10 - index,
                "layer": layer,
            })
        if link:
            joints.append({
                "key": items[0]["key"], "mount": mount["id"], "segment": items[0]["segment"], "parent": link["parent"]["key"], "socket": link["socket"]["id"],
                "plug": link["plug"]["id"], "x": r2(anchor[0]), "y": r2(anchor[1]), "angle": normal_angle(link["parent"]["rotation"] + link["socket"]["angle"]),
                "arc": link["socket"].get("arc", 360), "parent_part": link["parent"]["part"], "parent_segment": link["parent"]["segment"],
                "part": record["part_id"], "level": "mount",
            })
        for index, item in enumerate(links):
            joint = item.get("joint")
            if not joint:
                continue
            joints.append({
                "key": items[index]["key"], "mount": mount["id"], "segment": item["segment"]["id"], "parent": items[joint["parent"]]["key"],
                "socket": joint["socket"]["id"], "plug": joint["plug"]["id"], "x": r2(joint["at"][0]), "y": r2(joint["at"][1]),
                "angle": normal_angle(links[joint["parent"]]["rotation"] + joint["socket"]["angle"]), "arc": joint["socket"].get("arc", 360),
                "parent_part": record["part_id"], "parent_segment": items[joint["parent"]]["segment"], "part": record["part_id"], "level": "segment",
            })
        done[mount["id"]] = items
        placed.extend(items)

    lights = []
    for item in placed:
        doc = parts[item["part"]]["segments"][item["index"]]["hardpoints"]
        for point in doc["points"]:
            if point.get("kind") == "light":
                x, y = apply(item["matrix"], point["x"], point["y"])
                lights.append({"key": item["key"], "id": point["id"], "x": r2(x), "y": r2(y), "size": point["size"] * item["scale"]})
    canvas = frame["canvas"]
    width, height, margin = canvas["width"], canvas["height"], canvas["margin"]
    for joint in joints:
        if joint["x"] < 0 or joint["y"] < 0 or joint["x"] >= width or joint["y"] >= height:
            problems.append({"code": "outside", "mount": joint["mount"]})
    soles = []
    for mount in frame["mounts"]:
        if mount["slot"] == "leg" and mount["id"] in done:
            last = done[mount["id"]][-1]
            soles.append({"mount": mount["id"], "y": bounds([last])[3]})
    ground = max((sole["y"] for sole in soles), default=None)
    for sole in soles:
        if ground is not None and ground - sole["y"] > 3:
            problems.append({"code": "uneven_feet", "mount": sole["mount"]})
    # 描く順: 奥の手足 → 胴まわり → 手前の手足（関節設定の描き方と同じ）。同じ組の中は z。sort は安定なので同じ値は並びを保つ。
    placed.sort(key=lambda item: (not item["behind"], item["z"]))
    return {"width": width, "height": height, "margin": margin, "placed": placed, "joints": joints, "lights": lights,
            "problems": problems, "ground": None if ground is None else r2(ground)}


# ── 関節設定（Rig v1）への書き出し ───────────────────────────────────────
def union_mask(boxes: list[tuple[float, float, float, float]]) -> str:
    """重なった箱を、重なりの無い箱の集まりにしてパスにする（関節設定のマスクは evenodd なので、重なると穴になる）。"""
    rects = [(math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)) for x0, y0, x1, y1 in boxes]
    rects = [r for r in rects if r[2] > r[0] and r[3] > r[1]]
    ys = sorted({value for r in rects for value in (r[1], r[3])})
    bands: list[dict[str, Any]] = []
    for at in range(len(ys) - 1):
        spans = sorted(([r[0], r[2]] for r in rects if r[1] <= ys[at] and r[3] >= ys[at + 1]), key=lambda s: s[0])
        merged: list[list[int]] = []
        for span in spans:
            if merged and span[0] <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], span[1])
            else:
                merged.append(list(span))
        if not merged:
            continue
        before = bands[-1] if bands else None
        if before and before["y1"] == ys[at] and before["spans"] == merged:
            before["y1"] = ys[at + 1]
        else:
            bands.append({"y0": ys[at], "y1": ys[at + 1], "spans": merged})
    return "".join(f"M{x0} {band['y0']}H{x1}V{band['y1']}H{x0}Z" for band in bands for x0, x1 in band["spans"])


def _mask_of(items: list[dict[str, Any]]) -> str:
    return union_mask([bounds([item]) for item in items])


def _clamp_int(value: Any, low: int, high: int) -> int:
    number = _round_half_up(value) if isinstance(value, (int, float)) and math.isfinite(value) else 0
    return int(clamp(number or 1, low, high))


def to_rig(assembly: dict[str, Any], frame: dict[str, Any], blueprint: dict[str, Any]) -> dict[str, Any]:
    """組んだ姿を Rig v1 の値へ。脚が 2・4 本でない型（戦車・ホバー）は compatible: false ・problems に legs。"""
    width, height, margin = assembly["width"], assembly["height"], assembly["margin"]
    problems: list[dict[str, str]] = []
    placed = assembly["placed"]

    def of(mount: str) -> list[dict[str, Any]]:
        return sorted((item for item in placed if item["mount"] == mount), key=lambda item: item["index"])

    def joint(key: str) -> list[float]:
        found = next((item for item in assembly["joints"] if item["key"] == key), None)
        return [found["x"], found["y"]] if found else [0, 0]

    def arc(key: str) -> float:
        found = next((item for item in assembly["joints"] if item["key"] == key), None)
        return found["arc"] if found else 360

    def layer(mount: str, index: int) -> list[dict[str, Any]]:
        return [item for item in placed if "mount" in item["layer"] and item["layer"]["mount"] == mount and item["layer"]["index"] == index]

    def keys(items: list[dict[str, Any]]) -> list[str]:
        return [item["key"] for item in items]

    layers: dict[str, Any] = {"body": [], "chassis": [], "legs": [], "arms": []}
    arcs: dict[str, list] = {"legs": [], "arms": []}
    body = [item for item in placed if item["layer"]["kind"] == "body"]
    layers["body"] = keys(body)
    layers["chassis"] = keys([item for item in placed if item["layer"]["kind"] == "chassis"])
    torso = (of(frame["root"]["mount"]) or [None])[0]
    origins = []
    if torso:
        for socket_id in frame["origin"]:
            found = next((j for j in assembly["joints"] if j["parent"] == torso["key"] and j["socket"] == socket_id), None)
            if found:
                origins.append(found)
    origin = ([r2(sum(j["x"] for j in origins) / len(origins)), r2(sum(j["y"] for j in origins) / len(origins))] if origins else list(frame["root"]["at"]))
    eye_light = next((light for light in assembly["lights"] if light["id"] == "eye"), None) or (assembly["lights"][0] if assembly["lights"] else None)
    eye = [eye_light["x"], eye_light["y"]] if eye_light else list(origin)

    legs: list[dict[str, Any]] = []
    for mount_id in frame["legs"]:
        pieces = of(mount_id)
        if not pieces:
            continue
        if len(pieces) < 3:
            problems.append({"code": "segments", "mount": mount_id})
            continue
        groups = [layer(mount_id, 0), layer(mount_id, 1), [x for item in pieces[2:] for x in layer(mount_id, item["index"])]]
        legs.append({"hip": joint(pieces[0]["key"]), "knee": joint(pieces[1]["key"]), "ankle": joint(pieces[2]["key"]), "upper": _mask_of(groups[0]),
                     "lower": _mask_of(groups[1]), "foot": _mask_of(groups[2]), "behind": pieces[0]["behind"]})
        layers["legs"].append({"upper": keys(groups[0]), "lower": keys(groups[1]), "foot": keys(groups[2])})
        arcs["legs"].append([arc(pieces[0]["key"]), arc(pieces[1]["key"])])
    arms: list[dict[str, Any]] = []
    for mount_id in frame["arms"]:
        pieces = of(mount_id)
        if not pieces:
            continue
        if len(pieces) < 2:
            problems.append({"code": "segments", "mount": mount_id})
            continue
        groups = [layer(mount_id, 0), [x for item in pieces[1:] for x in layer(mount_id, item["index"])]]
        arms.append({"shoulder": joint(pieces[0]["key"]), "elbow": joint(pieces[1]["key"]), "upper": _mask_of(groups[0]), "lower": _mask_of(groups[1]),
                     "behind": pieces[0]["behind"]})
        layers["arms"].append({"upper": keys(groups[0]), "lower": keys(groups[1])})
        arcs["arms"].append([arc(pieces[0]["key"]), arc(pieces[1]["key"])])
    motion = blueprint["motion"]
    rig = {"version": 1, "width": width, "height": height, "margin": margin, "body": _mask_of(body), "origin": origin, "eye": eye, "legs": legs, "arms": arms,
           "step": _clamp_int(motion["step"], 1, 64), "lift": _clamp_int(motion["lift"], 1, math.floor(height / 3)), "joint": _clamp_int(motion["joint"], 1, 80)}

    def inside(point: list[float]) -> bool:
        return point[0] >= 0 and point[1] >= 0 and point[0] < width and point[1] < height

    points = [origin, eye, *[p for leg in legs for p in (leg["hip"], leg["knee"], leg["ankle"])], *[p for arm in arms for p in (arm["shoulder"], arm["elbow"])]]
    if not all(inside(p) for p in points):
        problems.append({"code": "outside"})
    if len(legs) not in (2, 4):
        problems.append({"code": "legs"})
    if max(width, height) + 2 * margin > 1024:
        problems.append({"code": "size"})
    return {"rig": rig, "layers": layers, "arcs": arcs, "compatible": not problems and bool(rig["body"]), "problems": problems}


# ── 動きの質の目安 ───────────────────────────────────────────────────────
def _turn(radians: float) -> float:
    degrees = math.degrees(radians)
    return abs(((degrees + 540) % 360) - 180)


def motion_report(rig: dict[str, Any], arcs: dict[str, list]) -> list[dict[str, Any]]:
    """4 動作 × 16 コマの質の目安（slip・reach・seam・peak・exceeded）。単位は px。"""

    def distance(a: Any, b: Any) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1])

    out = []
    for action in mech_rig.ACTIONS:
        poses = [mech_rig.pose(rig, action, frame) for frame in range(mech_rig.COUNT)]
        shift = rig["step"] if mech_rig.walks(action) else 0
        slip = reach = seam = peak = 0.0
        exceeded: set[str] = set()
        for frame, now in enumerate(poses):
            following = poses[(frame + 1) % mech_rig.COUNT]
            moved = 0.0
            for index, leg in enumerate(now["legs"]):
                other, rest = following["legs"][index], rig["legs"][index]
                if not leg["lift"] and not other["lift"]:
                    slip = max(slip, abs(other["foot"][0] + shift - leg["foot"][0]), abs(other["foot"][1] - leg["foot"][1]))
                reach = max(reach, distance(leg["hip"], leg["foot"]) - distance(rest["hip"], rest["knee"]) - distance(rest["knee"], rest["ankle"]))
                moved = max(moved, distance(leg["knee"], other["knee"]), distance(leg["hip"], other["hip"]))
                limit = arcs["legs"][index] if index < len(arcs["legs"]) else None
                if limit and limit[0] < 360 and _turn(leg["upper"]) > limit[0] / 2 + 0.5:
                    exceeded.add(f"leg{index}.hip")
                if limit and limit[1] < 360 and _turn(leg["lower"] - leg["upper"]) > limit[1] / 2 + 0.5:
                    exceeded.add(f"leg{index}.knee")
            for index, arm in enumerate(now["arms"]):
                moved = max(moved, distance(arm["elbow"], following["arms"][index]["elbow"]), distance(arm["shoulder"], following["arms"][index]["shoulder"]))
                limit = arcs["arms"][index] if index < len(arcs["arms"]) else None
                if limit and limit[0] < 360 and _turn(arm["upper"]) > limit[0] / 2 + 0.5:
                    exceeded.add(f"arm{index}.shoulder")
                if limit and limit[1] < 360 and _turn(arm["lower"] - arm["upper"]) > limit[1] / 2 + 0.5:
                    exceeded.add(f"arm{index}.elbow")
            moved = max(moved, distance(now["root"], following["root"]))
            if frame == mech_rig.COUNT - 1:
                seam = moved
            else:
                peak = max(peak, moved)
        out.append({"action": action, "slip": r2(slip), "reach": r2(max(0, reach)), "seam": r2(seam), "peak": r2(peak), "exceeded": sorted(exceeded)})
    return out


def assembly_problems(assembly: dict[str, Any], exported: dict[str, Any]) -> list[dict[str, Any]]:
    """組み立ての問題と、関節設定へ書くときの問題（segments・legs・outside・size）を 1 つの一覧にする。"""
    return [*assembly["problems"], *exported["problems"]]


class AssembleRequest(_Strict):
    blueprint: dict[str, Any]


class PartSaveSegment(_Strict):
    id: str = Field(pattern=ID)
    hardpoints: dict[str, Any]


class PartSaveRequest(_Strict):
    part_id: str = Field(pattern=PART_ID)
    segments: list[PartSaveSegment] = Field(min_length=1, max_length=4)


class ExportRequest(_Strict):
    blueprint: dict[str, Any]
    actions: list[Literal["idle", "walk", "attack", "walkAttack"]] | None = Field(default=None, max_length=4)
    sizes: list[Annotated[int, Field(strict=True, ge=16, le=512)]] | None = Field(default=None, max_length=4)
    formats: list[Literal["blueprint", "parts", "rig", "sheet"]] | None = Field(default=None, max_length=4)


def to_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
