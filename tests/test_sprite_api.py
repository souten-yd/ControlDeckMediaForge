"""MCP `media.sprite.postprocess` と画面用 `/api/v1/sprite/postprocess`。
目的: 既存の asset から、ドット絵（PNG・シート・zip の束）を決定論で作り、asset・provenance・parent を残す。
根拠: docs/design-game-asset-authoring.md §8.3。GPU・モデルは使わない（fake worker で元画像を作る）。"""
import io
import json
import zipfile
from pathlib import Path

from PIL import Image

from test_host_execution import generate_input, host_client
from conftest import wait_terminal


def make_assets(client, count):
    ids = []
    for index in range(count):
        created = client.post("/api/v1/jobs", json=generate_input(f"robot source {index}")).json()
        ids.append(wait_terminal(client, created["id"])["asset_ids"][0])
    return ids


def call(client, headers, body):
    return client.post("/addon/v1/agent/sprite/postprocess",
                       json={"input": body, "correlation": {"job_id": "host-sprite"}}, headers=headers)


def test_single_image_becomes_a_pixel_sprite_with_provenance(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        (source,) = make_assets(client, 1)
        response = call(client, headers, {"asset_ids": [source], "name": "hero",
                                          "sprite": {"size": 16, "palette": "gameboy"}})
        assert response.status_code == 200, response.text
        body = response.json()
        asset_id = body["asset_ids"][0]
        meta = client.get(f"/api/v1/assets/{asset_id}").json()
        assert (meta["width"], meta["height"]) == (16, 16)
        assert meta["parent_asset_ids"] == [source]
        provenance = client.get(f"/api/v1/assets/{asset_id}/provenance").json()
        assert provenance["operation"] == "sprite.postprocess"
        assert "sprite.palette" in provenance["postprocessing"]
        image = Image.open(io.BytesIO(client.get(f"/api/v1/assets/{asset_id}/content").content)).convert("RGBA")
        allowed = {(0x0f, 0x38, 0x0f), (0x30, 0x62, 0x30), (0x8b, 0xac, 0x0f), (0x9b, 0xbc, 0x0f)}
        assert {p[:3] for p in image.get_flattened_data() if p[3]} <= allowed


def test_frames_become_sheet_json_gif_and_rgb565_in_one_zip(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        sources = make_assets(client, 3)
        response = call(client, headers, {
            "asset_ids": sources, "name": "walk", "sprite": {"size": 16},
            "animation": {"tag": "walk", "fps": 10}, "outputs": ["sheet", "gif", "apng", "rgb565"]})
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["asset_ids"]) == 2
        bundle = client.get(f"/api/v1/assets/{body['asset_ids'][1]}/content").content
        names = set(zipfile.ZipFile(io.BytesIO(bundle)).namelist())
        assert {"walk.json", "walk.gif", "walk.apng", "walk.rgb565.json", "walk_000.rgb565"} <= names
        document = json.loads(zipfile.ZipFile(io.BytesIO(bundle)).read("walk.json"))
        assert len(document["frames"]) == 3 and document["frames"][0]["duration"] == 100
        assert document["meta"]["frameTags"][0]["name"] == "walk"
        raw = zipfile.ZipFile(io.BytesIO(bundle)).read("walk_000.rgb565")
        assert len(raw) == 16 * 16 * 2
        sheet = client.get(f"/api/v1/assets/{body['asset_ids'][0]}").json()
        assert sheet["width"] == 48 and sheet["height"] == 16
        assert {c["validator"] for c in body["checks"]} >= {"sprite.frame_size", "sprite.loop_seam"}


def test_bad_requests_are_refused_without_creating_assets(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        (source,) = make_assets(client, 1)
        before = len(client.get("/api/v1/assets").json()["items"])
        bad = [
            {"asset_ids": [source], "sprite": {"size": 4}},
            {"asset_ids": [source], "sprite": {"palette": ["#12"]}},
            {"asset_ids": [source], "extra": 1},
            {"asset_ids": ["asset_" + "0" * 32]},
            {"asset_ids": [source], "sprite": {"grid_pitch": 99}},
        ]
        statuses = [call(client, headers, body).status_code for body in bad]
        assert statuses == [422, 422, 422, 404, 422]
        assert len(client.get("/api/v1/assets").json()["items"]) == before


def test_workspace_endpoint_matches_agent_endpoint(tmp_path: Path):
    client, _headers, _ = host_client(tmp_path)
    with client:
        (source,) = make_assets(client, 1)
        response = client.post("/api/v1/sprite/postprocess", json={"asset_ids": [source]})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "succeeded"


def test_host_paths_are_rejected(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        response = call(client, headers, {"asset_ids": ["/etc/passwd"], "path": "/etc/passwd"})
        assert response.status_code in (400, 422)


import pytest

from mediaforge import vfx as _vfx

needs_node = pytest.mark.skipif(not _vfx.NODE_EXECUTABLE.is_file(), reason="./mf.sh node build が未実行")


@needs_node
def test_vfx_list_and_render_through_the_same_output_stage(tmp_path: Path):
    """目的: media.sprite.vfx が GPU 不要で VFX を描き、同じ出力段（asset・zip・RGB565）へ渡す。"""
    client, headers, _ = host_client(tmp_path)
    with client:
        listed = client.post("/addon/v1/agent/sprite/vfx", json={"input": {"list": True, "find": "explosion"}},
                             headers=headers)
        assert listed.status_code == 200, listed.text
        names = list(listed.json()["presets"])
        assert names
        response = client.post("/addon/v1/agent/sprite/vfx", json={"input": {
            "preset": names[0], "name": "boom", "outputs": ["sheet", "gif", "rgb565"]}}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        again = client.post("/api/v1/sprite/vfx", json={"preset": names[0], "name": "boom"}).json()
        a = client.get(f"/api/v1/assets/{body['asset_ids'][0]}").json()
        b = client.get(f"/api/v1/assets/{again['asset_ids'][0]}").json()
        assert a["sha256"] == b["sha256"]  # 決定論
        bundle = client.get(f"/api/v1/assets/{body['asset_ids'][1]}/content").content
        members = set(zipfile.ZipFile(io.BytesIO(bundle)).namelist())
        assert {"boom.json", "boom.gif", "boom.rgb565.json"} <= members
        provenance = client.get(f"/api/v1/assets/{body['asset_ids'][0]}/provenance").json()
        assert provenance["operation"] == "sprite.vfx" and "vfx.pixelbolt" in provenance["postprocessing"]


@needs_node
def test_vfx_autotile_delivers_testmap_masks_tsx_and_tres_in_the_zip(tmp_path: Path):
    """目的: autotile の source を渡すと、frames のシートに加えて試験マップ・マスク表・Tiled .tsx・Godot .tres が
    zip の autotile/ に入って返る（ChaosDiving が CLI を直接呼んで代用していた不足）。"""
    ground = json.loads((_vfx.PIXELBOLT_CLI.parents[1] / "examples" / "ground.autotile.json").read_text())
    client, headers, _ = host_client(tmp_path)
    with client:
        response = client.post("/addon/v1/agent/sprite/vfx", json={"input": {"source": ground, "name": "ground"}}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["asset_ids"]) == 2
        bundle = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/assets/{body['asset_ids'][1]}/content").content))
        members = set(bundle.namelist())
        assert {"autotile/testmap.png", "autotile/masks.json", "autotile/ground.tsx", "autotile/ground.tileset.tres",
                "autotile/ground.png", "ground.json"} <= members
        assert "ground.gif" not in members  # タイルを GIF で動かさない
        sheet = json.loads(bundle.read("ground.json"))
        assert sheet["frames"][0]["filename"].startswith("ground-")  # コマ名はタイルの名前（マスク）
        provenance = client.get(f"/api/v1/assets/{body['asset_ids'][0]}/provenance").json()
        assert "vfx.autotile" in provenance["postprocessing"]
        for bad in ({"source": ground, "ramp": ["#000", "#fff"]}, {"source": ground, "size": [8, 8]}):
            assert client.post("/api/v1/sprite/vfx", json=bad).status_code == 422


@needs_node
def test_vfx_ramp_recolors_to_the_given_palette_in_one_call(tmp_path: Path):
    """目的: ramp を渡すと、出力の色が輝度の段に沿って指定の色だけになる（透明は保つ）。provenance に ramp が残る。"""
    ramp = ["#0b1732", "#236ca0", "#5aa8d0", "#eaf8f4"]
    client, headers, _ = host_client(tmp_path)
    with client:
        response = client.post("/addon/v1/agent/sprite/vfx", json={"input": {
            "preset": "water-splash", "name": "splash", "ramp": ramp, "outputs": ["png"]}}, headers=headers)
        assert response.status_code == 200, response.text
        asset_id = response.json()["asset_ids"][0]
        image = Image.open(io.BytesIO(client.get(f"/api/v1/assets/{asset_id}/content").content)).convert("RGBA")
        allowed = {tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in ramp}
        used = {px[:3] for px in image.get_flattened_data() if px[3]}
        assert used and used <= allowed and len(used) >= 2
        provenance = client.get(f"/api/v1/assets/{asset_id}/provenance").json()
        assert "vfx.ramp" in provenance["postprocessing"] and provenance["parameters"]["ramp"] == ramp
        for bad in (["#fff"], ["red", "blue"]):
            assert client.post("/api/v1/sprite/vfx", json={"preset": "water-splash", "ramp": bad}).status_code == 422


def test_vfx_list_shows_the_mediaforge_presets(tmp_path: Path):
    """目的: 水しぶき・泡の弾け・光の筋が、vendor の preset と並んで一覧（絞り込み含む）に出る。"""
    if not _vfx.NODE_EXECUTABLE.is_file():
        pytest.skip("./mf.sh node build が未実行")
    client, headers, _ = host_client(tmp_path)
    with client:
        everything = client.post("/api/v1/sprite/vfx", json={"list": True}).json()["presets"]
        assert {"water-splash", "bubble-pop", "light-shaft", "fire-explosion"} <= set(everything)
        found = client.post("/api/v1/sprite/vfx", json={"list": True, "find": "light-shaft"}).json()["presets"]
        assert "light-shaft" in found and "water-splash" not in found


def test_vfx_requires_exactly_one_source(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        for body in ({}, {"preset": "a", "source": {"format": "x"}}, {"preset": "a", "size": [0, 4]}):
            response = client.post("/addon/v1/agent/sprite/vfx", json={"input": body}, headers=headers)
            assert response.status_code == 422, body


def recipe_client(tmp_path, monkeypatch):
    """fake worker は透過を作れないので、試験では用途を general に差し替える（背景除去は別の試験で担保）。"""
    from mediaforge import sprite_recipes
    monkeypatch.setattr(sprite_recipes, "SPRITE_BRIEF_ROLE", "general")
    return host_client(tmp_path)


def test_generate_sprite_returns_the_source_and_a_pixel_sprite(tmp_path: Path, monkeypatch):
    """目的: media.sprite.generate が image.generate を既存の経路で走らせ、後処理した asset と元の大きな画像を返す。"""
    client, headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        response = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "prompt": "a small knight", "generation_size": 256, "sprite": {"size": 16}}})
        assert response.status_code == 200, response.text
        body = response.json()
        meta = client.get(f"/api/v1/assets/{body['asset_ids'][0]}").json()
        assert (meta["width"], meta["height"]) == (16, 16)
        source = client.get(f"/api/v1/assets/{body['source_asset_id']}").json()
        assert source["width"] == 256
        assert meta["parent_asset_ids"] == [body["source_asset_id"]]


def test_turnaround_mirrors_left_and_tags_each_direction(tmp_path: Path, monkeypatch):
    client, headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        response = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "prompt": "a small knight", "kind": "turnaround", "generation_size": 256,
            "name": "knight", "sprite": {"size": 16, "remove_background": False}, "outputs": ["sheet"]}})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["directions"] == ["front", "right", "back", "left"]
        bundle = client.get(f"/api/v1/assets/{body['asset_ids'][1]}/content").content
        document = json.loads(zipfile.ZipFile(io.BytesIO(bundle)).read("knight.json"))
        assert [t["name"] for t in document["meta"]["frameTags"]] == body["directions"]
        provenance = client.get(f"/api/v1/assets/{body['asset_ids'][0]}/provenance").json()
        assert len(provenance["parent_asset_ids"]) == 3  # front + right + back（left は鏡像で GPU を使わない）


