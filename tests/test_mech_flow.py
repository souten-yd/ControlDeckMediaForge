"""メカの動きの流れ（mech motion flow）: 簡易図形・意匠の文・段の進行・契約。

目的: 部品を組み立てる旧方式に代わる「簡易図形 → 肉付け → 動画 → コマ → シート」の流れが、
      (1) 同じ入力から同じ絵を作り（決定論）、(2) 武器を実在の銃に似せない文で頼み、
      (3) 段を順に進め（auto は採点で選び、confirm は選ぶまで待つ）、失敗で先へ進まず、
      (4) 生成物すべてに provenance と lineage を残す、ことを GPU なしで確かめる。
根拠: 実際の生成（Klein 4B・Wan2.2 Animate-2）は評価（whole-first）でしか確かめていない。ここでは job の結果を偽の worker で
      差し替え、段の受け渡し（入力の並び・asset の親子）だけを確かめる。GPU・モデルは使わない。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageChops

from mediaforge.asset_import import import_asset_bytes
from mediaforge.domain import ErrorDetail, JobRequest, JobStatus
from mediaforge.mech_flow import designs, media, proxy
from mediaforge.mech_flow.common import ACTIONS, FRAME_COUNT, FPS, H, SYSTEMS, TYPES, W
from mediaforge.mech_flow.model import MechFlowActionRequest, MechFlowPickRequest, MechFlowRequest
from mediaforge.mech_flow.runner import FlowCoordinator, FlowDeps, FlowStalled, new_flow
from mediaforge.store import Store

ALL = [(s, t) for s in SYSTEMS for t in TYPES]
GUN_WORDS = re.compile(r"\b(rifle|rifles|pistol|shotgun|carbine|gun|guns|machine[- ]gun|cannon|caliber|assault)\b", re.I)
ALLOWED = "not a real-world firearm"


# ── 簡易図形 ───────────────────────────────────────────────────────────
@pytest.mark.parametrize(("system", "typ"), ALL)
def test_every_system_and_type_draws_a_non_empty_shape_inside_the_canvas(system: str, typ: str) -> None:
    spec = proxy.make_spec(system, typ)
    rig = proxy.rig_of_spec(spec)
    image, labels, names = proxy.render_proxy(spec, rig, "idle", 0)
    assert image.size == (W, H) and image.mode == "RGB" and labels.size == (W, H)
    assert image.getpixel((0, 0)) == (0, 177, 64), "背景は #00b140"
    assert labels.getextrema()[1] == len(names) and len(spec["legs"]) in (2, 4)
    # 休み姿勢の機体は全部、画面の内に収まる（背景除去・動画の端で切れない）
    for polys in proxy.rest_polys(spec).values():
        for poly in polys:
            assert all(0 <= x <= W and 0 <= y <= H for x, y in poly), (system, typ)
    # 歩きの 1 コマも描ける・隠れた部位が消えても番号は 0 以外が残る
    walk, walk_labels, _ = proxy.render_proxy(spec, rig, "walk", 5)
    assert walk.tobytes() != image.tobytes() and walk_labels.getbbox() is not None


def test_far_future_has_the_extra_silhouette_features_and_others_do_not() -> None:
    far = proxy.make_spec("far_future", "biped")
    assert {e["id"] for e in far["extras"]} == {"body.halo", "body.wing"}
    _, _, names = proxy.render_proxy(far, proxy.rig_of_spec(far), "idle", 0)
    assert "body.halo" in names and "body.wing" in names
    for system in ("clockwork", "ancient"):
        assert proxy.make_spec(system, "biped")["extras"] == []


def test_proxy_is_deterministic_and_drive_video_has_49_frames_at_16fps(tmp_path: Path) -> None:
    spec = proxy.make_spec("ancient", "biped")
    first = proxy.drive_frames(spec, "walk")
    second = proxy.drive_frames(proxy.make_spec("ancient", "biped"), "walk")
    assert len(first) == FRAME_COUNT == 49
    assert [hashlib.sha256(f.tobytes()).hexdigest() for f in first] == [hashlib.sha256(f.tobytes()).hexdigest() for f in second]
    # 歩きは 16 コマの周期（0 と 16 と 32 と 48 は同じ絵）
    assert first[0].tobytes() == first[16].tobytes() == first[48].tobytes()
    mp4 = media.encode_mp4(first[:5], tmp_path / "drive.mp4", tmp_path, FPS)
    info = media.probe_video(mp4)
    assert (info["width"], info["height"]) == (768, 512) and round(float(info["frame_rate"])) == 16


@pytest.mark.parametrize("action", ACTIONS)
def test_every_motion_the_rig_has_can_be_drawn(action: str) -> None:
    spec = proxy.make_spec("clockwork", "quad")
    frames = proxy.drive_frames(spec, action, 17)
    assert len(frames) == 17 and len({f.tobytes() for f in frames}) > 1


# ── 意匠の目録・prompt ─────────────────────────────────────────────────
def test_catalog_covers_exactly_the_systems_and_types_the_proxy_draws() -> None:
    data = designs.catalog()
    assert set(data["systems"]) == set(SYSTEMS) == set(proxy.PAR)
    assert set(data["types"]) == set(TYPES)


@pytest.mark.parametrize(("system", "typ"), ALL)
def test_prompt_uses_a_fictional_weapon_and_never_names_a_real_firearm(system: str, typ: str) -> None:
    text = designs.build_prompt(system, typ)
    assert ALLOWED in text
    assert designs.catalog()["systems"][system]["weapon"] in text
    assert "no bones" in text and "Original design" in text and "#00b140" in text
    assert not GUN_WORDS.search(text.replace(ALLOWED, "")), GUN_WORDS.search(text.replace(ALLOWED, ""))
    assert "firearm" not in text.replace(ALLOWED, "")
    for action in ACTIONS:
        assert not GUN_WORDS.search(designs.animate_intent(system, typ, action))


def test_each_system_has_its_own_weapon_and_far_future_names_its_silhouette_features() -> None:
    weapons = {s: designs.build_prompt(s, "biped") for s in SYSTEMS}
    assert "blue-white lens" in weapons["far_future"] and "barrel-less" in weapons["far_future"]
    assert "orange energy-storage coil" in weapons["clockwork"] and "rail-type launcher" in weapons["clockwork"]
    assert "golden crystal" in weapons["ancient"]
    assert "halo" in weapons["far_future"] and "wing-like shoulder" in weapons["far_future"]
    assert "halo" not in weapons["clockwork"] and "halo" not in weapons["ancient"]
    assert designs.build_prompt("ancient", "biped") != designs.build_prompt("ancient", "quad")


def test_prompt_appends_the_users_extra_words_last_and_rejects_unknown_mechs() -> None:
    assert designs.build_prompt("ancient", "quad", "with a cape").endswith("with a cape")
    with pytest.raises(designs.DesignError):
        designs.build_prompt("bio", "biped")


# ── 段の進行 ───────────────────────────────────────────────────────────
class Fake:
    """job を出したことにして、終わらせる時期をこちらで決める。生成物は図形から作った偽物。"""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.requests: list[JobRequest] = []
        self.clock = 0

    def now(self) -> str:
        self.clock += 1
        return f"2026-12-18T00:00:{self.clock:02d}+00:00"

    async def submit(self, request: JobRequest) -> str:
        self.requests.append(request)
        return self.store.create_job(request, initial_status=JobStatus.RUNNING).id

    matting: Any = None

    def deps(self) -> FlowDeps:
        return FlowDeps(store=self.store, submit=self.submit, now=self.now, matting=self.matting)

    def candidate_png(self, flow: Any, index: int) -> bytes:
        """肉付けの偽の候補。図形に色を載せたもの。index 2 は大きくずらして輪郭を外す。"""
        spec = proxy.make_spec(flow.request["system"], flow.request["mech_type"])
        image, _, _ = proxy.render_proxy(spec, proxy.rig_of_spec(spec), "idle", 0)
        tinted = ImageChops.multiply(image, Image.new("RGB", image.size, (255, 235, 215)))
        if index == 2:
            moved = Image.new("RGB", tinted.size, (0, 177, 64))
            moved.paste(tinted, (150, 0))
            tinted = moved
        buffer = io.BytesIO()
        tinted.save(buffer, format="PNG")
        return buffer.getvalue()

    def finish_designs(self, flow: Any) -> None:
        for index, job_id in enumerate(flow.stage("design").job_ids):
            asset = import_asset_bytes(self.store, self.candidate_png(flow, index), purpose="source")
            self.store.update_job(job_id, status=JobStatus.SUCCEEDED, progress=1, asset_ids=[asset.id])

    def finish_animate(self, flow: Any) -> None:
        video = import_asset_bytes(self.store, self.store.asset_path(flow.outputs["drive"]).read_bytes(),
                                   purpose="source", media_type="video/mp4")
        self.store.update_job(flow.stage("animate").job_ids[0], status=JobStatus.SUCCEEDED, progress=1, asset_ids=[video.id])


def make_store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "data")
    store.initialize()
    return store


def request(**changes: Any) -> MechFlowRequest:
    return MechFlowRequest.model_validate({"name": "テスト機", "system": "ancient", "mech_type": "biped", **changes})


def start(fake: Fake, coordinator: FlowCoordinator, **changes: Any):
    value = request(**changes)
    flow = new_flow("mechflow_" + "a" * 32, "owner", value, fake.now())
    return asyncio.run(coordinator.start(flow, fake.deps()))


def poll(fake: Fake, coordinator: FlowCoordinator, flow_id: str, action: str = "status", **arguments: Any):
    return asyncio.run(coordinator.action(flow_id, "owner", action, fake.deps(), **arguments))


def coordinator_for(store: Store) -> FlowCoordinator:
    return FlowCoordinator(store.get_mech_flow, store.save_mech_flow)


def test_auto_flow_runs_every_stage_in_order_and_picks_by_score(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="auto")
    # proxy が済み、肉付けの job が候補の数だけ出ている（候補ごとに seed が違う・入力は休み姿勢の絵）
    assert [s.state for s in flow.stages][:2] == ["succeeded", "running"]
    designs_requested = fake.requests
    assert len(designs_requested) == 4 and {r.operation for r in designs_requested} == {"image.edit"}
    assert len({r.constraints["seed"] for r in designs_requested}) == 4
    assert all(r.inputs[0].asset_id == flow.outputs["rest"] for r in designs_requested)
    assert all(r.model_id == "black-forest-labs/FLUX.2-klein-4B" and r.model_policy == "manual" for r in designs_requested)
    assert all(ALLOWED in r.intent and not GUN_WORDS.search(r.intent.replace(ALLOWED, "")) for r in designs_requested)
    assert poll(fake, coordinator, flow.id).stage("design").state == "running", "job が終わるまで進まない"

    fake.finish_designs(flow)
    flow = poll(fake, coordinator, flow.id)
    design = flow.stage("design")
    assert design.state == "succeeded" and len(design.data["scores"]) == 4
    assert design.data["best"] != 2, "輪郭を大きく外した候補は選ばれない"
    assert flow.stage("pick").state == "succeeded" and flow.stage("pick").data["chosen_by"] == "score"
    # animate: 入力は [選んだ絵, 手本の動画]・49 コマ 16fps・mp4（video.character_animate の契約）
    animate = fake.requests[-1]
    assert animate.operation == "video.generate"
    assert [i.asset_id for i in animate.inputs] == [flow.outputs["picked"], flow.outputs["drive"]]
    assert animate.output.format == "mp4"
    assert (animate.constraints["frames"], animate.constraints["fps"]) == (49, 16)
    assert (animate.constraints["width"], animate.constraints["height"]) == (768, 512)
    assert flow.stage("animate").state == "running" and flow.state == "running"

    fake.finish_animate(flow)
    flow = poll(fake, coordinator, flow.id)
    assert flow.state == "succeeded" and [s.state for s in flow.stages] == ["succeeded"] * 6
    assert flow.stage("frames").data["count"] == 49
    assert set(flow.outputs) >= {"rest", "drive", "labels", "picked", "video", "frames", "sheet", "transparent", "bundle"}
    # 終わった流れは何度 poll しても変わらない
    assert poll(fake, coordinator, flow.id).updated_at == flow.updated_at
    # 保存と読み直しで同じ
    assert store.get_mech_flow(flow.id, "owner") == flow


def test_confirm_flow_waits_for_a_pick_and_uses_the_one_the_user_chose(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="confirm", candidates=3)
    assert len(fake.requests) == 3
    fake.finish_designs(flow)
    flow = poll(fake, coordinator, flow.id)
    assert flow.state == "awaiting_pick" and flow.stage("pick").state == "awaiting_pick"
    assert len(fake.requests) == 3, "選ぶまで動画は出さない"
    assert poll(fake, coordinator, flow.id).state == "awaiting_pick"
    chosen = flow.stage("design").asset_ids[2]
    with pytest.raises(FlowStalled) as wrong:
        poll(fake, coordinator, flow.id, "pick", candidate=3)
    assert wrong.value.code == "candidate_out_of_range"
    with pytest.raises(FlowStalled) as foreign:
        poll(fake, coordinator, flow.id, "pick", candidate_asset_id="asset_" + "f" * 32)
    assert foreign.value.code == "candidate_not_in_this_flow"
    flow = poll(fake, coordinator, flow.id, "pick", candidate_asset_id=chosen)
    pick = flow.stage("pick")
    assert pick.state == "succeeded" and pick.data["choice"] == 2 and pick.data["chosen_by"] == "user"
    assert flow.state == "running" and fake.requests[-1].operation == "video.generate"
    with pytest.raises(FlowStalled) as late:
        poll(fake, coordinator, flow.id, "pick", candidate=0)
    assert late.value.code == "flow_is_not_awaiting_pick"
    assert store.get_provenance(flow.outputs["picked"]).parent_asset_ids == [chosen]


def test_every_product_has_provenance_and_lineage_back_to_the_flow(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="auto", candidates=2)
    fake.finish_designs(flow)
    flow = poll(fake, coordinator, flow.id)
    fake.finish_animate(flow)
    flow = poll(fake, coordinator, flow.id)
    out = flow.outputs
    parents = {name: store.get_asset(out[name]).parent_asset_ids for name in out}
    assert parents["rest"] == parents["drive"] == parents["labels"] == []
    assert parents["picked"] == [flow.stage("design").asset_ids[flow.stage("pick").data["choice"]]]
    assert parents["frames"] == [out["video"]] and parents["sheet"] == [out["frames"]]
    assert set(parents["bundle"]) == {out["sheet"], out["transparent"]}
    for name in ("rest", "drive", "labels", "picked", "frames", "sheet", "transparent", "bundle"):
        asset, provenance = store.get_asset(out[name]), store.get_provenance(out[name])
        assert provenance.parent_asset_ids == asset.parent_asset_ids
        assert provenance.parameters["mech_flow"] == flow.id and provenance.output_sha256 == asset.sha256
        assert provenance.operation.startswith("mech_flow.") or provenance.operation == "asset.pack"
        assert set(provenance.reference_asset_hashes) == set(asset.parent_asset_ids)
        for parent in asset.parent_asset_ids:
            assert provenance.reference_asset_hashes[parent] == store.get_asset(parent).sha256
        assert store.get_job(asset.job_id).status == JobStatus.SUCCEEDED
    assert store.get_asset(out["drive"]).mime_type == "video/mp4" and store.get_asset(out["drive"]).duration_sec > 2.9


def test_sheet_and_transparent_outputs_are_real_and_transparent(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="auto", candidates=1)
    fake.finish_designs(flow)
    flow = poll(fake, coordinator, flow.id)
    fake.finish_animate(flow)
    flow = poll(fake, coordinator, flow.id)
    assert flow.state == "succeeded", [(s.name, s.error_code, s.data.get("error_message")) for s in flow.stages]
    cut = flow.stage("frames").data["cutout"]
    assert cut["chroma"] == 49 and cut["matte"] == 0 and cut["matting"].startswith("unavailable"), "推定が無い環境ではクロマキー"
    assert store.get_provenance(flow.outputs["frames"]).parameters["cutout"] == cut
    sheet = Image.open(store.asset_path(flow.outputs["sheet"]))
    assert sheet.mode == "RGBA" and sheet.getchannel("A").getextrema() == (0, 255)
    cell = flow.stage("sheet").data["cell"]
    assert sheet.width == 8 * cell[0] and sheet.height == 7 * cell[1], "49 コマ・8 列"
    meta = store.get_provenance(flow.outputs["sheet"]).parameters["aseprite"]
    assert len(meta["frames"]) == 49 and meta["frames"][0]["duration"] == 62 and meta["meta"]["frameTags"][0]["name"] == "walk"
    transparent = store.get_asset(flow.outputs["transparent"])
    assert transparent.mime_type == ("video/webm" if media.has_vp9_alpha() else "image/png")
    with zipfile.ZipFile(store.asset_path(flow.outputs["bundle"])) as bundle:
        names = bundle.namelist()
    assert any(n.endswith("-sheet.png") for n in names) and any(n.endswith("-sheet.json") for n in names) and any(n.endswith(".apng") for n in names)
    frames_zip = zipfile.ZipFile(store.asset_path(flow.outputs["frames"]))
    assert frames_zip.namelist() == [f"frame-{i:04d}.png" for i in range(49)]
    first = Image.open(io.BytesIO(frames_zip.read("frame-0000.png")))
    assert first.mode == "RGBA" and first.getpixel((2, 2))[3] == 0, "背景は透明になる"


def test_failed_job_stops_the_flow_and_retry_only_reruns_that_stage(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="auto", candidates=2)
    store.update_job(flow.stage("design").job_ids[0], status=JobStatus.FAILED, error=ErrorDetail(code="out_of_memory", message="x"))
    asset = import_asset_bytes(store, fake.candidate_png(flow, 1), purpose="source")
    store.update_job(flow.stage("design").job_ids[1], status=JobStatus.SUCCEEDED, progress=1, asset_ids=[asset.id])
    flow = poll(fake, coordinator, flow.id)
    assert flow.state == "failed" and flow.stage("design").error_code == "out_of_memory"
    assert flow.stage("pick").state == "pending" and len(fake.requests) == 2, "失敗したので先へ進まない"
    assert poll(fake, coordinator, flow.id).state == "failed", "失敗は終端"
    with pytest.raises(FlowStalled) as wrong:
        poll(fake, coordinator, flow.id, "retry", expected_stage="animate")
    assert wrong.value.code == "flow_retry_stage_changed"
    rest_before = flow.outputs["rest"]
    flow = poll(fake, coordinator, flow.id, "retry", expected_stage="design")
    assert flow.state == "running" and flow.stage("design").attempts == 2 and len(fake.requests) == 4
    assert flow.outputs["rest"] == rest_before, "前の段の成果は動かさない"
    assert flow.stage("proxy").attempts == 1


def test_submission_rejected_by_the_host_fails_the_stage_with_its_code(tmp_path: Path) -> None:
    from fastapi import HTTPException

    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)

    async def refuse(_: JobRequest) -> str:
        raise HTTPException(status_code=403, detail={"code": "host_capability_not_granted"})

    fake.submit = refuse  # type: ignore[method-assign]
    flow = start(fake, coordinator, mode="auto")
    assert flow.state == "failed" and flow.stage("design").error_code == "host_capability_not_granted"
    assert flow.stage("proxy").state == "succeeded"


def test_cancel_skips_the_stages_not_started_and_is_terminal(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="confirm", candidates=1)
    flow = poll(fake, coordinator, flow.id, "cancel")
    assert flow.state == "canceled"
    assert [s.state for s in flow.stages] == ["succeeded", "running", "skipped", "skipped", "skipped", "skipped"]
    with pytest.raises(FlowStalled):
        poll(fake, coordinator, flow.id, "cancel")


def test_cutout_that_removes_everything_fails_the_frames_stage_instead_of_shipping_blank_sheets(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    flow = start(fake, coordinator, mode="auto", candidates=1)
    fake.finish_designs(flow)
    flow = poll(fake, coordinator, flow.id)
    blank = media.encode_mp4([Image.new("RGB", (W, H), (0, 177, 64))] * 4, tmp_path / "blank.mp4", tmp_path, FPS)
    video = import_asset_bytes(store, blank.read_bytes(), purpose="source", media_type="video/mp4")
    store.update_job(flow.stage("animate").job_ids[0], status=JobStatus.SUCCEEDED, progress=1, asset_ids=[video.id])
    flow = poll(fake, coordinator, flow.id)
    assert flow.state == "failed" and flow.stage("frames").error_code == "frames_empty_after_cutout"
    assert flow.stage("sheet").state == "pending"
    # 失敗した frames の job も閉じている（running のまま残さない）
    assert all(job.status != JobStatus.RUNNING for job in store.list_jobs(50)
               if job.request.constraints.get("mech_flow_stage") == "frames")


# ── 契約 ───────────────────────────────────────────────────────────────
def test_request_contract_bounds() -> None:
    assert request().candidates == 4 and request().mode == "confirm" and request().action == "walk"
    for bad in ({"system": "bio"}, {"mech_type": "tank"}, {"action": "fly"}, {"candidates": 5}, {"candidates": 0},
                {"name": ""}, {"extra_prompt": "x" * 501}, {"seed": -1}, {"unknown": 1}):
        with pytest.raises(ValueError):
            request(**bad)
    with pytest.raises(ValueError):
        MechFlowActionRequest(flow_id="mechflow_" + "a" * 32, action="pick")
    with pytest.raises(ValueError):
        MechFlowActionRequest(flow_id="mechflow_" + "a" * 32, action="retry")
    with pytest.raises(ValueError):
        MechFlowPickRequest(flow_id="mechflow_" + "a" * 32, candidate=1, candidate_asset_id="asset_" + "a" * 32)
    assert MechFlowPickRequest(flow_id="mechflow_" + "a" * 32, candidate=1).as_action().action == "pick"


ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize(("name", "model"), [
    ("mech-flow-request.json", MechFlowRequest), ("mech-flow-action.json", MechFlowActionRequest),
    ("mech-flow-pick.json", MechFlowPickRequest)])
def test_published_schemas_match_the_models(name: str, model: Any) -> None:
    published = json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))
    assert published == model.model_json_schema(), f"schemas/{name} is stale: regenerate it from the model"


def test_agent_tools_are_declared_additively_in_addon_json() -> None:
    addon = json.loads((ROOT / "addon.json").read_text(encoding="utf-8"))
    tools = {t["id"]: t for t in addon["contributions"]["agent_tools"]}
    expected = {"media.mech.flow.start": ("/addon/v1/agent/mech-flow/start", "/schemas/mech-flow-request.json"),
                "media.mech.flow.status": ("/addon/v1/agent/mech-flow/status", "/schemas/mech-flow-action.json"),
                "media.mech.flow.pick": ("/addon/v1/agent/mech-flow/pick", "/schemas/mech-flow-pick.json")}
    for tool, (endpoint, schema) in expected.items():
        assert tools[tool]["endpoint"] == endpoint and tools[tool]["schema_path"] == schema
        assert tools[tool]["permission"] == "workflows.run" and (ROOT / schema.lstrip("/")).is_file()
    assert "media.pipeline.start" in tools and "media.pack" in tools, "既存の道具は残る"


# ── 動画のコマの背景除去: 形の推定（BiRefNet）→ 使えないコマだけクロマキー ─────────────
def _run_frames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, masks) -> Any:
    """animate まで偽で進め、frames 段の背景除去だけを `masks`（matte_masks の代わり）で動かす。"""
    from mediaforge import matting
    from mediaforge.mech_flow import imaging

    store = make_store(tmp_path)
    fake, coordinator = Fake(store), coordinator_for(store)
    runtime, weights = Path(__import__("sys").executable), tmp_path / "model.onnx"
    weights.write_bytes(b"x")
    fake.matting = lambda: (runtime, weights)
    monkeypatch.setattr(matting, "matte_masks", masks)
    flow = start(fake, coordinator, mode="auto", candidates=1)
    fake.finish_designs(flow)
    flow = poll(fake, coordinator, flow.id)
    fake.finish_animate(flow)
    flow = poll(fake, coordinator, flow.id)
    assert imaging  # 取り込み確認
    return store, flow


def fake_masks(fail: set[int] = frozenset(), unavailable: bool = False):
    """推定の代わり: クロマキーの alpha をマスクとして書く（実際の BiRefNet は走らせない）。"""
    from mediaforge import matting
    from mediaforge.mech_flow import imaging

    def run(pairs, **kwargs):
        if unavailable:
            raise matting.MattingUnavailable("image runtime is not installed")
        out = []
        for i, (src, mask) in enumerate(pairs):
            if i in fail:
                out.append("onnx failed")
                continue
            imaging.key_alpha(Image.open(src).convert("RGB")).save(mask)
            out.append(None)
        return out

    return run


def test_frames_use_the_estimated_matte_when_available_and_despill_the_edge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, flow = _run_frames(tmp_path, monkeypatch, fake_masks())
    assert flow.state == "succeeded"
    cut = flow.stage("frames").data["cutout"]
    assert cut["matte"] == 49 and cut["chroma"] == 0 and cut["matting"] == "used" and cut["chroma_frames"] == {}
    assert "matte.birefnet" in store.get_provenance(flow.outputs["frames"]).postprocessing
    first = Image.open(io.BytesIO(zipfile.ZipFile(store.asset_path(flow.outputs["frames"])).read("frame-0000.png")))
    assert first.getpixel((2, 2))[3] == 0


def test_frames_fall_back_to_chroma_key_for_only_the_frames_the_estimate_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, flow = _run_frames(tmp_path, monkeypatch, fake_masks(fail={3, 5}))
    assert flow.state == "succeeded"
    cut = flow.stage("frames").data["cutout"]
    assert (cut["matte"], cut["chroma"]) == (47, 2) and set(cut["chroma_frames"]) == {"3", "5"}
    assert cut["chroma_frames"]["3"] == "onnx failed"
    assert "matte.birefnet" in store.get_provenance(flow.outputs["frames"]).postprocessing
    assert "chroma.key" in store.get_provenance(flow.outputs["frames"]).postprocessing


def test_frames_fall_back_entirely_when_the_estimate_route_is_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, flow = _run_frames(tmp_path, monkeypatch, fake_masks(unavailable=True))
    assert flow.state == "succeeded"
    cut = flow.stage("frames").data["cutout"]
    assert (cut["matte"], cut["chroma"]) == (0, 49) and "image runtime is not installed" in cut["matting"]


def test_matte_masks_run_all_frames_in_one_process_and_report_per_frame_failures(tmp_path: Path) -> None:
    """matte.py の複数枚の取り決め（1 process・1 枚の失敗は他を止めない）を、本物の onnx 無しの偽の worker で確かめる。"""
    import os
    import sys
    from mediaforge import matting

    log = tmp_path / "starts.log"
    fake_python = tmp_path / "python"
    fake_python.write_text(f"""#!{sys.executable}
