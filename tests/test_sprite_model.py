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
