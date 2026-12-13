"""艦船工廠の保存と書き出し。新しい素材基盤は作らず、sprite_outputs.publish と cutout をそのまま使う。

- save_hardpoints: 元の画像 asset に取り付け位置を結んで保存する（lineage の親は元の asset。画像は同じ画素）。
- export_items: 透過 PNG（平らな背景なら cut_out_background）＋ hardpoints.json ＋ 任意で sprite 用の縮小を 1 つの束にする。
素材は Asset の mime_type の表（変えない）に JSON が無いので、JSON は zip の束に入れる（sprite の出力と同じ形）。
"""

from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from . import pixelart as pa
from .cutout import cut_out_background
from .domain import AssetInput, JobRequest
from .sprite_outputs import BuiltOutputs, build_outputs, publish
from .sprite_requests import AnimationSettings, SpriteSettings
from .starship import StarshipError, hardpoints_json, validate_hardpoints

FORMATS = ("png", "json", "sprite", "sheet")
DEFAULT_SIZES = [64]
MAX_ITEMS = 24


def _load(store: Any, asset_id: str) -> tuple[Any, Image.Image]:
    try:
        asset = store.get_asset(asset_id)
        path = store.asset_path(asset_id)
    except KeyError as exc:
        raise StarshipError("asset_not_found", asset_id) from exc
    if not asset.mime_type.startswith("image/"):
        raise StarshipError("invalid_starship_request", f"{asset_id} is not an image")
    with Image.open(path) as opened:
        opened.load()
        return asset, opened.convert("RGBA")


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _request(intent: str, asset_id: str) -> JobRequest:
    return JobRequest(operation="asset.pack", intent=intent, inputs=[AssetInput(asset_id=asset_id)],
                      constraints={"starship": True})


def save_hardpoints(store: Any, asset_id: str, doc: Any) -> dict[str, Any]:
    """取り付け位置を検証して保存する。返り値は正規化した doc と、結び付けた asset（画像と束）。"""
    asset, image = _load(store, asset_id)
    normalized = validate_hardpoints(doc, asset.width or image.width, asset.height or image.height)
    built = BuiltOutputs(primary=store.asset_path(asset_id).read_bytes(), primary_name="ship.png",
                         extras={"hardpoints.json": hardpoints_json(normalized)}, report={"hardpoints": len(normalized["points"])},
                         checks=[], aseprite=None)
    result = publish(
        store, built, request=_request("Starship hardpoints", asset_id), parent_asset_ids=[asset_id],
        operation="starship.hardpoints", intent="Starship hardpoints",
        parameters={"hardpoints": normalized}, model_id="media-forge/starship",
        extra_postprocessing=["starship.hardpoints"],
    )
    return {"hardpoints": normalized, "asset_ids": result["asset_ids"], "job_id": result["job_id"]}


def load_hardpoints(store: Any, asset_id: str) -> dict[str, Any]:
    """保存済みの取り付け位置（最新）。無ければ空を返さず hardpoints_not_found。"""
    _load(store, asset_id)
    found = store.latest_derived_provenance(asset_id, "starship.hardpoints")
    doc = (found.parameters or {}).get("hardpoints") if found else None
    if not isinstance(doc, dict):
        raise StarshipError("hardpoints_not_found", asset_id)
    return {"hardpoints": doc}


def _fit(image: Image.Image, long_side: int) -> Image.Image:
    """長い辺を long_side px にする（縦横比は保つ。拡大もする）。"""
    scale = long_side / max(image.size)
    return image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)


def _sheet(images: dict[int, Image.Image]) -> tuple[Image.Image, dict[str, Any]]:
    """寸法ごとの画像を 1 行に並べた atlas と、その位置表。"""
    width = sum(i.width for i in images.values())
    height = max(i.height for i in images.values())
    sheet = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    frames, x = [], 0
    for size, image in images.items():
        sheet.paste(image, (x, 0))
        frames.append({"size": size, "x": x, "y": 0, "w": image.width, "h": image.height})
        x += image.width
    return sheet, {"image": "sheet.png", "width": width, "height": height, "frames": frames}


