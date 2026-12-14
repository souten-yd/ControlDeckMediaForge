"""メカ工房の純粋な部分（backend/mediaforge/mech.py・mech_rig.py・mech_cli.py）と契約。

目的: 部品の目録・指示文・設計図の検証・組み立て・関節設定（Rig v1）への書き出し・動きの目安が、画面の正（frontend/src/mech-logic.ts と
      game2d-rig.ts）と同じ値を出すこと。継ぎ手（kind socket）の検証。agent の道具・schemas・CLI が目録と食い違わないこと。
根拠: docs/design-mech-workshop.md §3〜§7・§10。TS の結果は node scripts/mech_fixture.mjs が tests/fixtures/mech/logic.json へ書き出したもの（艦船工廠の concept_briefs と同じやり方）。
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mediaforge import mech, mech_cli, mech_rig, starship
from mediaforge.mech import MechError
from mediaforge.starship import StarshipError

ROOT = Path(__file__).parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/mech/logic.json").read_text(encoding="utf-8"))
CAT = mech.raw_catalog()


def snake(value):
    """TS の値（camelCase の鍵）を Python の鍵へ。動作の名前（walkAttack）は値なので触らない。"""
    if isinstance(value, dict):
        return {re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), k): snake(v) for k, v in value.items()}
    if isinstance(value, list):
        return [snake(v) for v in value]
    return value


def close(expected, actual, eps, path=""):
    """入れ子の値を、数は eps 以内・それ以外は等しいかで比べる。"""
    if isinstance(expected, dict):
        assert isinstance(actual, dict) and set(expected) == set(actual), (path, sorted(set(expected) ^ set(actual)) if isinstance(actual, dict) else actual)
        for key in expected:
            close(expected[key], actual[key], eps, f"{path}.{key}")
    elif isinstance(expected, list):
        assert isinstance(actual, (list, tuple)) and len(expected) == len(actual), (path, len(expected), len(actual) if isinstance(actual, (list, tuple)) else actual)
        for index, (a, b) in enumerate(zip(expected, actual)):
            close(a, b, eps, f"{path}[{index}]")
    elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
        assert abs(expected - actual) <= eps, (path, expected, actual)
    else:
        assert expected == actual, (path, expected, actual)


def frame_of(frame_id):
    return next(f for f in CAT["frames"] if f["id"] == frame_id)


# ── 目録 ─────────────────────────────────────────────────────────────────
def test_the_catalog_has_the_designed_shape_and_every_part_passes_the_hardpoint_check():
    catalog = mech.catalog()
    assert [f["id"] for f in catalog["frames"]] == ["biped", "reverse", "quad", "tank", "hover"]
    assert [s["id"] for s in catalog["slots"]] == ["torso", "head", "arm", "leg", "back", "weapon", "turret", "bio", "special"]
    assert [f["id"] for f in catalog["families"]] == ["simple", "standard", "heavy", "bio", "advanced", "experimental"]
    assert len(catalog["parts"]) == 66 and len(catalog["civilizations"]) == 19
    assert set(catalog["civilizations"][0]) == {"id", "group", "label", "doctrine", "palette", "emissive"}  # 文の中身は brief が使う
    for part in catalog["parts"]:
        for segment in part["segments"]:
            mech.validate_segment_doc(mech.segment_doc(segment))
    assert {"civilizations", "slots", "families", "frames", "recipes", "recipe_table", "templates", "common", "parts"} <= set(catalog)


def test_the_catalog_returned_is_a_copy_and_names_no_existing_work():
    first = mech.catalog()
    first["parts"].clear()
    first["frames"][0]["mounts"].clear()
    assert len(mech.catalog()["parts"]) == 66 and mech.catalog()["frames"][0]["mounts"]
    text = json.dumps(mech.raw_catalog()["parts"]) + json.dumps(mech.raw_catalog()["frames"])
    assert not re.search(r"gundam|zaku|armored core|macross|evangelion|transformer|metal gear|titanfall|battletech|warhammer|zoid", text, re.I)


def test_a_broken_catalog_is_refused_not_served(tmp_path, monkeypatch):
    broken = json.loads((ROOT / "creative/parts.json").read_text(encoding="utf-8"))
    broken["parts"][0]["slot"] = "nowhere"
    path = tmp_path / "parts.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    monkeypatch.setattr(mech, "CATALOG_PATH", path)
    mech._catalog_model.cache_clear()
    try:
        with pytest.raises(MechError) as caught:
            mech.catalog()
        assert caught.value.code == "mech_catalog_invalid"
        # 継ぎ手が欠けた部品も通さない（親の部品に付く先の継ぎ手が無い）
        broken = json.loads((ROOT / "creative/parts.json").read_text(encoding="utf-8"))
        torso = next(p for p in broken["parts"] if p["id"] == "torso_upright_standard")
        torso["segments"][0]["points"] = [pt for pt in torso["segments"][0]["points"] if pt["id"] != "shoulder"]
        path.write_text(json.dumps(broken), encoding="utf-8")
        mech._catalog_model.cache_clear()
        with pytest.raises(MechError):
            mech.catalog()
    finally:
        monkeypatch.undo()
        mech._catalog_model.cache_clear()


# ── 指示文 ────────────────────────────────────────────────────────────────
def test_a_brief_uses_the_motifs_not_the_whole_machine_prompt_and_is_deterministic():
    result = mech.brief("imperial", "arm_heavy")
    civilization = next(c for c in starship.civilizations() if c["id"] == "imperial")
    assert result == mech.brief("imperial", "arm_heavy")
    assert civilization["motifs"] in result["prompt"] and civilization["mech_prompt"] not in result["prompt"]
    assert result["mech_prompt"] == civilization["mech_prompt"]  # 全体の参照画用に別に返す
    assert "heavy assault build" in result["prompt"] and "one arm of the machine" in result["prompt"]
    assert result["recipe"] == "default" and (result["width"], result["height"]) == mech.GENERATION_SIZE
    assert "{" not in result["prompt"]
    assert mech.brief("bio", "arm_heavy")["prompt"] != result["prompt"]  # 文明で造形が変わる


def test_extra_is_appended_trimmed_and_bounded():
    base = mech.brief("bio", "head_simple")["prompt"]
    assert mech.brief("bio", "head_simple", "  scarred  ")["prompt"] == f"{base} Additional direction: scarred"
    assert mech.brief("bio", "head_simple", "   ")["prompt"] == base
    assert base.endswith(".")
    with pytest.raises(MechError) as caught:
        mech.brief("bio", "head_simple", "x" * 1501)
    assert caught.value.code == "invalid_mech_request"


@pytest.mark.parametrize("args,code", [
    (("nope", "arm_heavy"), "unknown_civilization"),
    (("bio", "nope"), "unknown_part_template"),
    (("Bio", "arm_heavy"), "invalid_mech_request"),
    (("bio", "arm_heavy", 5), "invalid_mech_request"),
])
def test_a_brief_rejects_unknown_or_malformed_input(args, code):
    with pytest.raises(MechError) as caught:
        mech.brief(*args)
    assert caught.value.code == code


def test_every_part_makes_a_brief_within_the_job_limit():
    for civilization in starship.civilizations():
        for part in CAT["parts"]:
            assert len(mech.brief(civilization["id"], part["id"], "x" * mech.EXTRA_MAX)["prompt"]) < 8000


def test_part_requests_are_one_image_job_per_segment_with_seed_plus_index_and_a_cut_out_background():
    """部品 1 個 = 節の数だけの job（手足は節ごとに別々に作る）。seed は部品の通し番号 + 節 k * 1000。"""
    parts = mech.part_requests("machine", [{"template": "arm_heavy", "count": 2}, {"template": "head_simple"}], seed=7, batch_id="mech_x")
    assert [(j.template, j.index, j.seed, [s.segment for s in j.jobs]) for j in parts] == [
        ("arm_heavy", 0, 7, ["upper", "lower"]), ("arm_heavy", 1, 8, ["upper", "lower"]), ("head_simple", 0, 9, ["main"])]
    assert len({j.part_id for j in parts}) == 3 and all(re.fullmatch(mech.PART_ID, j.part_id) for j in parts)
    assert [r.request.constraints["seed"] for r in parts[0].jobs] == [7, 1007]
    for part in parts:
        for job in part.jobs:
            request = job.request
            assert request.operation == "image.generate" and request.model_policy == "manual" and request.model_id == "black-forest-labs/FLUX.2-klein-4B"
            assert request.constraints["asset_brief"] == {"role": "general", "alpha_intent": "required"}  # 抜くのは既存の後処理
            info = request.constraints["mech"]
            assert info["part_id"] == part.part_id and info["batch_id"] == "mech_x" and info["segment"] == job.segment
    # 手足の節は縦長・単独の部品は 768 角。節の指示は別々で、向きと「他の節を描かない」を言う
    upper, lower = parts[0].jobs
    assert (upper.request.constraints["width"], upper.request.constraints["height"]) == mech.ORIENT_SIZE["vertical"]
    assert (parts[2].jobs[0].request.constraints["width"], parts[2].jobs[0].request.constraints["height"]) == mech.GENERATION_SIZE
    assert upper.request.intent != lower.request.intent
    assert "upper arm segment only" in upper.request.intent and "perfectly upright" in upper.request.intent and "no forearm" in upper.request.intent
    assert "forearm segment only" in lower.request.intent and "no upper arm" in lower.request.intent
    assert mech.part_requests("machine", [{"template": "arm_heavy"}], model_id="m")[0].jobs[0].request.model_policy == "manual"
    # 組の既定の土台は Klein 4B（LoRA なし）。呼び手が model_id を決めないときは recipe の base が job の model になる
    assert mech.part_requests("machine", [{"template": "arm_heavy"}], model_id="m")[0].jobs[0].request.model_id == "m"
    assert next(r for r in CAT["recipes"] if r["id"] == "default")["base"] == "black-forest-labs/FLUX.2-klein-4B"
    # 部品の指示文: 単色 #00b140 の背景・部品 1 個が切れずに入る・既存作品に似せない・影も床も作らない
    prompt = mech.brief("machine", "arm_heavy")["prompt"]
    assert "#00b140" in prompt and "exactly one part" in prompt and "nothing cut off" in prompt and "does not resemble any existing work" in prompt
    assert "no contact shadow" in prompt and "no shadow of any kind" in prompt and "no floor" in prompt
    # 乱数の seed は呼ぶたびに違い、使った seed は各件に残る
    assert mech.part_requests("machine", [{"template": "arm_heavy"}])[0].seed != mech.part_requests("machine", [{"template": "arm_heavy"}])[0].seed


def test_a_generation_size_is_shrunk_into_the_model_limits_keeping_the_aspect_ratio():
    """決め打ちの数字でなく、モデルの limits（max_width / max_height / max_pixels）から縮める。"""
    small = {"max_width": 1024, "max_height": 1024, "max_pixels": 1_048_576, "multiple_of": 16}
    assert starship.fit_size(1344, 768, small) == (1024, 576)
    assert starship.fit_size(768, 1344, small) == (576, 1024)
    assert starship.fit_size(576, 1024, small) == (576, 1024) and starship.fit_size(768, 768, small) == (768, 768)  # 収まるものは変えない
    tight = {"max_width": 2048, "max_height": 2048, "max_pixels": 500_000, "multiple_of": 16}
    w, h = starship.fit_size(1344, 768, tight)
    assert w * h <= 500_000 and abs(w / h - 1344 / 768) < 0.03 and w % 16 == h % 16 == 0
    assert starship.fit_size(1344, 768, None) == (1344, 768)  # envelope が無ければ既存のまま
    # メカの節も同じ関数で収まる
    segments = mech.brief("machine", "arm_heavy", envelope=tight)["segments"]
    assert all(s["width"] * s["height"] <= 500_000 for s in segments)


def test_the_brief_gives_each_segment_its_own_prompt_and_size():
    result = mech.brief("machine", "leg_biped_standard")
    assert [s["id"] for s in result["segments"]] == ["upper", "lower", "foot"]
    assert len({s["prompt"] for s in result["segments"]}) == 3
    foot = result["segments"][2]
    assert "foot only" in foot["prompt"] and (foot["width"], foot["height"]) == mech.GENERATION_SIZE  # 足は縦に揃えない
    assert [s["id"] for s in mech.brief("machine", "head_simple")["segments"]] == ["main"]


def test_weapons_are_invented_mechanisms_never_a_real_firearm():
    """「実弾」は文明の言葉の架空の機構に言い換える。どの文明・どの武器の指示文にも「実在の武器に似せない」が入る。"""
    projectiles = set()
    for civilization in starship.civilizations():
        prompt = mech.brief(civilization["id"], "weapon_ballistic_standard")["prompt"]
        assert "{" not in prompt and civilization["projectile"] in prompt
        assert "not a copy of any real firearm or existing weapon" in prompt and "no rifle stock" in prompt
        assert " rifle" not in prompt.replace("no rifle stock", "")  # 「ライフル」と頼まない
        projectiles.add(civilization["projectile"])
    assert len(projectiles) == len(starship.civilizations())  # 文明ごとに違う
    for part in CAT["parts"]:
        if part["slot"] == "weapon":
            text = mech.brief("machine", part["id"])["prompt"]
            assert "does not resemble any real or existing weapon" in text or "not a copy of any real firearm" in text, part["id"]
            assert "horizontal" in text and part["segments"][0]["orient"] == "horizontal"


def test_translucent_parts_are_marked_for_the_klein_alpha_path_without_changing_generation():
    marked = {p["id"] for p in CAT["parts"] if p.get("translucent")}
    assert marked and all(p["slot"] in ("weapon", "bio", "special") for p in CAT["parts"] if p.get("translucent"))
    assert "weapon_optical_advanced" in marked and "weapon_cannon_standard" not in marked


@pytest.mark.parametrize("kwargs", [
    {"items": []}, {"items": [{"template": "arm_heavy", "count": 4}]}, {"items": [{"template": "arm_heavy", "count": 0}]},
    {"items": [{"template": "arm_heavy"}] * 13}, {"items": [{"template": "arm_heavy"}], "seed": -1}, {"items": [{"template": "x y"}]},
])
def test_part_requests_reject_out_of_range_input(kwargs):
    with pytest.raises(MechError) as caught:
        mech.part_requests("machine", **kwargs)
    assert caught.value.code == "invalid_mech_request"
    with pytest.raises(MechError) as caught:
        mech.part_requests("machine", [{"template": "nope"}])
    assert caught.value.code == "unknown_part_template"


# ── 継ぎ手（hardpoints v1 に kind socket を足した検証）──────────────────────
def doc(points, **extra):
    return {"version": 1, "width": 100, "height": 60, "bow": [99, 30], "points": points, **extra}


def test_a_socket_is_validated_and_normalized_and_the_v1_kinds_are_unchanged():
    out = starship.validate_hardpoints(doc([
        {"id": "hip", "kind": "socket", "role": "plug", "x": 10, "y": 10, "angle": 450, "size": 20},
        {"id": "knee", "kind": "socket", "role": "socket", "x": 50, "y": 59, "angle": 130, "arc": 150, "accepts": ["leg.lower"], "layer": "under"},
        {"id": "t", "kind": "turret", "x": 3, "y": 3}]), 100, 60)
    assert out["points"][0] == {"id": "hip", "kind": "socket", "x": 10, "y": 10, "angle": 90, "size": 20, "role": "plug"}
    assert out["points"][1]["arc"] == 150 and out["points"][1]["accepts"] == ["leg.lower"] and out["points"][1]["layer"] == "under"
    assert out["points"][2]["arc"] == 360  # 既存の turret の既定は変わらない
    # socket の arc は無ければ補わない（制限なしは 360 の意味で、画面と同じ）
    assert "arc" not in starship.validate_hardpoints(doc([{"id": "s", "kind": "socket", "role": "socket", "x": 1, "y": 1}]), 100, 60)["points"][0]


@pytest.mark.parametrize("points", [
    [{"id": "a", "kind": "socket", "x": 1, "y": 1}],                                                        # role が無い
    [{"id": "a", "kind": "socket", "role": "plug", "x": 1, "y": 1}, {"id": "b", "kind": "socket", "role": "plug", "x": 2, "y": 2}],  # plug が 2 つ
    [{"id": "a", "kind": "light", "role": "plug", "x": 1, "y": 1}],                                           # socket 以外に role
    [{"id": "a", "kind": "light", "accepts": ["arm"], "x": 1, "y": 1}],
    [{"id": "a", "kind": "engine", "layer": "over", "x": 1, "y": 1}],
    [{"id": "a", "kind": "light", "arc": 90, "x": 1, "y": 1}],                                                # arc は turret・missile・socket だけ
    [{"id": "a", "kind": "socket", "role": "socket", "x": 1, "y": 1, "arc": 361}],
    [{"id": "a", "kind": "socket", "role": "other", "x": 1, "y": 1}],
    [{"id": "a", "kind": "socket", "role": "socket", "x": 1, "y": 1, "accepts": []}],
    [{"id": "a", "kind": "socket", "role": "socket", "x": 100, "y": 1}],                                      # 絵の外
])
def test_a_bad_socket_is_refused(points):
    with pytest.raises(StarshipError):
        starship.validate_hardpoints(doc(points), 100, 60)


def test_the_screen_and_the_backend_agree_on_which_segment_documents_are_valid():
    """画面の validateSegment が通した文書は backend も通し、咎めた文書は backend も咎める（fixture は TS が作った）。"""
    assert len(FIXTURE["validate"]) >= 10
    for case in FIXTURE["validate"]:
        if case["problems"]:
            with pytest.raises(MechError) as caught:
                mech.validate_segment_doc(case["doc"])
            assert caught.value.code == "invalid_hardpoints", case["name"]
        else:
            mech.validate_segment_doc(case["doc"])


# ── 画面の計算との突き合わせ ───────────────────────────────────────────────
@pytest.mark.parametrize("key", sorted(FIXTURE["cases"]))
def test_assemble_to_rig_and_motion_report_equal_the_frontend(key):
    case = FIXTURE["cases"][key]
    frame = frame_of(case["frame"])
    assembly = mech.assemble(case["blueprint"], frame, case["parts"])
    close(snake(case["assembly"]), assembly, 0.011, "assembly")
    exported = mech.to_rig(assembly, frame, case["blueprint"])
    close(snake(case["exported"]), exported, 0.011, "rig")
    close(case["report"], mech.motion_report(exported["rig"], exported["arcs"]), 0.011, "report")


def test_the_fixture_covers_every_frame_and_the_special_paths():
    keys = set(FIXTURE["cases"])
    assert {f"{frame}/{kind}" for frame in ("biped", "reverse", "quad", "tank", "hover") for kind in ("default", "all")} <= keys
    assert {"biped/tweaked", "biped/missing-and-unready", "quad/rejected"} <= keys
    codes = {p["code"] for case in FIXTURE["cases"].values() for p in case["assembly"]["problems"]}
    assert {"missing", "not_ready", "rejected"} <= codes  # 問題の経路も突き合わせている


def test_pose_equals_the_frontend_for_every_action_and_frame():
    for key, actions in FIXTURE["poses"].items():
        rig = FIXTURE["cases"][key]["exported"]["rig"]
        for action, expected in actions.items():
            for frame, want in zip([0, 1, 4, 7, 8, 11, 15], expected):
                close(snake(want), mech_rig.pose(rig, action, frame), 1e-9, f"{key}.{action}.{frame}")


@pytest.mark.parametrize("key,step", [("biped/default", 17), ("reverse/default", 17), ("quad/default", 11)])
def test_wide_walk_keeps_contact_and_fixed_link_lengths(key, step):
    """2 節の装甲の長さを変えずに、横スクロールの足運び・境界コマを保つ。"""
    rig = {**FIXTURE["cases"][key]["exported"]["rig"], "step": step}
    arcs = FIXTURE["cases"][key]["exported"]["arcs"]
    for report in mech.motion_report(rig, arcs):
        if mech_rig.walks(report["action"]):
            assert report["slip"] == report["reach"] == 0
            assert report["seam"] <= report["peak"]
    for frame in range(mech_rig.COUNT):
        walk = mech_rig.pose(rig, "walk", frame)
        moving = mech_rig.pose(rig, "walkAttack", frame)
        assert [v["foot"] for v in moving["legs"]] == [v["foot"] for v in walk["legs"]]
        if frame in (0, mech_rig.COUNT - 1):
            assert moving == walk
        for leg, rest in zip(moving["legs"], rig["legs"]):
            assert math.dist(leg["hip"], leg["knee"]) == pytest.approx(math.dist(rest["hip"], rest["knee"]))
            assert math.dist(leg["knee"], leg["foot"]) == pytest.approx(math.dist(rest["knee"], rest["ankle"]))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is missing")
def test_contact_correction_matches_canvas_pose_on_wide_steps():
    """伸び切る付近も TS と Python で同じ姿勢になる（コマ全域）。"""
    rigs = [{**FIXTURE["cases"][key]["exported"]["rig"], "step": step} for key, step in
            [("biped/default", 17), ("quad/default", 11), ("reverse/default", 17), ("quad/default", 24)]]
    program = """
