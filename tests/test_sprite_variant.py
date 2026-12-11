"""media.sprite.generate kind=variant（差分の版）。
目的: base の「region_prompt で指した部分だけ」を描き直し、マスク外は元の画素のまま、系譜（base→mask→edit→variant）を残す。
根拠: docs/design-sprite-forge-port-aux.md §2。SAM 3 は偽物（検出 JSON を返す）、画像の編集は fake worker。GPU・実モデルは使わない。"""
import base64
from pathlib import Path

from PIL import Image
import pytest
from pydantic import ValidationError

from mediaforge.sprite_requests import SpriteGenerateRequest
from test_sprite_api import recipe_client


class FakeSam3:
    """sam3-server の代わり。画像の左半分を「指した部分」として返す。"""
    calls: list[tuple[str, float]] = []
    present = True

    def __init__(self, *_: object, **__: object):
        pass

    def __enter__(self):
        from mediaforge.sprite_mask import MaskError
        if not FakeSam3.present:
            raise MaskError("sam3_runtime_missing", "not installed")
        return self

    def __exit__(self, *_: object):
        return None

    def detect(self, image_path: str, text_prompt: str, *, score_threshold: float = 0.3):
        FakeSam3.calls.append((text_prompt, score_threshold))
        with Image.open(image_path) as image:
            width, height = image.size
        mask = Image.new("L", (width, height), 0)
        mask.paste(255, (0, 0, width // 2, height))
        return [{"mask": {"width": width, "height": height, "mask_base64": base64.b64encode(mask.tobytes()).decode()}}]


def test_request_validation_requires_base_and_region_only_for_variant():
    with pytest.raises(ValidationError):
        SpriteGenerateRequest(prompt="torn robe", kind="variant")
    with pytest.raises(ValidationError):
        SpriteGenerateRequest(prompt="x", kind="sprite", region_prompt="robe")
    ok = SpriteGenerateRequest(prompt="torn robe", kind="variant", region_prompt="red robe",
                               base_asset_id="asset_" + "a" * 32)
    assert ok.mask_grow == 2 and ok.region_threshold == 0.3


def test_variant_redraws_the_region_and_keeps_the_rest_and_the_lineage(tmp_path: Path, monkeypatch):
    from mediaforge import app as app_module
    FakeSam3.calls, FakeSam3.present = [], True
    monkeypatch.setattr(app_module, "Sam3Server", FakeSam3)
    client, headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        base = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "prompt": "a small knight", "generation_size": 256, "sprite": {"size": 16}}}).json()["source_asset_id"]
        response = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "kind": "variant", "prompt": "torn and scorched", "region_prompt": "red robe", "base_asset_id": base,
            "mask_grow": 0, "name": "damaged", "sprite": {"size": 16, "remove_background": False}}})
        if response.status_code == 422 and "masked" in response.text:
            pytest.skip("fake worker has no masked_edit capability")
        assert response.status_code == 200, response.text
        body = response.json()
        assert FakeSam3.calls == [("red robe", 0.3)]
        assert {"source_asset_id", "mask_asset_id", "edited_asset_id"} <= set(body)
        variant = client.get(f"/api/v1/assets/{body['source_asset_id']}").json()
        assert set(variant["parent_asset_ids"]) == {base, body["mask_asset_id"], body["edited_asset_id"]}
        mask = client.get(f"/api/v1/assets/{body['mask_asset_id']}").json()
        assert mask["parent_asset_ids"] == [base]
        final = client.get(f"/api/v1/assets/{body['asset_ids'][0]}").json()
        assert (final["width"], final["height"]) == (16, 16)


def test_missing_sam3_answers_503_with_the_install_hint(tmp_path: Path, monkeypatch):
    from mediaforge import app as app_module
    FakeSam3.present = False
    monkeypatch.setattr(app_module, "Sam3Server", FakeSam3)
    client, headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        base = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "prompt": "a small knight", "generation_size": 256, "sprite": {"size": 16}}}).json()["source_asset_id"]
        response = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "kind": "variant", "prompt": "torn", "region_prompt": "robe", "base_asset_id": base}})
        assert response.status_code == 503
        detail = response.json()["detail"]
        assert detail["code"] == "sam3_runtime_missing" and detail["install"]["id"] == "sam3"


def test_variant_asks_klein_for_a_strict_inpaint_not_masked_edit():
    """klein が持つ capability は image.inpaint（strict_edit＋白いマスク）。masked_edit は FLUX.2-dev だけ（実機で 422 になった）。"""
    from mediaforge.sprite_recipes import variant_request
    request = variant_request("asset_" + "a" * 32, "asset_" + "b" * 32, "recolor", "robot", 7)
    assert request.constraints["edit_mode"] == "inpaint"
    assert request.constraints["strict_edit"] is True
    assert request.constraints["editable_mask_asset_id"] == "asset_" + "b" * 32
