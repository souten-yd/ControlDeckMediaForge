"""SpriteKiln（YAML の 3D モデル → ドット絵）の裏方と `media.sprite.model` の試験。
目的: ホストのパス・YAML 爆弾・過大な量を実行前に断ること、エラーが line/column つきで返ること、
CC0 の例が CPU だけで同じ画素に描けること、出力が既存の形（配列形 Aseprite JSON・anchor の pivot・zip）に載ること。
専用 venv（./mf.sh env build spritekiln）が無い環境では実行の試験だけ飛ばす。権利留保の見本は同梱しない。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import pytest

from mediaforge import sprite_model
from test_host_execution import host_client

needs_kiln = pytest.mark.skipif(not sprite_model.PYTHON.is_file(), reason="./mf.sh env build spritekiln が未実行")
KNIGHT = (sprite_model.EXAMPLES_DIR / "knight.yaml").read_text(encoding="utf-8")


def test_vendored_examples_are_cc0_only() -> None:
    names = {p.name for p in sprite_model.EXAMPLES_DIR.glob("*.yaml")}
    assert names == {"knight.yaml", "gargula.yaml"}  # templar・huntress・mine（LicenseRef-Showcase）は入れない
    assert "CC0" in (sprite_model.EXAMPLES_DIR / "NOTICE.mediaforge").read_text(encoding="utf-8")


@needs_kiln
@pytest.mark.parametrize("bad", [
    "spritekiln: 1\nname: x\npalette: /etc/passwd\n",
    "spritekiln: 1\nname: x\nextends: ../../secret\n",
    "spritekiln: 1\nname: x\nuse:\n  - {kit: ../k}\n",
    "spritekiln: 1\nname: x\nreview: {background: floor.png}\n",
    "spritekiln: 1\nname: x\na: &a [1]\nb: *a\n",
    "spritekiln: 1\nname: ../x\n",
    "spritekiln: 1\nname: x\nsize: 4000\n",
    "spritekiln: 1\nname: x\nanimations: {walk: {frames: 5000}}\n",
])
def test_unsafe_or_oversized_yaml_is_refused_before_running(bad: str) -> None:
    reply = sprite_model.validate(bad)
    assert reply["ok"] is False and reply["errors"][0]["message"]


@needs_kiln
def test_validate_reports_line_and_column_and_accepts_knight() -> None:
    assert sprite_model.validate(KNIGHT)["ok"] is True
    broken = sprite_model.validate("spritekiln: 1\nname: x\nmaterials: {a: [\n")
    assert broken["ok"] is False
    assert broken["errors"][0]["line"] == 4 and broken["errors"][0]["column"] == 1


def test_oversized_yaml_is_refused() -> None:
    with pytest.raises(sprite_model.ModelInvalid):
        sprite_model._prepare("a: " + "x" * (sprite_model.MAX_YAML_BYTES + 1), Path("/nonexistent"))


@needs_kiln
def test_example_bare_name_resolves() -> None:
    """目的: OpenCode から `example:"knight"` と名前だけ渡して失敗した実害の再発防止（根拠: 実機の失敗）。
    名前だけで example:/template:/kit: に解決し、曖昧・未知は一覧つきのエラーにする。"""
    assert sprite_model.examples("knight")["name"] == "example:knight"
    assert sprite_model.examples("humanoid")["name"] == "template:humanoid"
    with pytest.raises(sprite_model.ModelInvalid, match="choose from"):
        sprite_model.examples("no_such_thing")
    with pytest.raises(sprite_model.ModelInvalid, match="choose from"):
        sprite_model.examples("../../etc/passwd")


@needs_kiln
def test_schema_and_examples() -> None:
    assert "json_schema" in sprite_model.schema()
    assert "Spec reference" in sprite_model.schema("spec")["text"]
    assert "example:knight" in sprite_model.examples()["examples"]
    assert sprite_model.examples("example:knight")["yaml"] == KNIGHT
    with pytest.raises(sprite_model.ModelInvalid):
        sprite_model.examples("example:../../etc/passwd")


@needs_kiln
def test_render_knight_is_deterministic_and_rides_the_existing_output_stage(tmp_path: Path) -> None:
    client, headers, _ = host_client(tmp_path)
    body = {"op": "render", "yaml": KNIGHT, "animations": ["idle"], "directions": ["s", "e"], "size": 32,
            "name": "knight", "outputs": ["sheet", "gif"]}
    with client:
        first = client.post("/addon/v1/agent/sprite/model", json={"input": body}, headers=headers)
        assert first.status_code == 200, first.text
        reply = first.json()
        second = client.post("/api/v1/sprite/model", json=body).json()
        a = client.get(f"/api/v1/assets/{reply['asset_ids'][0]}").json()
        b = client.get(f"/api/v1/assets/{second['asset_ids'][0]}").json()
        assert a["sha256"] == b["sha256"] and a["width"] == 32 * 6 and a["height"] == 32 * 2
        bundle = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/assets/{reply['asset_ids'][1]}/content").content))
        members = set(bundle.namelist())
        assert {"knight.json", "knight_normal.png", "knight_emissive.png", "qa.json"} <= members
        sheet = json.loads(bundle.read("knight.json"))
        assert isinstance(sheet["frames"], list) and sheet["frames"][0]["filename"] == "idle_s_0"
        pivot = sheet["meta"]["slices"][0]
        assert pivot["name"] == "anchor" and isinstance(pivot["keys"][0]["pivot"]["x"], int)
        assert {t["name"] for t in sheet["meta"]["frameTags"]} == {"idle_s", "idle_e"}
        assert "sockets" in json.dumps(sheet["spritekiln"])
        provenance = client.get(f"/api/v1/assets/{reply['asset_ids'][0]}/provenance").json()
        assert provenance["operation"] == "sprite.model" and "model.spritekiln" in provenance["postprocessing"]


@needs_kiln
def test_review_returns_numbers_and_bad_requests_are_422(tmp_path: Path) -> None:
    client, headers, _ = host_client(tmp_path)
    with client:
        review = client.post("/api/v1/sprite/model", json={"op": "review", "yaml": KNIGHT, "directions": ["s"]})
        assert review.status_code == 200, review.text
        assert "L*" in review.json()["text"] and review.json()["report"]
        for body in ({"op": "render"}, {"op": "bogus"}, {"op": "validate", "yaml": "/etc/passwd"},
                     {"op": "render", "yaml": KNIGHT, "directions": ["up"]}):
            assert client.post("/addon/v1/agent/sprite/model", json={"input": body}, headers=headers).status_code == 422


@needs_kiln
def test_side_fish_template_is_listed_and_is_a_valid_standalone_spec() -> None:
    """目的: MediaForge が同梱する側面の魚のテンプレート（背骨の進行波・二股の尾びれ）が examples に出て、
    名前だけでも引け、vendor（CC0 の例）とは別の扱いで、書き換えずに通る YAML であること。"""
    listed = sprite_model.examples()["examples"]
    assert listed["mediaforge:side-fish"].startswith("MediaForge template: ")
    assert not (sprite_model.EXAMPLES_DIR / "side-fish.yaml").exists()  # vendor に混ぜない
    assert sprite_model.examples("side-fish")["name"] == "mediaforge:side-fish"
    text = sprite_model.examples("mediaforge:side-fish")["yaml"]
    assert "tailfin_up" in text and "swim_school" in text and "view: side" in text
    if sprite_model.PYTHON.is_file():
        assert sprite_model.validate(text)["ok"]


def test_compare_request_needs_a_reference_and_yaml() -> None:
    """目的: op=compare は参照画像の asset と YAML が要る（実行前に断る）。比率補正は既定で入る。"""
    from pydantic import ValidationError
    from mediaforge.sprite_requests import SpriteModelRequest

    ok = SpriteModelRequest.model_validate({"op": "compare", "yaml": "x: 1", "reference_asset_id": "asset_" + "0" * 32})
    assert ok.pitch_correction is True and ok.direction == "e"
    for bad in ({"op": "compare", "yaml": "x: 1"}, {"op": "compare", "reference_asset_id": "asset_" + "0" * 32},
                {"op": "compare", "yaml": "x: 1", "reference_asset_id": "/etc/passwd"},
                {"op": "compare", "yaml": "x: 1", "reference_asset_id": "asset_" + "0" * 32, "animations": ["a", "b"]}):
        with pytest.raises(ValidationError):
            SpriteModelRequest.model_validate(bad)


@needs_kiln
def test_compare_side_view_without_pitch_correction_returns_a_sheet_and_iou(tmp_path: Path) -> None:
    """目的: 側面図用に比率補正を切って参照と比べられる。比較シートが asset になり、IoU・所見が返り、補正の有無で
    結果が変わる（スイッチが本当に spritekiln へ届いている）。側面の魚の spec でも通る。"""
    from PIL import Image
    from test_sprite_api import make_assets

    client, _, _ = host_client(tmp_path)
    with client:
        (reference,) = make_assets(client, 1)
        results = {}
        for corrected in (True, False):
            # 傾きのあるカメラの spec（knight・正面 s）では補正が効く。側面の spec（side-fish）は傾き 0 で補正の対象外。
            response = client.post("/api/v1/sprite/model", json={
                "op": "compare", "yaml": KNIGHT, "reference_asset_id": reference, "direction": "s",
                "animations": ["idle"], "frame": 0, "pitch_correction": corrected, "name": "knight"})
            assert response.status_code == 200, response.text
            results[corrected] = response.json()
        for corrected, reply in results.items():
            assert isinstance(reply["iou"], float) and reply["notes"]
            meta = client.get(f"/api/v1/assets/{reply['asset_ids'][0]}").json()
            assert meta["parent_asset_ids"] == [reference] and meta["mime_type"] == "image/png"
            provenance = client.get(f"/api/v1/assets/{reply['asset_ids'][0]}/provenance").json()
            assert provenance["operation"] == "sprite.model.compare"
            assert provenance["parameters"]["pitch_correction"] is corrected
        assert "no pitch correction" in results[False]["notes"] and "no pitch correction" not in results[True]["notes"]
        fish = sprite_model.examples("mediaforge:side-fish")["yaml"]  # 側面の spec でも通る（補正は元から無い）
        side = client.post("/api/v1/sprite/model", json={
            "op": "compare", "yaml": fish, "reference_asset_id": reference, "direction": "e", "pitch_correction": False})
        assert side.status_code == 200, side.text
        missing = client.post("/api/v1/sprite/model", json={
            "op": "compare", "yaml": fish, "reference_asset_id": "asset_" + "0" * 32})
        assert missing.status_code == 422
