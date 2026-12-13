"""メカ工房の絵・保存・書き出し。新しい台帳も素材基盤も作らず、既存の store と sprite_outputs.publish をそのまま使う。

- 描画: 組んだ姿を層ごとの絵にし（compose_layer）、既存の関節設定の描画（mech_rig.render_rig）へ渡して動きのシートを作る（render_motion）。
  frontend/src/mech-render.ts の移植で、描き方（層・奥の手足・車台・ホバーの揺れ）は同じ。
- 部品の保存: 生成した絵（job の成果物＝元素材）の子として、節ごとの絵を operation `mech.part` で登録する。継ぎ手の直しは同じ operation の新しい版
  （parameters.mech.revision）で、在庫は素材の検索（store.provenance_by_operation）で出す。
- 設計図と書き出し: 組んだ絵（rest.png）と JSON・動きのシートを束（zip）にして既存の publish で登録する。
"""

from __future__ import annotations

import io
import math
import re
import threading
import uuid
from typing import Any

from PIL import Image

from . import mech, mech_rig
from .domain import AssetInput, JobRequest, JobStatus
from .mech import MechError
from .sprite_outputs import BuiltOutputs, publish

OPERATION = "mech.part"
BLUEPRINT_OPERATION = "mech.blueprint"
EXPORT_OPERATION = "mech.export"
MODEL_ID = "media-forge/mech"
MAX_INVENTORY = 500
ALPHA_FLOOR = 8  # これ以下の不透明度は「何も描かれていない」とみなす
_FINALIZE_LOCK = threading.Lock()


# ── 描画 ─────────────────────────────────────────────────────────────────
def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _invert(m: list[float]) -> list[float]:
    det = m[0] * m[3] - m[1] * m[2]
    a, b, c, d = m[3] / det, -m[1] / det, -m[2] / det, m[0] / det
    return [a, b, c, d, -(a * m[4] + c * m[5]), -(b * m[4] + d * m[5])]


def draw_piece(canvas: Image.Image, item: dict[str, Any], image: Image.Image) -> None:
    """部品を 1 つ描く（mech-render.ts の drawPiece）。反対側の写しは、その部品の絵の上だけを暗くする。"""
    inverse = _invert(item["matrix"])
    sx, sy = image.width / item["width"], image.height / item["height"]
    # 出力の画素 (x, y) → 入力の画素。行列 [a, b, c, d, e, f] は x' = a·x + c·y + e なので、逆写像を係数の並び (a, b, c / d, e, f) へ直す。
    data = (inverse[0] * sx, inverse[2] * sx, inverse[4] * sx, inverse[1] * sy, inverse[3] * sy, inverse[5] * sy)
    moved = image.convert("RGBa").transform(canvas.size, Image.AFFINE, data, resample=Image.BILINEAR).convert("RGBA")
    if item["shade"] < 1:
        weight = 1 - item["shade"]
        r, g, b, a = moved.split()
        blend = lambda band, dark: band.point(lambda v: round(v * (1 - weight) + dark * weight))  # noqa: E731
        moved = Image.merge("RGBA", (blend(r, 8), blend(g, 10), blend(b, 16), a))
    canvas.alpha_composite(moved)


def compose_layer(assembly: dict[str, Any], keys: list[str] | None, images: dict[str, Image.Image]) -> Image.Image:
    """層 1 枚（組んだ姿と同じ大きさ・同じ座標に、その層の部品だけ）。keys が None なら全部。"""
    sheet = Image.new("RGBA", (assembly["width"], assembly["height"]), (0, 0, 0, 0))
    for item in assembly["placed"]:
        if (keys is None or item["key"] in keys) and item["asset_id"] in images:
            draw_piece(sheet, item, images[item["asset_id"]])
    return sheet