import json, sys
from PIL import Image
open({str(log)!r}, "a").write("start\\n")
request = json.loads(sys.stdin.readline())
items = []
for item in request["items"]:
    if "0001" in item["image_path"]:
        items.append({{"ok": False, "message": "boom"}})
    else:
        Image.new("L", (4, 4), 255).save(item["mask_path"]); items.append({{"ok": True}})
print(json.dumps({{"type": "result", "items": items}}))
""")
    fake_python.chmod(0o755)
    weights = tmp_path / "m.onnx"
    weights.write_bytes(b"x")
    pairs = [(tmp_path / f"src-{i:04d}.png", tmp_path / f"mask-{i:04d}.png") for i in range(3)]
    result = matting.matte_masks(pairs, runtime_python=fake_python, model_path=weights, repository_root=tmp_path)
    assert result == [None, "boom", None]
    assert log.read_text().count("start") == 1, "3 枚でも process は 1 回"
    with pytest.raises(matting.MattingUnavailable):
        matting.matte_masks(pairs, runtime_python=None, model_path=weights, repository_root=tmp_path)
    assert os.path.exists(pairs[0][1]) and not os.path.exists(pairs[1][1])


def test_real_birefnet_matte_batch_when_a_runtime_is_given(tmp_path: Path) -> None:
    """実物の BiRefNet（CPU・数秒）。画像ランタイムの Python と重みを環境変数で渡したときだけ流れる（書くだけ・既定は skip）。

    MEDIA_FORGE_TEST_MATTE_PYTHON=<rocm-torch の .venv/bin/python> MEDIA_FORGE_TEST_MATTE_WEIGHTS=<.../onnx/model.onnx>
    """
    import os

    from mediaforge import matting
    from mediaforge.mech_flow import imaging

    python, weights = os.environ.get("MEDIA_FORGE_TEST_MATTE_PYTHON"), os.environ.get("MEDIA_FORGE_TEST_MATTE_WEIGHTS")
    if not python or not weights:
        pytest.skip("set MEDIA_FORGE_TEST_MATTE_PYTHON / MEDIA_FORGE_TEST_MATTE_WEIGHTS to run the real BiRefNet")
    spec = proxy.make_spec("ancient", "biped")
    frames = proxy.drive_frames(spec, "walk", 3)
    cut, report = imaging.cutout_frames(frames, tmp_path, runtime_python=Path(python), weights=Path(weights))
    assert len(cut) == 3 and report["matting"] == "used" and report["matte"] + report["chroma"] == 3