def test_procedural_idle_needs_no_model_and_keeps_the_colours(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        (source,) = make_assets(client, 1)
        small = call(client, headers, {"asset_ids": [source], "sprite": {"size": 16}}).json()["asset_ids"][0]
        jobs_before = len(client.get("/api/v1/jobs").json()["items"])
        response = client.post("/addon/v1/agent/sprite/animate", headers=headers, json={"input": {
            "base_asset_id": small, "action": "breathe", "frames": 4, "sprite": {"size": 16}}})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["method"] == "procedural"
        assert len(client.get("/api/v1/jobs").json()["items"]) == jobs_before + 1  # 画像 job は増えず、後処理の job だけ


def test_keyframe_animation_edits_each_pose_from_the_base(tmp_path: Path, monkeypatch):
    client, headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        base = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "prompt": "a small knight", "generation_size": 256, "sprite": {"size": 16}}}).json()["source_asset_id"]
        response = client.post("/addon/v1/agent/sprite/animate", headers=headers, json={"input": {
            "base_asset_id": base, "action": "attack", "generation_size": 256, "name": "atk",
            "sprite": {"size": 16, "remove_background": False}}})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["method"] == "keyframes" and len(body["frame_asset_ids"]) == 4
        sheet = client.get(f"/api/v1/assets/{body['asset_ids'][0]}").json()
        assert (sheet["width"], sheet["height"]) == (64, 16)


