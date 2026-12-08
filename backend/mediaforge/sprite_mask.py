"""文で指した部分のマスクを作る（差分の版の「ここだけ描き直す」の入口）。

SAM 3 の文での検出（PCS）は、手元の ggml 版（sam3.cpp の `sam3-server`、CPU で 1 枚約 17 秒、GPU 不要）が
返す。ここは「検出の JSON → 編集に渡せる 1 枚の PNG マスク」の決定的な変換だけを持つ。モデルは動かさない。

マスクは既存の `edit_mode=masked_edit`（`editable_mask_asset_id`・同寸法の PNG）にそのまま渡す。
`masked_edit` は「描き直す場所を指す」だけで守る範囲を保証しないので、描き直した後は呼び出し側が
`restore_outside` で元の画素へ戻す（sprite-forge の `_restore_outside_mask` と同じ考え方）。
core は numpy を持たないので Pillow だけで書く。
"""

from __future__ import annotations

import base64
import json
import urllib.request
from typing import Any

from PIL import Image, ImageFilter

DETECT_TIMEOUT_SEC = 300
MAX_GROW = 32


class MaskError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def decode_detection_mask(mask: dict[str, Any]) -> Image.Image:
    """sam3-server の mask（`mask_base64` は width*height の 8bit 生バイト）を L 画像にする。"""
    try:
        width, height = int(mask["width"]), int(mask["height"])
        raw = base64.b64decode(mask["mask_base64"], validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise MaskError("invalid_detection", "mask の形が不正") from exc
    if width < 1 or height < 1 or len(raw) != width * height:
        raise MaskError("invalid_detection", "mask の大きさが寸法と合わない")
    return Image.frombytes("L", (width, height), raw)


def build_mask(detections: list[dict[str, Any]], size: tuple[int, int], *,
               grow: int = 2, feather: float = 0.0, max_instances: int | None = None) -> Image.Image:
    """検出（複数可）の和を `size` の 2 値 L マスク（255 = 描き直す所）にする。

    `grow` は外側へ広げる画素数（縁の取り残しで継ぎ目が出るのを避ける。0〜32）。
    `feather` > 0 は縁をぼかす半径（描き直しと元絵の境目をなじませる）。
    何も検出されなければ `no_detection`。空のマスクを返すと「何も描き直さない編集」が成功に見える。
    """
    if not 0 <= grow <= MAX_GROW:
        raise MaskError("invalid_grow", f"grow は 0〜{MAX_GROW}")
    picked = detections if max_instances is None else detections[:max_instances]
    if not picked:
        raise MaskError("no_detection", "指した部分が見つからない。文を変えるか score_threshold を下げる")
    union = Image.new("L", size, 0)
    for detection in picked:
        part = decode_detection_mask(detection.get("mask") or {}).resize(size, Image.Resampling.BILINEAR)
        union = Image.composite(Image.new("L", size, 255), union, part.point(lambda v: 255 if v >= 128 else 0))
    if union.getbbox() is None:
        raise MaskError("no_detection", "検出はあったがマスクが空")
    if grow:
        union = union.filter(ImageFilter.MaxFilter(2 * grow + 1))
    if feather > 0:
        union = union.filter(ImageFilter.GaussianBlur(feather))
    return union


def restore_outside(base: Image.Image, edited: Image.Image, mask: Image.Image) -> Image.Image:
    """マスクの外は元の画素へ戻す（描き直しがマスクの外へ漏れても、差分の版の他の部分は動かない）。"""
    base = base.convert("RGBA")
    edited = edited.convert("RGBA").resize(base.size, Image.Resampling.LANCZOS)
    return Image.composite(edited, base, mask.convert("L").resize(base.size))


def detect(image_path: str, text_prompt: str, *, endpoint: str, score_threshold: float = 0.5,
           timeout: float = DETECT_TIMEOUT_SEC) -> list[dict[str, Any]]:
    """loopback の sam3-server へ文での検出を頼む。`endpoint` は `http://127.0.0.1:PORT`（loopback 以外は拒否）。"""
    from urllib.parse import urlparse
    host = urlparse(endpoint).hostname
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise MaskError("endpoint_not_loopback", "sam3-server は loopback だけ")
    if not text_prompt.strip():
        raise MaskError("empty_prompt", "指す部分の文が空")
    body = json.dumps({"image_path": image_path, "text_prompt": text_prompt,
                       "score_threshold": score_threshold}).encode()
    request = urllib.request.Request(endpoint.rstrip("/") + "/detect", body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - loopback 固定
            payload = json.load(response)
    except OSError as exc:
        raise MaskError("segmenter_unavailable", f"sam3-server に届かない: {exc}") from exc
    detections = payload.get("detections")
    if not isinstance(detections, list):
        raise MaskError("invalid_detection", "detections が無い")
    return detections