def render_motion(assembly: dict[str, Any], exported: dict[str, Any], images: dict[str, Image.Image], action: str, hover: bool = False) -> tuple[Image.Image, int, int]:
    """1 動作 16 コマのシート。車台（戦車・ホバー）は関節設定に無い層なので、各コマの奥へ描き足す（ホバーは上下に揺らす）。"""
    flat = compose_layer(assembly, None, images)
    layers = {
        "body": compose_layer(assembly, exported["layers"]["body"], images),
        "legs": [{name: compose_layer(assembly, leg[name], images) for name in ("upper", "lower", "foot")} for leg in exported["layers"]["legs"]],
        "arms": [{name: compose_layer(assembly, arm[name], images) for name in ("upper", "lower")} for arm in exported["layers"]["arms"]],
    }
    sheet, width, height = mech_rig.render_rig(flat, exported["rig"], action, layers)
    if exported["layers"]["chassis"]:
        chassis = compose_layer(assembly, exported["layers"]["chassis"], images)
        margin = assembly["margin"]
        for frame in range(mech_rig.COUNT):
            bob = _round_half_up(3 * math.sin(frame / mech_rig.COUNT * 2 * math.pi)) if hover else 0
            x, y = frame % 4 * width, frame // 4 * height
            cell = sheet.crop((x, y, x + width, y + height))
            under = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            under.alpha_composite(chassis, (margin, margin + bob))
            under.alpha_composite(cell)
            sheet.paste(under, (x, y))
    return sheet, width, height


def _round_half_up(value: float) -> int:
    return math.floor(value + 0.5)


