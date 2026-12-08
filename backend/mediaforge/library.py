"""Library projection for the embedded workspace.

The grid needs the origin of each asset, a readable summary, and whether the
protected-pixel guarantee held. Those facts live in provenance, so deriving them
here keeps the workspace from fetching a provenance document per card.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from .domain import Asset, Provenance
from .sprite_workspace import SPRITE_OPERATIONS, group_of as sprite_group_of

Kind = Literal["generated", "edited", "imported"]
KINDS: tuple[str, ...] = ("all", "generated", "edited", "imported")
MEDIA_KINDS: tuple[str, ...] = ("all", "image", "video", "3d", "glb", "blend")

SUMMARY_LIMIT = 80
MAX_LIMIT = 120
DEFAULT_LIMIT = 60


def classify(provenance: Provenance, asset: Asset) -> Kind:
    if provenance.operation == "asset.import":
        return "imported"
    if provenance.operation == "asset.pack":
        return "generated"
    if provenance.operation == "image.edit" or asset.parent_asset_ids:
        return "edited"
    return "generated"


def is_mask(provenance: Provenance) -> bool:
    return provenance.parameters.get("purpose") == "edit_mask"


def summarize(provenance: Provenance) -> str:
    text = " ".join(provenance.intent.split())
    return text if len(text) <= SUMMARY_LIMIT else f"{text[:SUMMARY_LIMIT]}…"


def _protected_pixel_diff(provenance: Provenance) -> int | None:
    """Surface the strict-edit guarantee when a validator actually measured it."""
    for entry in provenance.validation:
        for key in ("protected_pixel_diff", "source_pixel_diff"):
            value = entry.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


def entry(asset: Asset, provenance: Provenance) -> dict[str, Any]:
    preview_kind: str | None = None
    media_kind = "other"
    if asset.mime_type in {"image/png", "image/jpeg", "image/webp"}:
        preview_kind = "image"
        media_kind = "image"
    elif asset.mime_type.startswith("video/"):
        # 一覧に出るのは 1 枚目の静止画である。画面がそれを動くものとして
        # 扱えるよう、静止画と別の種別として名指しする。
        preview_kind = "video"
        media_kind = "video"
    elif asset.mime_type == "model/gltf-binary":
        preview_kind = "model_3d"
        media_kind = "3d"
    elif asset.mime_type == "application/x-blender":
        # List the immutable source, but never decode it in the browser.
        media_kind = "3d"
    elif (
        asset.mime_type == "application/zip"
        and provenance.operation == "asset.pack"
        and provenance.parameters.get("profile") == "3d.project.glb"
    ):
        preview_kind = "project_3d"
        media_kind = "3d"
    item: dict[str, Any] = {
        "asset_id": asset.id,
        "job_id": asset.job_id,
        "kind": classify(provenance, asset),
        "mime_type": asset.mime_type,
        "width": asset.width,
        "height": asset.height,
        "duration_sec": asset.duration_sec,
        "frame_rate": asset.frame_rate,
        "size_bytes": asset.size_bytes,
        "suggested_filename": asset.suggested_filename,
        "created_at": asset.created_at,
        "summary": summarize(provenance),
        "parent_asset_ids": list(asset.parent_asset_ids),
        "operation": provenance.operation,
        "preview_kind": preview_kind,
        "media_kind": media_kind,
        "warnings": list(provenance.warnings),
    }
    diff = _protected_pixel_diff(provenance)
    if diff is not None:
        item["protected_pixel_diff"] = diff
    if asset.mime_type == "image/png" and provenance.operation in SPRITE_OPERATIONS:
        # ゲーム素材（2D）の画面で開ける（どこで作ったものでも同じ素材の単位）。
        item["game2d"] = {"sprite_id": sprite_group_of(asset, provenance)}
    return item


def clamp_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_LIMIT
    return max(1, min(MAX_LIMIT, value))


# 一覧 1 枚につき 1 往復のサムネイル要求は、埋め込み workspace では
# 24 往復になっていた。カード用の小さな版は一覧に同梱して往復を 0 にする。
# 原寸や拡大表示は従来どおり個別要求のまま。
GRID_THUMBNAIL_MAX_SIDE = 160
MAX_INLINE_THUMBNAILS = 32


def page(
    records: list[tuple[Asset, Provenance]],
    *,
    kind: str,
    include_masks: bool,
    limit: int,
    media_kind: str = "all",
    thumbnail: Callable[[Asset], dict[str, Any] | None] | None = None,
    membership: Callable[[list[str]], dict[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Filter a fetched page, keeping pagination anchored on real asset rows.

    ``next_before`` is the oldest row that was read, not the oldest row that
    survived filtering, so a page made entirely of masks still advances.
    """
    items: list[dict[str, Any]] = []
    for asset, provenance in records:
        if is_mask(provenance) and not include_masks:
            continue
        value = entry(asset, provenance)
        if kind != "all" and value["kind"] != kind:
            continue
        format_mime = {"glb": "model/gltf-binary", "blend": "application/x-blender"}.get(media_kind)
        if format_mime and asset.mime_type != format_mime:
            continue
        if not format_mime and media_kind != "all" and value["media_kind"] != media_kind:
            continue
        if thumbnail is not None and len(items) < MAX_INLINE_THUMBNAILS:
            rendered = thumbnail(asset)
            if rendered is not None:
                value["thumbnail"] = rendered
        items.append(value)
    # 1 つの版は 2 つの資産を登録する（編集の土台の .blend と、見るための GLB）。
    # 編集を重ねると同じものが連番で並ぶので、行それぞれに「どのシーンの何版目か」
    # を持たせて、画面がまとめられるようにする。ここで畳まないのは、版が頁を
    # またいで届くためと、頁送りの錨を資産の行のままにしておくためである。
    if membership is not None and items:
        found = membership([str(value["asset_id"]) for value in items])
        for value in items:
            record = found.get(str(value["asset_id"]))
            if record is not None:
                value["scene"] = record
    exhausted = len(records) < limit
    return {
        "items": items,
        "next_before": None if exhausted else records[-1][0].created_at,
    }
