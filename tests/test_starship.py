"""艦船工廠の純粋な部分（docs/design-starship-foundry.md §3〜§6）。

目的: カタログが契約どおりで、指示文が決定論で、取り付け位置の検証が境界で正しく止まり、
      SF 原画プリセットの backend への移設（§6a）が旧 TS とバイト一致し、ship の様式の不具合（§6b）が直っていること。
根拠: 設計書 §3（カタログ）・§5（hardpoints）・§6（統廃合の条件）。GPU・サーバー・ネットは使わない。
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mediaforge import starship
from mediaforge.sprite_recipes import SpriteRecipeError, generate_request, keep_for, style_for
from mediaforge.starship import StarshipError

ROOT = Path(__file__).parents[1]
TS_FILE = ROOT / "frontend/src/game2d-concept.tsx"
FIXTURE = json.loads((ROOT / "tests/fixtures/starship/concept_briefs.json").read_text(encoding="utf-8"))

# 作品名・企業名・艦名（連想させる語を含む）。独自の設計思想として書く決まり（設計書 §2）。
FORBIDDEN = ("star wars", "star trek", "gundam", "yamato", "galactic heroes", "银河", "銀河英雄", "ガンダム", "ヤマト", "enterprise",
             "starfleet", "death star", "star destroyer", "imperial star", "klingon", "romulan", "borg", "stargate", "battlestar",
             "macross", "warhammer", "space marine", "mass effect", "babylon", "nacelle", "saucer", "tie fighter")


# ── カタログ ─────────────────────────────────────────────────────────────
def test_the_catalog_has_the_designed_shape():
    value = starship.catalog()
    assert [f["id"] for f in value["factions"]][:8] == [
        "imperial", "federation", "dictatorship", "advanced", "bio", "precursor", "pirate", "machine"]
    assert len(value["factions"]) == 19
    assert [c["id"] for c in value["classes"]] == ["corvette", "destroyer", "cruiser", "battleship", "carrier", "dreadnought"]
    assert [v["id"] for v in value["views"]] == ["three_quarter", "top_down", "side"]
    lengths = [c["length_m"] for c in value["classes"]]
    assert lengths == sorted(lengths)
    for item in [*value["factions"], *value["classes"], *value["views"]]:
        assert item["label"]["ja"] and item["label"]["en"]
    for faction in value["factions"]:
        assert faction["doctrine"]["ja"] and faction["doctrine"]["en"] and len(faction["palette"]) >= 2


def test_the_catalog_names_no_existing_work_or_company():
    text = ((ROOT / "creative/starship.json").read_text(encoding="utf-8") + (ROOT / "creative/civilizations.json").read_text(encoding="utf-8")).lower()
    assert [word for word in FORBIDDEN if re.search(r"\b" + re.escape(word) + r"\b", text)] == []


# 艦の指示文は文明の目録へ移しても 1 文字も変えない（画像の再現性・既存の艦隊との揃いのため）。
def test_the_civilization_catalog_is_valid_and_ship_prompts_are_unchanged():
    items = starship.civilizations()
    ids = [c["id"] for c in items]
    assert len(set(ids)) == len(ids) and len(ids) == 19
    assert {c["group"] for c in items} == {"human", "future", "ancient", "alien"}
    for c in items:
        assert c["motifs"] and c["mech_prompt"] and c["ship_prompt"] and len(c["palette"]) == 3 and c["emissive"]
    old = json.loads((ROOT / "tests/fixtures/starship/original_faction_prompts.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in items}
    assert list(old) == ids[:8]
    for faction_id, prompt in old.items():
        assert by_id[faction_id]["ship_prompt"] == prompt
        assert next(f for f in starship.catalog()["factions"] if f["id"] == faction_id)["prompt"] == prompt
    assert {f["group"] for f in starship.catalog()["factions"]} == {"human", "future", "ancient", "alien"}
    assert [f["id"] for f in starship.catalog()["factions"]] == ids  # 艦の勢力は目録から作る（重複を持たない）


def test_a_catalog_naming_an_unknown_civilization_is_refused(tmp_path, monkeypatch):
    broken = json.loads((ROOT / "creative/starship.json").read_text(encoding="utf-8"))
    broken["factions"].append("nowhere")
    path = tmp_path / "starship.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    monkeypatch.setattr(starship, "CATALOG_PATH", path)
    starship._catalog_model.cache_clear()
    try:
        with pytest.raises(StarshipError) as error:
            starship.catalog()
        assert error.value.code == "starship_catalog_invalid"
    finally:
        starship._catalog_model.cache_clear()


def test_the_catalog_returned_is_a_copy():
    first = starship.catalog()
    first["factions"].clear()
    assert len(starship.catalog()["factions"]) == 19


def test_a_broken_catalog_is_refused_not_served(tmp_path, monkeypatch):
    broken = json.loads((ROOT / "creative/starship.json").read_text(encoding="utf-8"))
    broken["classes"].append(broken["classes"][0])  # id の重複
    path = tmp_path / "starship.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    monkeypatch.setattr(starship, "CATALOG_PATH", path)
    starship._catalog_model.cache_clear()
    try:
        with pytest.raises(StarshipError) as error:
            starship.catalog()
        assert error.value.code == "starship_catalog_invalid"
    finally:
        monkeypatch.undo()
        starship._catalog_model.cache_clear()


def test_every_view_size_fits_the_image_envelope():
    for view in starship.catalog()["views"]:
        assert 256 <= view["width"] <= 2048 and 256 <= view["height"] <= 2048
        assert view["width"] % 16 == 0 and view["height"] % 16 == 0
    sizes = {v["id"]: (v["width"], v["height"]) for v in starship.catalog()["views"]}
    assert sizes["top_down"][0] < sizes["top_down"][1]  # 艦首を上にした縦長
    assert sizes["side"][0] > sizes["side"][1]


# ── brief ────────────────────────────────────────────────────────────────
def test_a_brief_is_deterministic_and_carries_all_three_choices():
    first = starship.brief("pirate", "carrier", "side")
    assert first == starship.brief("pirate", "carrier", "side")
    catalog = starship.catalog()
    pirate = next(f for f in catalog["factions"] if f["id"] == "pirate")
    assert pirate["prompt"] in first["prompt"]
    assert "fleet carrier" in first["prompt"] and "bow pointing to the right" in first["prompt"]
    assert (first["width"], first["height"]) == (1344, 768)
    assert first != starship.brief("pirate", "carrier", "top_down")
    assert starship.brief("pirate", "carrier", "top_down")["height"] == 1344


def test_extra_is_appended_trimmed_and_bounded():
    plain = starship.brief("bio", "cruiser", "three_quarter")["prompt"]
    extended = starship.brief("bio", "cruiser", "three_quarter", "  red stripe  ")["prompt"]
    assert extended == f"{plain} Additional direction: red stripe"
    assert starship.brief("bio", "cruiser", "three_quarter", "   ")["prompt"] == plain
    starship.brief("bio", "cruiser", "three_quarter", "x" * 1500)
    with pytest.raises(StarshipError) as error:
        starship.brief("bio", "cruiser", "three_quarter", "x" * 1501)
    assert error.value.code == "invalid_starship_request"


@pytest.mark.parametrize("args,code", [
    (("nope", "cruiser", "side"), "unknown_faction"),
    (("bio", "nope", "side"), "unknown_ship_class"),
    (("bio", "cruiser", "nope"), "unknown_view"),
    (("Bio", "cruiser", "side"), "invalid_starship_request"),
    (("bio; drop", "cruiser", "side"), "invalid_starship_request"),
])
def test_a_brief_rejects_unknown_or_malformed_ids(args, code):
    with pytest.raises(StarshipError) as error:
        starship.brief(*args)
    assert error.value.code == code


def test_every_combination_makes_a_brief_within_the_job_limit():
    catalog = starship.catalog()
    for f in catalog["factions"]:
        for c in catalog["classes"]:
            for v in catalog["views"]:
                assert 200 < len(starship.brief(f["id"], c["id"], v["id"], "x" * 1500)["prompt"]) < 8000


# ── fleet ────────────────────────────────────────────────────────────────
def test_fleet_requests_are_one_job_per_ship_with_seed_plus_index():
    items = starship.fleet_requests("machine", ["corvette", "dreadnought"], "top_down", count=3, seed=100)
    assert [(i.ship_class, i.index, i.seed) for i in items] == [
        ("corvette", 0, 100), ("corvette", 1, 101), ("corvette", 2, 102),
        ("dreadnought", 0, 103), ("dreadnought", 1, 104), ("dreadnought", 2, 105)]
    for item in items:
        request = item.request
        assert request.operation == "image.generate" and request.local_only is True
        assert request.constraints["seed"] == item.seed
        assert (request.constraints["width"], request.constraints["height"]) == (768, 1344)
        assert request.constraints["starship"]["ship_class"] == item.ship_class
    assert items == starship.fleet_requests("machine", ["corvette", "dreadnought"], "top_down", count=3, seed=100)


def test_model_policy_is_auto_unless_a_model_is_named():
    auto = starship.fleet_requests("bio", ["cruiser"], "side")[0].request
    assert (auto.model_policy, auto.model_id) == ("auto", None)
    manual = starship.fleet_requests("bio", ["cruiser"], "side", model_id="Tongyi-MAI/Z-Image-Turbo")[0].request
    assert (manual.model_policy, manual.model_id) == ("manual", "Tongyi-MAI/Z-Image-Turbo")


def test_fleet_views_are_fitted_into_the_model_limits_not_hardcoded():
    """目録の views（1344×768・768×1344）は Klein 4B の生成上限（1024²・max_pixels 1,048,576）を超え、全件 resource_limit になった。"""
    klein = {"max_width": 1024, "max_height": 1024, "max_pixels": 1024 * 1024, "multiple_of": 16}
    for view, ratio in (("side", 1344 / 768), ("three_quarter", 1344 / 768), ("top_down", 768 / 1344)):
        for item in starship.fleet_requests("machine", ["corvette"], view, seed=1, envelope=klein):
            width, height = item.request.constraints["width"], item.request.constraints["height"]
            assert width <= 1024 and height <= 1024 and width * height <= 1024 * 1024 and width % 16 == height % 16 == 0
            assert abs(width / height - ratio) < 0.03  # 縦横比は保つ
    assert (starship.brief("pirate", "carrier", "top_down", envelope=klein)["width"], starship.brief("pirate", "carrier", "top_down", envelope=klein)["height"]) == (576, 1024)
    # 広い上限のモデルなら縮めない。envelope を渡さないときは目録のまま（既存の応答を変えない）
    wide = {"max_width": 2048, "max_height": 2048, "max_pixels": 2048 * 2048, "multiple_of": 16}
    assert starship.fleet_requests("machine", ["corvette"], "side", envelope=wide)[0].request.constraints["width"] == 1344
    assert starship.fleet_requests("machine", ["corvette"], "side")[0].request.constraints["width"] == 1344
    # 上限が変われば答えも変わる（決め打ちの 1024 ではない）
    narrow = {"max_width": 640, "max_height": 640, "max_pixels": 640 * 640, "multiple_of": 16}
    assert starship.fleet_requests("machine", ["corvette"], "side", envelope=narrow)[0].request.constraints["width"] <= 640


@pytest.mark.parametrize("kwargs", [
    {"classes": []}, {"classes": ["cruiser", "cruiser"]}, {"classes": ["cruiser"] * 7},
    {"classes": ["warp"]}, {"count": 0}, {"count": 5}, {"seed": -1}, {"view": "up"}, {"faction": "x"},
])
def test_fleet_requests_reject_out_of_range_input(kwargs):
    base = {"faction": "bio", "classes": ["cruiser"], "view": "side", "count": 1}
    with pytest.raises(StarshipError):
        starship.fleet_requests(**{**base, **kwargs})


def test_an_omitted_seed_draws_a_different_fleet_each_time_and_reports_the_seeds():
    first = starship.fleet_requests("bio", ["cruiser"], "side")
    seeds = {starship.fleet_requests("bio", ["cruiser"], "side")[0].seed for _ in range(8)} | {first[0].seed}
    assert len(seeds) > 1
    assert first[0].request.constraints["seed"] == first[0].seed
    assert starship.fleet_requests("bio", ["cruiser"], "side", seed=first[0].seed)[0].request == first[0].request


def test_the_largest_fleet_is_six_classes_of_four():
    catalog = starship.catalog()
    items = starship.fleet_requests("bio", [c["id"] for c in catalog["classes"]], "side", count=4)
    assert len(items) == 24


# ── hardpoints ───────────────────────────────────────────────────────────
def doc(**over):
    value = {"version": 1, "width": 100, "height": 50, "bow": [99, 25],
             "points": [{"id": "t1", "kind": "turret", "x": 0, "y": 0, "angle": 0, "size": 24, "arc": 270}]}
    value.update(over)
    return value


def test_a_valid_document_is_normalized():
    out = starship.validate_hardpoints(doc(points=[
        {"id": "t1", "kind": "turret", "x": 10.456, "y": 20, "angle": -90, "size": 24},
        {"id": "e1", "kind": "engine", "x": 1, "y": 2, "angle": 720.5, "size": 40}]), 100, 50)
    t1, e1 = out["points"]
    assert (t1["x"], t1["angle"], t1["arc"]) == (10.46, 270, 360)  # 小数 2 桁・角度は 0〜359 の整数・turret の arc の既定
    assert (e1["angle"], "arc" in e1) == (1, False)  # 720.5 → 四捨五入 721 → 1
    assert starship.validate_hardpoints(out, 100, 50) == out       # 正規化は冪等
    assert starship.hardpoints_json(out) == starship.hardpoints_json(out)


@pytest.mark.parametrize("x,y,ok", [(0, 0, True), (99, 49, True), (99.01, 49, False), (-0.01, 0, False), (50, 49.01, False), (100, 10, False)])
def test_coordinates_may_reach_the_last_pixel_but_not_leave_the_image(x, y, ok):
    value = doc(points=[{"id": "a", "kind": "light", "x": x, "y": y}])
    if ok:
        starship.validate_hardpoints(value, 100, 50)
    else:
        with pytest.raises(StarshipError) as error:
            starship.validate_hardpoints(value, 100, 50)
        assert error.value.code == "hardpoint_out_of_image"


def test_the_bow_must_be_inside_the_image():
    with pytest.raises(StarshipError) as error:
        starship.validate_hardpoints(doc(bow=[100, 25]), 100, 50)
    assert error.value.code == "hardpoint_out_of_image"


def test_point_count_is_bounded_at_64():
    def many(n):
        return doc(points=[{"id": f"p{i}", "kind": "light", "x": 1, "y": 1} for i in range(n)])
    assert len(starship.validate_hardpoints(many(64), 100, 50)["points"]) == 64
    assert len(starship.validate_hardpoints(many(0), 100, 50)["points"]) == 0
    with pytest.raises(StarshipError):
        starship.validate_hardpoints(many(65), 100, 50)


@pytest.mark.parametrize("size,ok", [(1, True), (512, True), (0.99, False), (513, False)])
def test_size_range_is_1_to_512(size, ok):
    value = doc(points=[{"id": "a", "kind": "engine", "x": 1, "y": 1, "size": size}])
    if ok:
        starship.validate_hardpoints(value, 100, 50)
    else:
        with pytest.raises(StarshipError):
            starship.validate_hardpoints(value, 100, 50)


@pytest.mark.parametrize("arc,kind,ok", [
    (0, "turret", True), (360, "missile", True), (361, "turret", False), (-1, "turret", False), (90, "engine", False)])
def test_arc_is_0_to_360_and_only_for_turret_and_missile(arc, kind, ok):
    value = doc(points=[{"id": "a", "kind": kind, "x": 1, "y": 1, "arc": arc}])
    if ok:
        starship.validate_hardpoints(value, 100, 50)
    else:
        with pytest.raises(StarshipError):
            starship.validate_hardpoints(value, 100, 50)


@pytest.mark.parametrize("bad", [
    {"id": "a b", "kind": "light", "x": 1, "y": 1},          # id に空白
    {"id": "", "kind": "light", "x": 1, "y": 1},
    {"id": "a" * 33, "kind": "light", "x": 1, "y": 1},
    {"id": "a", "kind": "laser", "x": 1, "y": 1},            # 未知の kind
    {"id": "a", "kind": "light", "x": "1", "y": 1},          # 文字列の座標
    {"id": "a", "kind": "light", "x": True, "y": 1},         # bool
    {"id": "a", "kind": "light", "x": float("nan"), "y": 1},
    {"id": "a", "kind": "light", "x": 1, "y": 1, "color": "red"},  # 未知のキー
])
def test_malformed_points_are_refused(bad):
    with pytest.raises(StarshipError) as error:
        starship.validate_hardpoints(doc(points=[bad]), 100, 50)
    assert error.value.code == "invalid_hardpoints"


def test_duplicate_ids_size_mismatch_and_wrong_shapes_are_refused():
    twice = doc(points=[{"id": "a", "kind": "light", "x": 1, "y": 1}, {"id": "a", "kind": "light", "x": 2, "y": 2}])
    with pytest.raises(StarshipError) as error:
        starship.validate_hardpoints(twice, 100, 50)
    assert error.value.code == "duplicate_hardpoint_id"
    with pytest.raises(StarshipError) as error:
        starship.validate_hardpoints(doc(), 101, 50)
    assert error.value.code == "hardpoints_size_mismatch"
    for wrong in (None, [], "x", doc(version=2), {**doc(), "extra": 1}, doc(bow=[1]), doc(width=0)):
        with pytest.raises(StarshipError):
            starship.validate_hardpoints(wrong, 100, 50)
    with pytest.raises(StarshipError):
        starship.validate_hardpoints(doc(), 0, 50)


# ── §6a SF 原画プリセットの移設 ───────────────────────────────────────────
def test_concept_briefs_match_the_old_frontend_byte_for_byte_for_all_7_by_4():
    """期待値は移す前の game2d-concept.tsx を node で実行して取った（tests/fixtures/starship/concept_briefs.json）。"""
    kinds = {key.split("/")[0] for key in FIXTURE}
    assert len(kinds) == 7 and len(FIXTURE) == 28
    for key, expected in FIXTURE.items():
        kind, stage = key.split("/")
        assert starship.concept_brief(kind, stage) == expected, key
        assert starship.concept_brief(kind, stage, "  extra line \n") == expected + "\nextra line", key


def test_concept_catalog_serves_the_same_texts_to_the_screen():
    concepts = starship.catalog()["concepts"]
    assert concepts["stages"] == ["original", "profile", "contact", "pass"] and concepts["extra_join"] == "\n"
    assert len(concepts["items"]) == 7
    for item in concepts["items"]:
        for stage, text in item["briefs"].items():
            assert text == FIXTURE[f"{item['id']}/{stage}"]


def test_concept_brief_rejects_unknown_kind_stage_and_long_extra():
    for args in (("x", "original"), ("relay", "x")):
        with pytest.raises(StarshipError):
            starship.concept_brief(*args)
    with pytest.raises(StarshipError):
        starship.concept_brief("relay", "original", "x" * 1501)


@pytest.mark.skipif(shutil.which("node") is None or not TS_FILE.exists()
                    or "const originals = {" not in TS_FILE.read_text(encoding="utf-8"),
                    reason="the screen no longer holds the originals (moved to creative/concepts.json), or node is missing")
def test_the_live_frontend_still_agrees_with_the_backend_while_it_holds_the_originals(tmp_path):
    script = tmp_path / "extract.cjs"
    script.write_text(r'''
const fs = require("fs");
const src = fs.readFileSync(process.argv[2], "utf8");
const a = src.indexOf("const originals = {"), b = src.indexOf("function briefFor"), e = src.indexOf("\n}\n", b) + 3;
const code = src.slice(a, e).replace(/\} as const;/g, "};").replace(/^type .*$/mg, "").replace(/^const stages = .*$/mg, "")
  .replace("function briefFor(kind: Subject, stage: Stage): string", "function briefFor(kind, stage)");
const { originals, briefFor } = new Function(code + "\nreturn {originals, briefFor};")();
const out = {};
for (const k of Object.keys(originals)) for (const s of ["original", "profile", "contact", "pass"]) out[k + "/" + s] = briefFor(k, s);
process.stdout.write(JSON.stringify(out));
''', encoding="utf-8")
    result = subprocess.run(["node", str(script), str(TS_FILE)], capture_output=True, text=True, timeout=30, check=True)
    live = json.loads(result.stdout)
    assert live == FIXTURE


# ── §6b/§6c ship の様式と subject ────────────────────────────────────────
def test_ship_is_drawn_in_the_object_style_not_the_character_style():
    assert "full body" in style_for("character")
    for subject in ("ship", "object"):
        text = style_for(subject)
        assert "one object centered, whole object visible" in text and "character" not in text and "full body" not in text
    assert style_for("ship") == style_for("object")
    assert "ship" in keep_for("ship") and "character" not in keep_for("ship")
    # 既存の 3 つの文面は変えない
    assert style_for("character").startswith("Pixel art game sprite") and "one character centered, full body" in style_for("character")
    with pytest.raises(SpriteRecipeError):
        style_for("planet")


def test_the_workspace_ship_prompt_before_and_after_the_fix():
    """直す前: generate_request(prompt, seed, side) は既定の人物の様式。直した後: 題材の様式。差を固定する。"""
    from mediaforge.sprite_workspace import STYLE_SUBJECT, SUBJECT_HINT
    prompt = f"{SUBJECT_HINT['ship']}: a small scout"
    before = generate_request(prompt, 1, 1024).intent
    after = generate_request(prompt, 1, 1024, STYLE_SUBJECT["ship"]).intent
    assert "one character centered, full body" in before          # 不具合: 船が人物の様式で描かれていた
    assert "one object centered, whole object visible" in after and "character" not in after and "full body" not in after
    assert before.replace("one character centered, full body", "one object centered, whole object visible") == after
    assert STYLE_SUBJECT == {"ship": "ship", "character": "character", "prop": "object", "effect": "effect"}
    assert generate_request("x", 1, 1024, STYLE_SUBJECT["character"]).intent == generate_request("x", 1, 1024).intent


def test_the_sprite_subject_accepts_ship_and_keeps_the_old_values():
    from mediaforge.sprite_requests import SpriteAnimateRequest, SpriteGenerateRequest
    for model, extra in ((SpriteGenerateRequest, {"prompt": "scout"}),
                         (SpriteAnimateRequest, {"base_asset_id": "asset_" + "0" * 32})):
        assert model(**extra).subject == "character"
        for subject in ("character", "object", "effect", "ship"):
            assert model(subject=subject, **extra).subject == subject
        with pytest.raises(ValueError):
            model(subject="planet", **extra)
    with pytest.raises(ValueError):
        SpriteGenerateRequest(prompt="x", kind="turnaround", subject="ship")


# ── CLI ──────────────────────────────────────────────────────────────────
def test_the_cli_prints_the_catalog_a_brief_and_validates_hardpoints(tmp_path, capsys):
    from mediaforge import starship_cli
    assert starship_cli.main(["catalog", "--ids"]) == 0
    assert json.loads(capsys.readouterr().out)["views"] == ["three_quarter", "top_down", "side"]
    assert starship_cli.main(["brief", "--faction", "bio", "--class", "cruiser", "--view", "side", "--extra", "scarred"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == starship.brief("bio", "cruiser", "side", "scarred")
    path = tmp_path / "hp.json"
    path.write_text(json.dumps(doc()), encoding="utf-8")
    out = tmp_path / "normalized.json"
    assert starship_cli.main(["hardpoints", "validate", str(path), "--width", "100", "--height", "50", "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["points"] == 1
    assert json.loads(out.read_text(encoding="utf-8")) == starship.validate_hardpoints(doc(), 100, 50)


def test_the_cli_exits_2_with_the_code_on_bad_input(tmp_path, capsys):
    from mediaforge import starship_cli
    assert starship_cli.main(["brief", "--faction", "x", "--class", "cruiser", "--view", "side"]) == 2
    assert "unknown_faction" in capsys.readouterr().err
    path = tmp_path / "hp.json"
    path.write_text("{not json", encoding="utf-8")
    assert starship_cli.main(["hardpoints", "validate", str(path), "--width", "1", "--height", "1"]) == 2
    assert "invalid_hardpoints" in capsys.readouterr().err
    path.write_text(json.dumps(doc()), encoding="utf-8")
    assert starship_cli.main(["hardpoints", "validate", str(path), "--width", "99", "--height", "50"]) == 2
    assert "hardpoints_size_mismatch" in capsys.readouterr().err


def test_mf_sh_has_a_starship_command():
    text = (ROOT / "mf.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+starship\)\n(?:.*\n){0,4}.*mediaforge\.starship_cli", text, re.M)


# ── 契約（追加のみ・自己完結）──────────────────────────────────────────────
def test_the_manifest_adds_three_starship_tools_with_their_own_schemas():
    import jsonschema
    manifest = json.loads((ROOT / "addon.json").read_text(encoding="utf-8"))
    tools = {t["id"]: t for t in manifest["contributions"]["agent_tools"]}
    for name in ("catalog", "fleet", "export"):
        tool = tools[f"media.starship.{name}"]
        assert tool["endpoint"] == f"/addon/v1/agent/starship/{name}" and tool["permission"] == "workflows.run"
        schema = json.loads((ROOT / tool["schema_path"].lstrip("/")).read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        assert "$ref" not in json.dumps(schema)
    fleet = json.loads((ROOT / "schemas/starship-fleet-request.json").read_text(encoding="utf-8"))
    catalog = starship.catalog()
    assert fleet["properties"]["faction"]["enum"] == [f["id"] for f in catalog["factions"]]
    assert fleet["properties"]["classes"]["items"]["enum"] == [c["id"] for c in catalog["classes"]]
    assert fleet["properties"]["view"]["enum"] == [v["id"] for v in catalog["views"]]
    validator = jsonschema.Draft202012Validator(fleet)
    assert not list(validator.iter_errors({"faction": "bio", "classes": ["cruiser"], "view": "side", "count": 2}))
    assert list(validator.iter_errors({"faction": "bio", "classes": [], "view": "side"}))
    # 既存の道具は消えていない（追加のみ）
    assert {"media.sprite.generate", "media.generate.batch", "media.sprite.postprocess"} <= set(tools)


# ── 艦の種類（type）────────────────────────────────────────────────────────
def test_the_default_type_leaves_every_brief_unchanged():
    for faction in starship.catalog()["factions"]:
        for ship_class in ("corvette", "dreadnought"):
            plain = starship.brief(faction["id"], ship_class, "side", "x")
            assert plain == starship.brief(faction["id"], ship_class, "side", "x", "space_warship")
            # 宇宙戦闘艦は「海上の軍艦にしない」断りを持つ（12/14 の LoRA 比較で全部の土台が海上の軍艦に寄った）。他の種類と同じ Vessel type の形
            assert "NOT a seagoing naval warship" in plain["prompt"] and "Vessel type: a spaceship" in plain["prompt"]
            assert plain["prompt"].startswith(f"Concept art of {faction['prompt']}. Vessel type: ")


def test_each_type_adds_its_fragment_and_only_its_classes():
    catalog = starship.catalog()
    types = {t["id"]: t for t in catalog["types"]}
    assert list(types) == ["space_warship", "interstellar", "lander", "sky_ship", "ground_battleship", "mobile_fortress", "space_fortress", "naval"]
    assert types["space_warship"]["classes"] == [c["id"] for c in catalog["classes"]]
    assert set(types["mobile_fortress"]["classes"]) == {"battleship", "carrier", "dreadnought"}
    assert set(types["lander"]["classes"]) == {"corvette", "destroyer", "cruiser"}
    for t in types.values():
        assert t["label"]["ja"] and t["label"]["en"] and t["doctrine"]["ja"] and t["default_view"] in {v["id"] for v in catalog["views"]}
        result = starship.brief("imperial", t["classes"][0], t["default_view"], "", t["id"])
        assert f"Vessel type: {t['prompt']}." in result["prompt"]
    assert types["ground_battleship"]["default_view"] == "side"


def test_a_class_the_type_does_not_allow_or_an_unknown_type_is_refused():
    with pytest.raises(StarshipError) as error:
        starship.brief("imperial", "corvette", "side", "", "mobile_fortress")
    assert error.value.code == "ship_class_not_for_type"
    with pytest.raises(StarshipError) as error:
        starship.fleet_requests("imperial", ["corvette", "battleship"], "side", type="lander")
    assert error.value.code == "ship_class_not_for_type"
    with pytest.raises(StarshipError) as error:
        starship.brief("imperial", "cruiser", "side", "", "nowhere")
    assert error.value.code == "unknown_ship_type"


def test_fleet_records_the_type_only_when_it_is_not_the_default():
    plain = starship.fleet_requests("bio", ["cruiser"], "side", seed=1)
    assert "type" not in plain[0].request.constraints["starship"]
    fort = starship.fleet_requests("bio", ["battleship"], "side", seed=1, type="space_fortress")
    assert fort[0].request.constraints["starship"]["type"] == "space_fortress"
    assert "Vessel type:" in fort[0].request.intent


def test_the_cli_takes_type(capsys):
    from mediaforge import starship_cli
    assert starship_cli.main(["brief", "--faction", "bio", "--type", "lander", "--class", "cruiser", "--view", "side"]) == 0
    assert json.loads(capsys.readouterr().out) == starship.brief("bio", "cruiser", "side", "", "lander")