def fit_cell(sheet: Image.Image, width: int, height: int, long_side: int) -> Image.Image:
    """シートの各コマを、長い辺が long_side になるように縮めて並べ直す（縦横比は保つ）。"""
    scale = long_side / max(width, height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    out = Image.new("RGBA", (w * 4, h * 4), (0, 0, 0, 0))
    for index in range(mech_rig.COUNT):
        x, y = index % 4 * width, index // 4 * height
        out.paste(sheet.crop((x, y, x + width, y + height)).resize((w, h), Image.LANCZOS), (index % 4 * w, index // 4 * h))
    return out


# ── 生成した絵 → 節ごとの絵 ───────────────────────────────────────────────
def _trim(image: Image.Image) -> Image.Image:
    box = image.getchannel("A").point(lambda v: 255 if v > ALPHA_FLOOR else 0).getbbox()
    if box is None:
        raise MechError("part_empty", "the generated image has no visible part")
    return image.crop(box)


def _fit(image: Image.Image, width: int, height: int) -> Image.Image:
    """節の大きさ（width × height）の透明な絵の中央へ、縦横比を保って収める。"""
    scale = min(width / image.width, height / image.height)
    w, h = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    out.paste(image.resize((w, h), Image.LANCZOS), ((width - w) // 2, (height - h) // 2))
    return out


def split_part(image: Image.Image, template: dict[str, Any]) -> list[Image.Image]:
    """生成した 1 枚（背景は抜き済み）を、目録の節ごとの絵に分ける。
    1 節の部品は絵を切り詰めて節の大きさへ収める。複数の節（脚・腕）は、切り詰めた絵を縦に、節の高さの比で分ける（仮の分け方。評価前・設計書 §10）。"""
    trimmed = _trim(image.convert("RGBA"))
    segments = template["segments"]
    if len(segments) == 1:
        return [_fit(trimmed, segments[0]["width"], segments[0]["height"])]
    total = sum(segment["height"] for segment in segments)
    out, top = [], 0.0
    for index, segment in enumerate(segments):
        bottom = trimmed.height if index == len(segments) - 1 else top + trimmed.height * segment["height"] / total
        piece = trimmed.crop((0, round(top), trimmed.width, max(round(top) + 1, round(bottom))))
        try:
            piece = _trim(piece)
        except MechError:
            piece = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        out.append(_fit(piece, segment["width"], segment["height"]))
        top = bottom
    return out


# ── 部品の保存と読み出し ──────────────────────────────────────────────────
def _request(intent: str, asset_id: str | None) -> JobRequest:
    return JobRequest(operation="asset.pack", intent=intent, inputs=[AssetInput(asset_id=asset_id)] if asset_id else [], constraints={"mech": True})


def _load_image(store: Any, asset_id: str) -> Image.Image:
    try:
        asset = store.get_asset(asset_id)
        path = store.asset_path(asset_id)
    except KeyError as exc:
        raise MechError("asset_not_found", asset_id) from exc
    if not asset.mime_type.startswith("image/"):
        raise MechError("invalid_mech_request", f"{asset_id} is not an image")
    with Image.open(path) as opened:
        opened.load()
        return opened.convert("RGBA")


def _publish_segment(store: Any, *, png: bytes, info: dict[str, Any], hardpoints: dict[str, Any], parent: str, revision: int,
                     image_asset_id: str | None, job_id: str | None, finish_job: bool) -> dict[str, Any]:
    meta = {**info, "revision": revision, "hardpoints": hardpoints}
    if image_asset_id:
        meta["image_asset_id"] = image_asset_id
    built = BuiltOutputs(primary=png, primary_name=f"{info['part_id']}.{info['segment']}.png", extras={"hardpoints.json": mech.to_json(hardpoints)},
                         report={"hardpoints": len(hardpoints["points"])}, checks=[], aseprite=None)
    return publish(
        store, built, request=_request("Mech part", parent), parent_asset_ids=[parent], operation=OPERATION, intent="Mech part",
        parameters={"mech": meta}, job_id=job_id, seed=int(info.get("seed") or 0), model_id=MODEL_ID,
        extra_postprocessing=["mech.part"], finish_job=finish_job,
    )


def _rows(store: Any, part_id: str | None = None, limit: int = MAX_INVENTORY * 4) -> list[tuple[Any, Any]]:
    return store.provenance_by_operation(OPERATION, "part_id", part_id, limit=limit) if part_id else store.provenance_by_operation(OPERATION, limit=limit)


def _record(rows: list[tuple[Any, Any]]) -> dict[str, Any]:
    """素材の行（同じ部品のもの）から部品の記録を組む。節ごとに最も新しい版の継ぎ手を採り、絵は最初の版のもの。"""
    best: dict[str, tuple[int, dict[str, Any]]] = {}
    images: dict[str, str] = {}
    for asset, provenance in rows:
        info = (provenance.parameters or {}).get("mech") or {}
        segment = info.get("segment")
        if not segment:
            continue
        revision = int(info.get("revision", 0))
        if segment not in best or revision > best[segment][0]:
            best[segment] = (revision, info)
        if info.get("image_asset_id"):
            images.setdefault(segment, info["image_asset_id"])
        elif asset.mime_type.startswith("image/"):
            images[segment] = asset.id  # 最初の版の絵（版を重ねても絵の id は変わらない）
        elif asset.parent_asset_ids:
            images.setdefault(segment, asset.parent_asset_ids[0])
    ordered = sorted(best.values(), key=lambda pair: pair[1].get("index", 0))
    head = ordered[0][1]
    record: dict[str, Any] = {
        "part_id": head["part_id"], "template": head["template"], "civilization": head["civilization"], "slot": head["slot"],
        **({"variant": head["variant"]} if head.get("variant") else {}), "family": head["family"], "recipe": head.get("recipe"),
        "seed": head.get("seed"), "state": "ready", "job_id": head.get("job_id"), "created_at": head.get("created_at"),
        "segments": [{"id": info["segment"], "asset_id": images.get(info["segment"], ""), **({"attach": info["attach"]} if info.get("attach") else {}),
                      "hardpoints": info["hardpoints"]} for _, info in ordered],
    }
    return {key: value for key, value in record.items() if value is not None}


def finalize_part(store: Any, job: Any) -> None:
    """成功した生成 job の絵を、節ごとの絵に分けて部品として登録する（背景はすでに job の後処理で抜けている）。"""
    info = (job.request.constraints or {}).get("mech") or {}
    cat = mech.raw_catalog()
    template = mech._template(cat, info["template"])
    if not job.asset_ids:
        raise MechError("part_empty", "the generation job made no image")
    source = job.asset_ids[0]
    pieces = split_part(_load_image(store, source), template)
    created = store.get_asset(source).created_at
    for index, (segment, image) in enumerate(zip(template["segments"], pieces)):
        meta = {"part_id": info["part_id"], "template": template["id"], "civilization": info["civilization"], "slot": template["slot"],
                "family": template["family"], "recipe": info.get("recipe"), "seed": (job.request.constraints or {}).get("seed"), "job_id": job.id,
                "created_at": created, "segment": segment["id"], "index": index, **({"attach": segment["attach"]} if segment.get("attach") else {}),
                **({"variant": template["variant"]} if template.get("variant") else {})}
        _publish_segment(store, png=_png(image), info=meta, hardpoints=mech.validate_segment_doc(mech.segment_doc(segment)), parent=source, revision=0,
                         image_asset_id=None, job_id=job.id, finish_job=False)


def load_part(store: Any, part_id: str) -> dict[str, Any]:
    """部品の記録。登録済みならその記録。まだなら生成の job を見て、作っている間は generating・失敗は failed。
    job が成功していてまだ登録していなければ、ここで登録する（画面は仕事の完了を見てから取りに来る）。"""
    if not re.fullmatch(mech.PART_ID, part_id or ""):
        raise MechError("invalid_mech_request", "part_id is not a part id")
    rows = _rows(store, part_id)
    if rows:
        return _record(rows)
    job = store.job_by_constraint("mech", "part_id", part_id)
    if job is None:
        raise MechError("part_not_found", part_id)
    info = (job.request.constraints or {}).get("mech") or {}
    base = {"part_id": part_id, "template": info.get("template"), "civilization": info.get("civilization"), "slot": info.get("slot"),
            "family": info.get("family"), "recipe": info.get("recipe"), "seed": (job.request.constraints or {}).get("seed"), "job_id": job.id,
            **({"variant": info["variant"]} if info.get("variant") else {}), "created_at": job.created_at, "segments": []}
    if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
        return {**base, "state": "generating"}
    if job.status != JobStatus.SUCCEEDED:
        return {**base, "state": "failed", "error": {"code": (job.error.code if job.error else None) or "media_job_failed"}}
    with _FINALIZE_LOCK:
        rows = _rows(store, part_id)
        if not rows:
            try:
                finalize_part(store, job)
            except MechError as exc:
                return {**base, "state": "failed", "error": {"code": exc.code}}
            rows = _rows(store, part_id)
    return _record(rows)


def save_part(store: Any, part_id: str, segments: list[dict[str, Any]]) -> dict[str, Any]:
    """継ぎ手の直しを保存する（同じ絵の新しい版。最新の版が使われる）。"""
    record = load_part(store, part_id)
    if record["state"] != "ready":
        raise MechError("part_not_found", f"{part_id} is {record['state']}")
    by_id = {segment["id"]: segment for segment in record["segments"]}
    rows = _rows(store, part_id)
    revisions: dict[str, int] = {}
    for _, provenance in rows:
        info = (provenance.parameters or {}).get("mech", {})
        revisions[info.get("segment")] = max(revisions.get(info.get("segment"), 0), int(info.get("revision", 0)))
    if len({segment["id"] for segment in segments}) != len(segments) or any(segment["id"] not in by_id for segment in segments):
        raise MechError("invalid_mech_request", f"segments must be among {sorted(by_id)} without repeats")
    checked = []
    for segment in segments:
        image = _load_image(store, by_id[segment["id"]]["asset_id"])
        doc = segment["hardpoints"]
        if not isinstance(doc, dict) or (doc.get("width"), doc.get("height")) != (image.width, image.height):
            raise MechError("invalid_hardpoints", f"{segment['id']}: width and height must be {image.width}x{image.height} (the image size)")
        checked.append((segment["id"], mech.validate_segment_doc(doc), image))
    head = next(info for _, p in rows if (info := (p.parameters or {}).get("mech", {})).get("segment") == record["segments"][0]["id"])
    for segment_id, doc, image in checked:
        index = [s["id"] for s in record["segments"]].index(segment_id)
        meta = {key: head[key] for key in ("part_id", "template", "civilization", "slot", "family", "recipe", "seed", "job_id", "created_at", "variant") if head.get(key) is not None}
        meta.update(segment=segment_id, index=index, **({"attach": by_id[segment_id]["attach"]} if by_id[segment_id].get("attach") else {}))
        _publish_segment(store, png=_png(image), info=meta, hardpoints=doc, parent=by_id[segment_id]["asset_id"], revision=revisions.get(segment_id, 0) + 1,
                         image_asset_id=by_id[segment_id]["asset_id"], job_id=None, finish_job=True)
    return load_part(store, part_id)


def inventory(store: Any, civilization: str | None = None, slot: str | None = None) -> dict[str, Any]:
    """できた部品の一覧（新しい順）。文明と枠で絞れる。"""
    grouped: dict[str, list[tuple[Any, Any]]] = {}
    for asset, provenance in _rows(store):
        info = (provenance.parameters or {}).get("mech") or {}
        if info.get("part_id"):
            grouped.setdefault(info["part_id"], []).append((asset, provenance))
    records = [_record(rows) for rows in grouped.values()]
    records = [r for r in records if (civilization is None or r["civilization"] == civilization) and (slot is None or r["slot"] == slot)]
    records.sort(key=lambda r: (r.get("created_at") or "", r["part_id"]), reverse=True)
    return {"parts": records[:MAX_INVENTORY]}


# ── 設計図の保存・書き出し ────────────────────────────────────────────────
def _parts_for(store: Any, blueprint: dict[str, Any]) -> dict[str, dict[str, Any]]:
    parts: dict[str, dict[str, Any]] = {}
    for mount in blueprint["mounts"].values():
        part_id = mount.get("part")
        if part_id and part_id not in parts:
            parts[part_id] = load_part(store, part_id)
    return parts


def _images_for(store: Any, assembly: dict[str, Any]) -> dict[str, Image.Image]:
    return {asset_id: _load_image(store, asset_id) for asset_id in dict.fromkeys(item["asset_id"] for item in assembly["placed"])}


def _build(store: Any, blueprint_value: Any) -> dict[str, Any]:
    blueprint, frame = mech.validate_blueprint(blueprint_value)
    parts = _parts_for(store, blueprint)
    assembly = mech.assemble(blueprint, frame, parts)
    exported = mech.to_rig(assembly, frame, blueprint)
    return {"blueprint": blueprint, "frame": frame, "parts": parts, "assembly": assembly, "exported": exported,
            "problems": mech.assembly_problems(assembly, exported)}


def assemble_blueprint(store: Any, blueprint_value: Any) -> dict[str, Any]:
    """設計図を検証し、組んで、保存する。応答は {blueprint（id 付き）, rig?（Rig v1 に書けるときだけ）, problems}。"""
    built = _build(store, blueprint_value)
    blueprint = built["blueprint"]
    images = _images_for(store, built["assembly"])
    blueprint = {**blueprint, "id": blueprint.get("id") or f"mech_{uuid.uuid4().hex}"}
    rest = compose_layer(built["assembly"], None, images)
    parent_ids = list(dict.fromkeys(item["asset_id"] for item in built["assembly"]["placed"]))
    result = publish(
        store, BuiltOutputs(primary=_png(rest), primary_name="rest.png", extras={"blueprint.json": mech.to_json(blueprint)},
                            report={"problems": len(built["problems"])}, checks=[], aseprite=None),
        request=_request("Mech blueprint", parent_ids[0] if parent_ids else None), parent_asset_ids=parent_ids, operation=BLUEPRINT_OPERATION,
        intent="Mech blueprint", parameters={"mech": {"blueprint": blueprint}}, model_id=MODEL_ID, extra_postprocessing=["mech.blueprint"])
    out: dict[str, Any] = {"blueprint": blueprint, "problems": built["problems"], "asset_ids": result["asset_ids"], "job_id": result["job_id"]}
    if built["exported"]["compatible"]:
        out["rig"] = built["exported"]["rig"]
    return out


BLOCKING = {"missing", "not_ready", "no_socket", "no_plug"}
ALL_FORMATS = ["blueprint", "parts", "rig", "sheet"]


def export_blueprint(store: Any, blueprint_value: Any, actions: list[str] | None = None, sizes: list[int] | None = None,
                     formats: list[str] | None = None) -> dict[str, Any]:
    """設計図を書き出す: 束（zip）に blueprint.json・parts/・parts.json・rig.json・rest.png・layers/・sheet_<動作>.png・sheet.json を入れて登録する。
    組めない問題（必須の枠が無い・部品が未完成・継ぎ手が無い）があれば invalid_blueprint。戦車・ホバーは rig を外す。"""
    wanted = list(dict.fromkeys(formats or ALL_FORMATS))
    todo = list(dict.fromkeys(actions or list(mech_rig.ACTIONS)))
    shrink = list(dict.fromkeys(sizes or []))
    built = _build(store, blueprint_value)
    blocked = [problem for problem in built["problems"] if problem["code"] in BLOCKING]
    if blocked:
        raise MechError("invalid_blueprint", f"the blueprint cannot be assembled: {blocked[:4]}"[:300])
    assembly, exported, blueprint, frame = built["assembly"], built["exported"], built["blueprint"], built["frame"]
    images = _images_for(store, assembly)
    extras: dict[str, bytes] = {}
    if "blueprint" in wanted:
        extras["blueprint.json"] = mech.to_json(blueprint)
    if "parts" in wanted:
        parts_doc = {}
        for item in assembly["placed"]:
            extras[f"parts/{item['mount']}.{item['segment']}.png"] = _png(images[item["asset_id"]])
            segment = next(s for s in built["parts"][item["part"]]["segments"] if s["id"] == item["segment"])
            parts_doc[item["key"]] = {"part": item["part"], "hardpoints": segment["hardpoints"]}
        extras["parts.json"] = mech.to_json(parts_doc)
    rest = compose_layer(assembly, None, images)
    extras["rest.png"] = _png(rest)
    if "rig" in wanted and exported["compatible"]:
        extras["rig.json"] = mech.to_json(exported["rig"])
        for name, keys in (("body", exported["layers"]["body"]),):
            extras[f"layers/{name}.png"] = _png(compose_layer(assembly, keys, images))
        for index, leg in enumerate(exported["layers"]["legs"]):
            for part in ("upper", "lower", "foot"):
                extras[f"layers/leg{index}.{part}.png"] = _png(compose_layer(assembly, leg[part], images))
        for index, arm in enumerate(exported["layers"]["arms"]):
            for part in ("upper", "lower"):
                extras[f"layers/arm{index}.{part}.png"] = _png(compose_layer(assembly, arm[part], images))
    report = mech.motion_report(exported["rig"], exported["arcs"]) if exported["compatible"] else []
    if "sheet" in wanted:
        atlas: dict[str, Any] = {"columns": 4, "frames": mech_rig.COUNT, "actions": {}}
        for action in todo:
            sheet, width, height = render_motion(assembly, exported, images, action, frame["id"] == "hover")
            extras[f"sheet_{action}.png"] = _png(sheet)
            atlas["actions"][action] = {"image": f"sheet_{action}.png", "width": width, "height": height}
            for size in shrink:
                small = fit_cell(sheet, width, height, size)
                extras[f"sheet_{action}_{size}.png"] = _png(small)
                atlas["actions"][action].setdefault("sizes", {})[str(size)] = {"image": f"sheet_{action}_{size}.png", "width": small.width // 4, "height": small.height // 4}
        if report:
            atlas["report"] = [item for item in report if item["action"] in todo]
        extras["sheet.json"] = mech.to_json(atlas)
    parent_ids = list(dict.fromkeys(item["asset_id"] for item in assembly["placed"]))
    result = publish(
        store, BuiltOutputs(primary=extras.pop("rest.png"), primary_name="rest.png", extras=extras, report={"files": sorted(extras)}, checks=[], aseprite=None),
        request=_request("Mech export", parent_ids[0] if parent_ids else None), parent_asset_ids=parent_ids, operation=EXPORT_OPERATION, intent="Mech export",
        parameters={"mech": {"formats": wanted, "actions": todo, "sizes": shrink, "frame": frame["id"], "rig": exported["compatible"]}}, model_id=MODEL_ID,
        extra_postprocessing=["mech.export"])
    return {"png_asset_id": result["asset_ids"][0], "bundle_asset_id": result["asset_ids"][1] if len(result["asset_ids"]) > 1 else None,
            "files": ["rest.png", *sorted(extras)], "job_id": result["job_id"], "rig": exported["compatible"], "problems": built["problems"]}
