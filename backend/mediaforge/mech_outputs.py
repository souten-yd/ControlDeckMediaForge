"""メカ工房の絵・保存・書き出し。新しい台帳も素材基盤も作らず、既存の store と sprite_outputs.publish をそのまま使う。

- 描画: 組んだ姿を層ごとの絵にし（compose_layer）、既存の関節設定の描画（mech_rig.render_rig）へ渡して動きのシートを作る（render_motion）。
  frontend/src/mech-render.ts の移植で、描き方（層・奥の手足・車台・ホバーの揺れ）は同じ。
- 部品の保存: 生成した絵（job の成果物＝元素材）の子として、節ごとの絵を operation `mech.part` で登録する。継ぎ手の直しは同じ operation の新しい版
  （parameters.mech.revision）で、在庫は素材の検索（store.provenance_by_operation）で出す。
- 設計図と書き出し: 組んだ絵（rest.png）と JSON・動きのシートを束（zip）にして既存の publish で登録する。
"""

from __future__ import annotations

import io
import logging
import math
import re
import threading
import uuid
from typing import Any

from PIL import Image, ImageStat

from . import mech, mech_fit, mech_rig
from .domain import AssetInput, JobRequest, JobStatus
from .mech import MechError
from .sprite_outputs import BuiltOutputs, publish

OPERATION = "mech.part"
BLUEPRINT_OPERATION = "mech.blueprint"
EXPORT_OPERATION = "mech.export"
MODEL_ID = "media-forge/mech"
MAX_INVENTORY = 500
ALPHA_FLOOR = mech_fit.ALPHA_FLOOR  # これ以下の不透明度は「何も描かれていない」とみなす
SHEET_PAD = 0.12  # 動きのシートのコマを全コマの外接矩形へ詰めるときの余白（長い辺に対する割合・両側）
_FINALIZE_LOCK = threading.RLock()
_FINALIZE_STARTED = "mech_part_finalizing"
_FINALIZE_PUBLISHED = "mech_part_published"
_FINALIZE_FAILED = "mech_part_finalize_failed"
logger = logging.getLogger(__name__)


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


def sheet_box(sheets: list[tuple[Image.Image, int, int]], pad: float = SHEET_PAD) -> tuple[int, int, int, int]:
    """全動作・全コマの外接矩形の和に余白（長い辺の pad 割・両側）を付けた切り出し枠 (x, y, 幅, 高さ)。コマの座標で、元のコマの外へ出てもよい。
    動作ごとではなく全動作で 1 つにするのは、どの動作でも同じ大きさ・同じ基準点で並ぶようにするため。"""
    left = top = None
    right = bottom = 0
    for sheet, width, height in sheets:
        alpha = sheet.getchannel("A").point(lambda v: 255 if v > ALPHA_FLOOR else 0)
        for index in range(mech_rig.COUNT):
            x, y = index % 4 * width, index // 4 * height
            box = alpha.crop((x, y, x + width, y + height)).getbbox()
            if box is None:
                continue
            left = box[0] if left is None else min(left, box[0])
            top = box[1] if top is None else min(top, box[1])
            right, bottom = max(right, box[2]), max(bottom, box[3])
    if left is None:
        return 0, 0, sheets[0][1], sheets[0][2]
    margin = max(2, round(max(right - left, bottom - top) * pad))
    return left - margin, top - margin, right - left + 2 * margin, bottom - top + 2 * margin