def test_custom_animate_draws_one_frame_per_pose_and_refuses_ambiguous_requests(tmp_path: Path, monkeypatch):
    """目的: custom の poses でコマごとに描き（AI-013）、frames だけの custom・他 action の poses は黙らず断る。"""
    from mediaforge import sprite_recipes
    seen: list[str] = []
    original = sprite_recipes.edit_request

    def spy(base, pose, seed, side, extra="", subject="character"):
        seen.append(f"{pose}|{extra}")
        return original(base, pose, seed, side, extra, subject)

    monkeypatch.setattr(sprite_recipes, "edit_request", spy)
    client, headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        base = client.post("/addon/v1/agent/sprite/generate", headers=headers, json={"input": {
            "prompt": "a small knight", "generation_size": 256, "sprite": {"size": 16}}}).json()["source_asset_id"]

        def animate(**fields):
            return client.post("/addon/v1/agent/sprite/animate", headers=headers, json={"input": {
                "base_asset_id": base, "generation_size": 256, "name": "c",
                "sprite": {"size": 16, "remove_background": False}, **fields}})

        ok = animate(action="custom", poses=["arms up", "arms level", "arms down"], description="keep the red scarf")
        assert ok.status_code == 200, ok.text
        assert len(ok.json()["frame_asset_ids"]) == 3
        assert seen == ["arms up|keep the red scarf", "arms level|keep the red scarf", "arms down|keep the red scarf"]
        assert animate(action="custom", frames=6, description="arms up").status_code == 422
        assert animate(action="custom", poses=["a", "b"], frames=3).status_code == 422
        assert animate(action="custom", poses=["only one"]).status_code == 422
        assert animate(action="walk", poses=["a", "b"]).status_code == 422
        single = animate(action="custom", description="arms up")
        assert single.status_code == 200, single.text
        assert len(single.json()["frame_asset_ids"]) == 1


def test_animate_refuses_a_tiny_base_for_model_actions_and_custom_needs_a_description(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        (source,) = make_assets(client, 1)
        small = call(client, headers, {"asset_ids": [source], "sprite": {"size": 16}}).json()["asset_ids"][0]
        refused = client.post("/addon/v1/agent/sprite/animate", headers=headers,
                              json={"input": {"base_asset_id": small, "action": "walk"}})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "base_too_small"
        custom = client.post("/addon/v1/agent/sprite/animate", headers=headers,
                             json={"input": {"base_asset_id": small, "action": "custom"}})
        assert custom.status_code == 422


def test_workspace_recipe_endpoint_runs_without_a_host_identity(tmp_path: Path, monkeypatch):
    client, _headers, _ = recipe_client(tmp_path, monkeypatch)
    with client:
        response = client.post("/api/v1/sprite/generate", json={
            "prompt": "a slime", "generation_size": 256, "sprite": {"size": 16}})
        assert response.status_code == 200, response.text
