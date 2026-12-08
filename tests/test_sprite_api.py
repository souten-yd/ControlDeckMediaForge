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


def test_vfx_requires_exactly_one_source(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        for body in ({}, {"preset": "a", "source": {"format": "x"}}, {"preset": "a", "size": [0, 4]}):
            response = client.post("/addon/v1/agent/sprite/vfx", json={"input": body}, headers=headers)
            assert response.status_code == 422, body