def _transparent(store: Any, asset_id: str, image: Image.Image) -> tuple[Image.Image, str]:
    """平らな背景を透明にする（すでに透過があれば触らない）。抜けなければそのまま返し、理由を名乗る。"""
    if image.getchannel("A").getextrema()[0] < 255:
        return image, "already_transparent"
    with tempfile.TemporaryDirectory(prefix="mf-starship-") as tmp:
        path = Path(tmp) / "ship.png"
        path.write_bytes(_png(image))
        if cut_out_background(path):
            with Image.open(path) as cut:
                cut.load()
                return cut.convert("RGBA"), "background_cut"
    return image, "background_not_flat"


def export_items(store: Any, items: list[dict[str, Any]], sizes: list[int] | None = None,
                 formats: list[str] | None = None) -> dict[str, Any]:
    """items = [{asset_id, hardpoints?}]。1 件ごとに 透過 PNG（主）＋ 束（hardpoints.json・縮小）を登録する。"""
    if not 1 <= len(items) <= MAX_ITEMS:
        raise StarshipError("invalid_starship_request", f"items must be 1..{MAX_ITEMS}")
    wanted = list(dict.fromkeys(formats or ["png", "json"]))
    if any(f not in FORMATS for f in wanted):
        raise StarshipError("invalid_starship_request", f"formats must be among {list(FORMATS)}")
    wants_sizes = "sprite" in wanted or "sheet" in wanted
    shrink = list(dict.fromkeys(sizes if sizes is not None else (DEFAULT_SIZES if wants_sizes else [])))
    if any(not isinstance(s, int) or isinstance(s, bool) or not 8 <= s <= 512 for s in shrink):
        raise StarshipError("invalid_starship_request", "sizes must be integers within 8..512 (the long side in px)")
    if "sprite" in wanted and any(s > 256 for s in shrink):
        raise StarshipError("invalid_starship_request", "formats sprite (pixel art) takes sizes up to 256")
    out: list[dict[str, Any]] = []
    for item in items:
        asset_id = item["asset_id"]
        asset, image = _load(store, asset_id)
        doc = item.get("hardpoints")
        normalized = validate_hardpoints(doc, image.width, image.height) if doc is not None else None
        cut, how = _transparent(store, asset_id, image)
        extras: dict[str, bytes] = {}
        if "json" in wanted and normalized is not None:
            extras["hardpoints.json"] = hardpoints_json(normalized)
        resized = {size: _fit(cut, size) for size in shrink}
        for size, small in resized.items():
            extras[f"ship_{size}.png"] = _png(small)
        if "sheet" in wanted and resized:
            sheet, atlas = _sheet(resized)
            extras["sheet.png"] = _png(sheet)
            extras["sheet.json"] = json.dumps(atlas, indent=2).encode("utf-8")
        if "sprite" in wanted:
            for size in shrink:
                try:
                    small = build_outputs([cut], name=f"sprite_{size}", sprite=SpriteSettings(size=size),
                                          animation=AnimationSettings(), outputs=["png"])
                except pa.PixelArtError as exc:
                    raise StarshipError("sprite_failed", f"{asset_id} {size}px: {exc}") from exc
                extras[f"sprite_{size}.png"] = small.primary
        built = BuiltOutputs(primary=_png(cut), primary_name="ship.png", extras=extras,
                             report={"transparency": how, "files": sorted(extras)}, checks=[], aseprite=None)
        result = publish(
            store, built, request=_request("Starship export", asset_id), parent_asset_ids=[asset_id],
            operation="starship.export", intent="Starship export",
            parameters={"formats": wanted, "sizes": shrink, "transparency": how,
                        "hardpoints": normalized is not None},
            model_id="media-forge/starship", extra_postprocessing=["starship.export", f"starship.{how}"],
        )
        out.append({"source_asset_id": asset_id, "png_asset_id": result["asset_ids"][0],
                    "bundle_asset_id": result["asset_ids"][1] if len(result["asset_ids"]) > 1 else None,
                    "transparency": how, "files": ["ship.png", *sorted(extras)], "job_id": result["job_id"]})
    return {"items": out}
