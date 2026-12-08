"""JoyAI-Image-Edit-Plus の adapter と台帳の試験（GPU・重みは使わない）。

目的: 次を機械で守る。
- 参照編集だけを受け、マスク編集・塗り足し・生成は断る（Klein と同じ仕事の 2 本目の道にしない）。
- 参照は 1〜6 枚、出力寸法は 16 の倍数。検査は重みの読み込みより前に落ちる。
- 台帳: Apache-2.0・外部（約 50GB は管理下の取得上限 32GB を超える）・手動選択のみ・ROCm。
根拠: docs/design-sprite-forge-diffusion.md、jdopensource/JoyAI-Image-Edit-Plus-Diffusers のカード。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediaforge.models.adapters import IMAGE_ADAPTERS
from worker_packs.image import worker as image_worker
from worker_packs.image.adapters import DiffusersJoyImageEditPlusAdapter, ImageEditRequest, ImageGenerationRequest

MODEL = "jdopensource/JoyAI-Image-Edit-Plus-Diffusers"


def _request(tmp_path: Path, **override) -> ImageEditRequest:
    values = dict(prompt="hit pose", source_path=tmp_path / "a.png", mask_path=None, width=512, height=512,
                  steps=30, seed=1, output_path=tmp_path / "out.png", strict_edit=False)
    values.update(override)
    return ImageEditRequest(**values)


@pytest.fixture
def adapter(tmp_path: Path) -> DiffusersJoyImageEditPlusAdapter:
    return DiffusersJoyImageEditPlusAdapter(tmp_path)


@pytest.mark.parametrize("override", [
    {"strict_edit": True}, {"mask_path": Path("m.png")}, {"edit_mode": "outpaint"}, {"edit_mode": "erase"},
])
def test_only_reference_editing_is_accepted(adapter, tmp_path, override):
    with pytest.raises(ValueError, match="reference editing only"):
        adapter.edit(_request(tmp_path, **override))


def test_reference_count_and_dimensions_are_bounded_before_loading(adapter, tmp_path):
    refs = tuple(tmp_path / f"r{i}.png" for i in range(6))
    with pytest.raises(ValueError, match="one to six"):
        adapter.edit(_request(tmp_path, reference_paths=refs))
    with pytest.raises(ValueError, match="multiples of 16"):
        adapter.edit(_request(tmp_path, width=500))
    assert adapter.pipeline is None


def test_text_to_image_is_not_this_models_job(adapter, tmp_path):
    with pytest.raises(ValueError, match="only edits"):
        adapter.generate(ImageGenerationRequest("x", 512, 512, 30, 1, tmp_path / "o.png"))


def test_device_mode_and_quantization_are_validated(tmp_path):
    with pytest.raises(ValueError):
        DiffusersJoyImageEditPlusAdapter(tmp_path, device_mode="cpu")
    with pytest.raises(ValueError):
        DiffusersJoyImageEditPlusAdapter(tmp_path, transformer_quantization="int4")


def test_catalog_entry_is_external_gated_free_and_manual_rocm():
    root = Path(image_worker.__file__).parent
    entry = {m["model_id"]: m for m in json.loads((root / "models.json").read_text())["models"]}[MODEL]
    card = {m["model_id"]: m for m in json.loads((root / "catalog.json").read_text())["models"]}[MODEL]
    assert entry["license"] == "Apache-2.0" and entry["manual_only"] is True
    assert entry["hardware_backends"] == ["rocm"] and entry["runtime_adapter"] in IMAGE_ADAPTERS
    assert entry["runtime_adapter"] in image_worker.ADAPTERS
    assert "image.multi_reference_edit" in entry["capabilities"] and "image.text_to_image" not in entry["capabilities"]
    # 約 50GB は管理下の取得上限（32,000,000,000）を超えるので外部として扱う。
    assert card["ownership"] == "external" and card["approx_download_bytes"] > 32_000_000_000
    assert card["approx_download_bytes"] == sum(w["size_bytes"] for w in entry["weights"])
    assert card["max_references"] == 6