import {readFileSync} from 'node:fs';
import {pose, count} from './frontend/src/game2d-rig.ts';
const rigs = JSON.parse(readFileSync(0, 'utf8'));
console.log(JSON.stringify(rigs.map(rig => ['walk', 'walkAttack'].map(action =>
  Array.from({length: count}, (_, frame) => pose(rig, action, frame))))));
"""
    result = subprocess.run(["node", "--input-type=module", "-e", program], cwd=ROOT,
                            input=json.dumps(rigs), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            check=True, text=True, timeout=60)
    browser = json.loads(result.stdout)
    for rig, actions in zip(rigs, browser):
        for action, poses in zip(("walk", "walkAttack"), actions):
            for frame, expected in enumerate(poses):
                close(expected, mech_rig.pose(rig, action, frame), 1e-9, f"{action}.{frame}")


def test_union_mask_equals_the_frontend():
    for case in FIXTURE["masks"]:
        assert mech.union_mask([tuple(box) for box in case["boxes"]]) == case["mask"]


def test_recipe_and_default_choices_equal_the_frontend():
    table = {"recipe_table": FIXTURE["recipes"]["table"]}
    for ask in FIXTURE["recipes"]["asks"]:
        assert mech.recipe_for(table, ask["slot"], ask["family"]) == ask["recipe"]
    for frame in CAT["frames"]:
        for mount in frame["mounts"]:
            assert mech.default_template(CAT, mount) == FIXTURE["defaults"][frame["id"]][mount["id"]]
            assert [p["id"] for p in mech.templates_for(CAT, mount)] == FIXTURE["templates"][frame["id"]][mount["id"]]
    assert mech.recipe_for(CAT, "arm", "heavy") == "default"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is missing")
def test_the_fixture_is_not_stale_against_the_frontend_code():
    result = subprocess.run(["node", "scripts/mech_fixture.mjs", "--check"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr[-300:]


# ── Rig v1 との互換 ───────────────────────────────────────────────────────
def test_the_exported_rig_is_readable_as_rig_v1_and_a_tank_or_hover_is_not():
    for key in ("biped/default", "biped/all", "reverse/all", "quad/all", "biped/tweaked"):
        exported = FIXTURE["cases"][key]["exported"]
        assert exported["compatible"] and mech_rig.parse_rig(exported["rig"], 512, 512), key
    for key in ("tank/all", "hover/all"):
        case = FIXTURE["cases"][key]
        frame = frame_of(case["frame"])
        exported = mech.to_rig(mech.assemble(case["blueprint"], frame, case["parts"]), frame, case["blueprint"])
        assert exported["compatible"] is False and {"code": "legs"} in exported["problems"]
        assert exported["layers"]["chassis"] and not mech_rig.parse_rig(exported["rig"], 512, 512)


def test_parse_rig_refuses_what_the_frontend_refuses():
    rig = json.loads(json.dumps(FIXTURE["cases"]["biped/default"]["exported"]["rig"]))
    assert mech_rig.parse_rig(rig, 512, 512) and not mech_rig.parse_rig(rig, 511, 512)
    for change in ({"step": 0}, {"lift": 0}, {"joint": 81}, {"margin": 600}, {"body": "M0 0H1"}, {"legs": rig["legs"][:1]}, {"eye": [600, 1]}):
        assert not mech_rig.parse_rig({**rig, **change}, 512, 512), change
    assert not mech_rig.parse_rig({**rig, "legs": [{**rig["legs"][0], "behind": 1}, rig["legs"][1]]}, 512, 512)


# ── 設計図 ────────────────────────────────────────────────────────────────
BLUEPRINT = {"version": 1, "civilization": "imperial", "frame": "biped", "mounts": {"torso": {"part": "p-1"}}, "motion": {"step": 4, "lift": 14, "joint": 8}}


def test_a_blueprint_is_normalized_and_every_mount_of_the_frame_is_filled():
    value, frame = mech.validate_blueprint({**BLUEPRINT, "name": "x", "mounts": {"torso": {"part": "p-1", "angle": -12, "scale": 0.5, "behind": False, "z": 3}}})
    assert frame["id"] == "biped" and value["name"] == "x"
    assert value["mounts"]["torso"] == {"part": "p-1", "angle": -12, "scale": 0.5, "behind": False, "z": 3}
    assert set(value["mounts"]) == {m["id"] for m in mech.own_mounts(frame)} and value["mounts"]["head"] == {"part": None}
    assert "id" not in value and mech.validate_blueprint({**BLUEPRINT, "id": "mech_1"})[0]["id"] == "mech_1"


@pytest.mark.parametrize("change,code", [
    ({"frame": "nope"}, "unknown_frame"),
    ({"civilization": "nope"}, "unknown_civilization"),
    ({"mounts": {"leg_far": {"part": "p"}}}, "invalid_blueprint"),     # 写しの取り付け口は元に従う
    ({"mounts": {"nowhere": {"part": "p"}}}, "invalid_blueprint"),
    ({"mounts": {"torso": {"part": "a b"}}}, "invalid_blueprint"),
    ({"mounts": {"torso": {"part": "p", "scale": 0}}}, "invalid_blueprint"),
    ({"mounts": {"torso": {"part": "p", "extra": 1}}}, "invalid_blueprint"),
    ({"mounts": {"torso": {}}}, "invalid_blueprint"),
    ({"motion": {"step": 0, "lift": 1, "joint": 1}}, "invalid_blueprint"),
    ({"motion": {"step": 4, "lift": 14}}, "invalid_blueprint"),
    ({"version": 2}, "invalid_blueprint"),
    ({"extra": 1}, "invalid_blueprint"),
])
def test_a_bad_blueprint_is_refused_with_a_code(change, code):
    with pytest.raises(MechError) as caught:
        mech.validate_blueprint({**BLUEPRINT, **change})
    assert caught.value.code == code
    with pytest.raises(MechError):
        mech.validate_blueprint([1])


# ── CLI・契約 ─────────────────────────────────────────────────────────────
def test_the_cli_prints_the_catalog_a_brief_and_validates_and_writes_a_rig(tmp_path, capsys):
    assert mech_cli.main(["catalog", "--ids"]) == 0
    ids = json.loads(capsys.readouterr().out)
    assert len(ids["civilizations"]) == 19 and len(ids["parts"]) == 66 and ids["frames"][0] == "biped"
    assert mech_cli.main(["brief", "--civilization", "bio", "--part", "leg_biped_standard", "--extra", "scarred"]) == 0
    assert json.loads(capsys.readouterr().out) == mech.brief("bio", "leg_biped_standard", "scarred")
    blueprint = {**BLUEPRINT, "mounts": {"torso": {"part": "torso_upright_standard"}, "head": {"part": "head_standard"}, "leg": {"part": "leg_biped_standard"},
                                         "arm": {"part": "arm_standard"}}}
    source = tmp_path / "bp.json"
    source.write_text(json.dumps(blueprint), encoding="utf-8")
    assert mech_cli.main(["blueprint", "validate", str(source), "--out", str(tmp_path / "n.json")]) == 0
    assert json.loads(capsys.readouterr().out)["mounts"] == 4 and json.loads((tmp_path / "n.json").read_text())["name"] == ""
    assert mech_cli.main(["rig", str(source), "--out", str(tmp_path / "rig.json")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["compatible"] and report["legs"] == 2 and report["arms"] == 2 and len(report["motion"]) == 4
    assert mech_rig.parse_rig(json.loads((tmp_path / "rig.json").read_text()), 512, 512)


def test_the_cli_exits_2_with_the_code_on_bad_input_and_for_a_machine_that_has_no_rig(tmp_path, capsys):
    source = tmp_path / "bp.json"
    source.write_text(json.dumps({**BLUEPRINT, "frame": "nope"}), encoding="utf-8")
    assert mech_cli.main(["blueprint", "validate", str(source)]) == 2
    assert "unknown_frame" in capsys.readouterr().err
    assert mech_cli.main(["blueprint", "validate", str(tmp_path / "missing.json")]) == 2
    assert "invalid_blueprint" in capsys.readouterr().err
    assert mech_cli.main(["brief", "--civilization", "bio", "--part", "nope"]) == 2
    tank = {**BLUEPRINT, "frame": "tank", "mounts": {"torso": {"part": "torso_upright_standard"}, "leg": {"part": "leg_tank_heavy"}, "arm": {"part": "arm_standard"}, "head": {"part": "head_standard"}}}
    source.write_text(json.dumps(tank), encoding="utf-8")
    assert mech_cli.main(["rig", str(source), "--out", str(tmp_path / "rig.json")]) == 2
    assert not (tmp_path / "rig.json").exists() and '"compatible": false' in capsys.readouterr().out


def test_mf_sh_has_a_mech_command():
    text = (ROOT / "mf.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+mech\)\n(?:.*\n){0,4}.*mediaforge\.mech_cli", text, re.M)


def test_the_manifest_adds_four_mech_tools_with_schemas_that_match_the_catalog():
    import jsonschema
    manifest = json.loads((ROOT / "addon.json").read_text(encoding="utf-8"))
    tools = {t["id"]: t for t in manifest["contributions"]["agent_tools"]}
    for name in ("catalog", "parts", "assemble", "export"):
        tool = tools[f"media.mech.{name}"]
        assert tool["endpoint"] == f"/addon/v1/agent/mech/{name}" and tool["permission"] == "workflows.run"
        schema = json.loads((ROOT / tool["schema_path"].lstrip("/")).read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        assert "$ref" not in json.dumps(schema)
    parts = json.loads((ROOT / "schemas/mech-parts-request.json").read_text(encoding="utf-8"))
    assert parts["properties"]["civilization"]["enum"] == [c["id"] for c in mech.catalog()["civilizations"]]
    assert parts["properties"]["items"]["items"]["properties"]["template"]["enum"] == [p["id"] for p in CAT["parts"]]
    assemble = json.loads((ROOT / "schemas/mech-assemble-request.json").read_text(encoding="utf-8"))
    blueprint = assemble["properties"]["blueprint"]
    assert blueprint["properties"]["frame"]["enum"] == [f["id"] for f in CAT["frames"]]
    assert set(blueprint["properties"]["mounts"]["properties"]) == {m["id"] for f in CAT["frames"] for m in mech.own_mounts(f)}
    validator = jsonschema.Draft202012Validator(assemble)
    good = {"blueprint": {**BLUEPRINT, "mounts": {"torso": {"part": "p-1", "angle": 3}}}}
    assert not list(validator.iter_errors(good)) and list(validator.iter_errors({"blueprint": {**BLUEPRINT, "frame": "nope"}}))
    assert list(jsonschema.Draft202012Validator(parts).iter_errors({"civilization": "bio", "items": []}))
    # 既存の道具は消えていない（追加のみ）
    assert {"media.sprite.generate", "media.generate.batch", "media.starship.fleet"} <= set(tools)



def test_normalized_blueprint_with_empty_mount_round_trips_through_export_json():
    initial = {**BLUEPRINT, "mounts": {**BLUEPRINT["mounts"], "turret": {"part": None}}}
    normalized, _ = mech.validate_blueprint(initial)
    payload = json.loads(mech.to_json(normalized))
    assert payload["mounts"]["turret"] == {"part": None}
    reread, _ = mech.validate_blueprint(payload)
    assert reread == normalized