def crop_cells(sheet: Image.Image, width: int, height: int, box: tuple[int, int, int, int]) -> Image.Image:
    """シートの各コマを box で切り出して並べ直す（透明な余白は足りない分だけ足す）。"""
    x0, y0, w, h = box
    out = Image.new("RGBA", (w * 4, h * 4), (0, 0, 0, 0))
    for index in range(mech_rig.COUNT):
        x, y = index % 4 * width, index // 4 * height
        out.paste(sheet.crop((x + x0, y + y0, x + x0 + w, y + y0 + h)), (index % 4 * w, index // 4 * h))
    return out


def occupancy(sheet: Image.Image, width: int, height: int) -> float:
    """全コマの外接矩形がコマの何割を占めるか（縦横の大きいほう）。"""
    box = sheet_box([(sheet, width, height)], 0.0)
    return max(box[2] / width, box[3] / height)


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
    alpha = image.getchannel("A")
    mask = alpha.point(lambda v: 255 if v > ALPHA_FLOOR else 0)
    box = mask.getbbox()
    if box is None:
        raise MechError("part_empty", "the generated image has no visible part")
    # 1 節を描いた実モデル画像に接地影だけが離れて残ることがある。縦の空行で
    # 離れた下の帯に限定し、薄暗い半透明の横長の影だけを枠から外す。
    # 連続した輪郭・不透明な別部品・光る部品には触らない。
    runs = []
    start = None
    for y, visible in enumerate([*mask.getprojection()[1], 0]):
        if visible and start is None:
            start = y
        elif not visible and start is not None:
            runs.append((start, y))
            start = None
    if len(runs) < 2:
        return image.crop(box)
    top, end = max(runs, key=lambda run: run[1] - run[0])
    main_height = end - top
    main_x0, _, main_x1, _ = mask.crop((0, top, image.width, end)).getbbox()
    while runs[-1][0] > end:
        first, last = runs[-1]
        if first - end < max(3, round(0.035 * main_height)) or last - first > 0.17 * main_height:
            break
        area = (0, first, image.width, last)
        band = mask.crop(area)
        left, _, right, _ = band.getbbox()
        if right - left < 3 * (last - first) or not main_x0 <= (left + right) / 2 <= main_x1:
            break
        opacity = ImageStat.Stat(alpha.crop(area), band).median[0]
        luminance = ImageStat.Stat(image.crop(area).convert("L"), band).median[0]
        if opacity > 165 or luminance > 72:
            break
        runs.pop()
    if runs[-1][1] != box[3]:
        box = mask.crop((0, 0, image.width, runs[-1][1])).getbbox()
    return image.crop(box)


def _fit(image: Image.Image, width: int, height: int) -> Image.Image:
    """節の大きさ（width × height）の透明な絵の中央へ、縦横比を保って収める。"""
    scale = min(width / image.width, height / image.height)
    w, h = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    out.paste(image.resize((w, h), Image.LANCZOS), ((width - w) // 2, (height - h) // 2))
    return out


def prepare_segment(image: Image.Image, segment: dict[str, Any]) -> Image.Image:
    """節 1 枚の生成画像（背景は抜き済み）を、切り詰め → 主軸を縦／横へ回して向きを揃え → 節の大きさへ収める。
    節ごとに別々に生成するので、1 枚を切り分けることはしない（設計書 §10-4）。"""
    trimmed = _trim(image.convert("RGBA"))
    return _fit(mech_fit.align(trimmed, segment.get("orient")), segment["width"], segment["height"])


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


def _segment_records(store: Any, rows: list[tuple[Any, Any]]) -> dict[str, tuple[str, dict[str, Any], dict[str, Any]]]:
    """Join original image provenance to its latest surviving owned hardpoint revision."""
    originals, revisions = {}, {}
    for asset, provenance in rows:
        info = (provenance.parameters or {}).get("mech") or {}
        segment = info.get("segment")
        revision = info.get("revision", 0)
        if (not segment or type(revision) is not int or revision < 0 or not asset.mime_type.startswith("image/")
                or not isinstance(info.get("hardpoints"), dict)):
            continue  # Bundles are downloads, not independent versions of a saved image.
        try:
            if not store.asset_path(asset.id).is_file():
                continue
        except KeyError:
            continue
        if revision == 0:
            originals[segment] = (asset.id, info)  # Input rows are newest first; keep the original.
        else:
            try:
                saved_job = store.get_job(asset.job_id)
            except KeyError:
                saved_job = None
            if saved_job is None or (saved_job.status == JobStatus.SUCCEEDED and asset.id in saved_job.asset_ids):
                revisions.setdefault(segment, []).append((revision, asset, info))
    result = {}
    for segment, (asset_id, original) in originals.items():
        latest = max(
            ((revision, info) for revision, asset, info in revisions.get(segment, [])
             if (info.get("image_asset_id") or (asset.parent_asset_ids or [""])[0]) == asset_id
             and asset_id in asset.parent_asset_ids),
            default=(0, original), key=lambda item: item[0],
        )[1]
        result[segment] = asset_id, original, latest
    return result


def _record(store: Any, rows: list[tuple[Any, Any]]) -> dict[str, Any]:
    """A part is usable only if every expected segment still has its own original image."""
    head = min(((p.parameters or {}).get("mech") or {} for _, p in rows),
               key=lambda info: info.get("index", 0))
    expected = [segment["id"] for segment in mech._template(mech.raw_catalog(), head["template"])["segments"]]
    saved = _segment_records(store, rows)
    complete = all(segment in saved for segment in expected)
    ordered = [saved[segment] for segment in expected if segment in saved]
    if ordered:
        head = ordered[0][1]
    record: dict[str, Any] = {
        "part_id": head["part_id"], "template": head["template"], "civilization": head["civilization"], "slot": head["slot"],
        **({"variant": head["variant"]} if head.get("variant") else {}), "family": head["family"], "recipe": head.get("recipe"),
        "seed": head.get("seed"), "state": "ready" if complete else "failed", "job_id": head.get("job_id"),
        "created_at": head.get("created_at"), "job_ids": [info["job_id"] for _, info, _ in ordered if info.get("job_id")],
        "segments": [{"id": info["segment"], "asset_id": asset_id, **({"attach": info["attach"]} if info.get("attach") else {}),
                      "hardpoints": latest["hardpoints"]} for asset_id, info, latest in ordered] if complete else [],
    }
    if not complete:
        record["error"] = {"code": "part_incomplete"}
    return {key: value for key, value in record.items() if value is not None}


def finalize_part(store: Any, jobs: list[Any]) -> None:
    """節ごとの生成 job（すべて成功）の絵を、向きを揃えて継ぎ手を置き、部品として登録する（背景はすでに job の後処理で抜けている）。"""
    info = (jobs[0].request.constraints or {}).get("mech") or {}
    cat = mech.raw_catalog()
    template = mech._template(cat, info["template"])
    by_segment = {((job.request.constraints or {}).get("mech") or {}).get("segment"): job for job in jobs}
    for segment in template["segments"]:
        job = by_segment.get(segment["id"])
        if job is None or not job.asset_ids:
            raise MechError("part_empty", f"the generation job for {segment['id']} made no image")
    prepared = []
    for index, segment in enumerate(template["segments"]):
        job = by_segment[segment["id"]]
        source = job.asset_ids[0]
        image = prepare_segment(_load_image(store, source), segment)
        # 継ぎ手は実画像の alpha から幾何で置く。置けなければ（絵が空など）目録の値のまま。
        placed = {**segment, "points": mech_fit.place_points(image, segment, template)}
        meta = {"part_id": info["part_id"], "template": template["id"], "civilization": info["civilization"], "slot": template["slot"],
                "family": template["family"], "recipe": info.get("recipe"), "seed": (job.request.constraints or {}).get("seed"), "job_id": job.id,
                "created_at": store.get_asset(source).created_at, "segment": segment["id"], "index": index, "placed": "auto",
                **({"attach": segment["attach"]} if segment.get("attach") else {}),
                **({"variant": template["variant"]} if template.get("variant") else {})}
        prepared.append((_png(image), meta, mech.validate_segment_doc(mech.segment_doc(placed)), source, job.id))
    for png, meta, hardpoints, source, job_id in prepared:
        _publish_segment(store, png=png, info=meta, hardpoints=hardpoints, parent=source, revision=0,
                         image_asset_id=None, job_id=job_id, finish_job=False)


def _old_deleted_part(store: Any, jobs: list[Any], part_id: str) -> bool:
    """Legacy publications have no job marker, but library trash retains their lineage."""
    trashed = store.trashed_asset_ids()
    for job in jobs:
        for source in job.asset_ids[:1]:
            if source in trashed:
                return True
            if not trashed:
                continue
            try:
                children = store.asset_relations(source, limit=120)["children"]
            except KeyError:
                continue
            for child in children:
                if child["id"] not in trashed:
                    continue
                try:
                    provenance = store.get_provenance(child["id"])
                except KeyError:
                    continue
                if provenance.operation == OPERATION and ((provenance.parameters or {}).get("mech") or {}).get("part_id") == part_id:
                    return True
    return False


def load_part(store: Any, part_id: str) -> dict[str, Any]:
    """Return results once, not on every read: a later missing asset is never regenerated."""
    if not re.fullmatch(mech.PART_ID, part_id or ""):
        raise MechError("invalid_mech_request", "part_id is not a part id")
    with _FINALIZE_LOCK:
        rows = _rows(store, part_id)
        jobs = store.jobs_by_constraint("mech", "part_id", part_id)
        if not jobs:
            if rows:
                return _record(store, rows)  # Historical parts may outlive the generation jobs.
            raise MechError("part_not_found", part_id)
        def segment_order(item: Any) -> int:
            position = ((item.request.constraints or {}).get("mech") or {}).get("segment_index")
            return position if type(position) is int and position >= 0 else 0

        jobs.sort(key=segment_order)
        job = jobs[0]
        info = (job.request.constraints or {}).get("mech") or {}
        base = {"part_id": part_id, "template": info.get("template"), "civilization": info.get("civilization"), "slot": info.get("slot"),
                "family": info.get("family"), "recipe": info.get("recipe"), "seed": (job.request.constraints or {}).get("seed"), "job_id": job.id,
                "job_ids": [item.id for item in jobs],
                **({"variant": info["variant"]} if info.get("variant") else {}), "created_at": job.created_at, "segments": []}
        if job.phase in {_FINALIZE_STARTED, _FINALIZE_FAILED}:
            return {**base, "state": "failed", "error": {"code": "part_incomplete"}}
        if rows:
            record = _record(store, rows)
            if job.status == JobStatus.SUCCEEDED and job.phase != _FINALIZE_PUBLISHED:
                # Remember even a damaged pre-marker publication; its remaining rows can still be removed.
                store.update_job(job.id, phase=_FINALIZE_PUBLISHED)
            return record
        if job.phase == _FINALIZE_PUBLISHED or _old_deleted_part(store, jobs, part_id):
            return {**base, "state": "failed", "error": {"code": "part_incomplete"}}
        broken = next((item for item in jobs if item.status not in (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.SUCCEEDED)), None)
        if broken is not None:
            return {**base, "state": "failed", "error": {"code": (broken.error.code if broken.error else None) or "media_job_failed"}}
        expected = len(mech._template(mech.raw_catalog(), info["template"])["segments"])
        if len(jobs) < expected or any(item.status in (JobStatus.QUEUED, JobStatus.RUNNING) for item in jobs):
            return {**base, "state": "generating"}
        # The terminal generation job already survives deleting its derivatives; reuse its phase as
        # a materialization marker without changing the status, request, or IDs of generation assets.
        store.update_job(job.id, phase=_FINALIZE_STARTED)
        try:
            finalize_part(store, jobs)
        except Exception as exc:
            logger.warning("mech part publication failed part=%s", part_id)
            store.update_job(job.id, phase=_FINALIZE_FAILED)
            return {**base, "state": "failed", "error": {"code": exc.code if isinstance(exc, MechError) else "part_incomplete"}}
        store.update_job(job.id, phase=_FINALIZE_PUBLISHED)
        rows = _rows(store, part_id)
        return _record(store, rows) if rows else {**base, "state": "failed", "error": {"code": "part_incomplete"}}


def save_part(store: Any, part_id: str, segments: list[dict[str, Any]]) -> dict[str, Any]:
    """Save revisions of the same images, with each segment's original generation provenance."""
    with _FINALIZE_LOCK:
        return _save_part(store, part_id, segments)


def _save_part(store: Any, part_id: str, segments: list[dict[str, Any]]) -> dict[str, Any]:
    record = load_part(store, part_id)
    if record["state"] != "ready":
        raise MechError("part_not_found", f"{part_id} is {record['state']}")
    rows = _rows(store, part_id)
    expected = {segment["id"] for segment in record["segments"]}
    owned = {key: value for key, value in _segment_records(store, rows).items() if key in expected}
    revisions: dict[str, int] = {}
    for _, provenance in rows:
        info = (provenance.parameters or {}).get("mech", {})
        revisions[info.get("segment")] = max(revisions.get(info.get("segment"), 0), int(info.get("revision", 0)))
    if len({segment["id"] for segment in segments}) != len(segments) or any(segment["id"] not in owned for segment in segments):
        raise MechError("invalid_mech_request", f"segments must be among {sorted(owned)} without repeats")
    checked = []
    for segment in segments:
        asset_id, original, _ = owned[segment["id"]]
        image = _load_image(store, asset_id)
        doc = segment["hardpoints"]
        if not isinstance(doc, dict) or (doc.get("width"), doc.get("height")) != (image.width, image.height):
            raise MechError("invalid_hardpoints", f"{segment['id']}: width and height must be {image.width}x{image.height} (the image size)")
        checked.append((asset_id, original, mech.validate_segment_doc(doc), image))
    for asset_id, original, doc, image in checked:
        meta = {k: v for k, v in original.items() if k not in {"revision", "hardpoints", "image_asset_id"}}
        meta["placed"] = "manual"
        _publish_segment(store, png=_png(image), info=meta, hardpoints=doc, parent=asset_id, revision=revisions.get(meta["segment"], 0) + 1,
                         image_asset_id=asset_id, job_id=None, finish_job=True)
    return load_part(store, part_id)


def inventory(store: Any, civilization: str | None = None, slot: str | None = None) -> dict[str, Any]:
    """できた部品の一覧（新しい順）。文明と枠で絞れる。"""
    grouped: dict[str, list[tuple[Any, Any]]] = {}
    for asset, provenance in _rows(store):
        info = (provenance.parameters or {}).get("mech") or {}
        if info.get("part_id"):
            grouped.setdefault(info["part_id"], []).append((asset, provenance))
    records = []
    for rows in grouped.values():
        record = _record(store, rows)
        if (record["state"] != "ready" or (civilization is not None and record["civilization"] != civilization)
                or (slot is not None and record["slot"] != slot)):
            continue
        if record.get("job_id"):
            try:
                job = store.get_job(record["job_id"])
            except KeyError:
                job = None  # A complete historical part can outlive the job.
            if job and job.phase in {_FINALIZE_STARTED, _FINALIZE_FAILED}:
                continue
        records.append(record)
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
        rendered = {action: render_motion(assembly, exported, images, action, frame["id"] == "hover") for action in todo}
        # コマは全動作の外接矩形の和に余白を付けて詰める（機体がコマの 8 割ほどを占める。元のコマは機体の可動域より広い）。
        box = sheet_box(list(rendered.values()))
        atlas["crop"] = {"x": box[0], "y": box[1], "width": box[2], "height": box[3], "source": {"width": next(iter(rendered.values()))[1], "height": next(iter(rendered.values()))[2]}}
        for action, (full, source_width, source_height) in rendered.items():
            sheet = crop_cells(full, source_width, source_height, box)
            width, height = box[2], box[3]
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
