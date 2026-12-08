"""画面（2D ゲーム素材）の口 `sprites.*`（WebSocket RPC と単体表示の HTTP）。
目的: 候補 → 選ぶ → 動作のシート → コマの編集 → 書き出しが、既存の job・asset・provenance だけで通り、画面・agent で作ったものが同じ一覧に並ぶ。
根拠: sprite_workspace.py の冒頭。GPU・モデルは使わない（fake worker）。"""
import io
import time
import zipfile
from pathlib import Path

from PIL import Image

from test_host_execution import generate_input, host_client
from conftest import wait_terminal


def rpc(socket, method, params=None, expect_ok=True):
    socket.send_json({"id": f"t-{method}", "method": method, "params": params or {}})
    while True:
        message = socket.receive_json()
        if message.get("id") == f"t-{method}":
            assert message["ok"] is expect_ok, message
            return message["result"] if expect_ok else message["error"]


def wait_idle(socket, sprite_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        project = rpc(socket, "sprites.get", {"sprite_id": sprite_id})
        if not project["job_id"]:
            return project
        time.sleep(0.1)
    raise AssertionError("sprite job did not finish")


REQUEST = {"subject": "prop", "description": "a red potion", "size": 16, "palette": {"preset": "pico8"},
           "directions": 1, "actions": ["bob", "flash"], "candidates": 2}


def test_options_lists_palettes_actions_and_counts(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        options = rpc(socket, "sprites.options")
        assert {p["id"] for p in options["palettes"]} == {"pico8", "gameboy"}
        assert {"bob", "walk", "explode"} <= {a["id"] for a in options["actions"]}
        assert options["actions"][0]["frames"] >= 2 and 1 in options["candidate_counts"]
        capabilities = client.get("/api/v1/capabilities").json()["capabilities"]
        assert capabilities["sprite.generate"]["state"] == "available"


def test_create_choose_animate_edit_export_through_one_job_each(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        created = rpc(socket, "sprites.create", {"request": REQUEST})
        assert created["state"] == "generating" and created["job_id"]
        job = client.get(f"/api/v1/jobs/{created['job_id']}").json()
        assert job["request"]["constraints"]["sprite_kind"] == "candidates"
        project = wait_idle(socket, created["id"])
        assert project["state"] == "choosing" and len(project["candidates"]) == 2
        assert client.get(f"/api/v1/jobs/{created['job_id']}").json()["status"] == "succeeded"
        candidate = project["candidates"][0]
        assert (candidate["image"]["width"], candidate["image"]["height"]) == (16, 16)
        provenance = client.get(f"/api/v1/assets/{candidate['id']}/provenance").json()
        assert provenance["operation"] == "sprite.candidate" and len(provenance["parent_asset_ids"]) == 1

        busy = rpc(socket, "sprites.animate", {"sprite_id": created["id"], "candidate_id": candidate["id"], "actions": ["bob", "flash"]})
        assert busy["state"] == "animating" and busy["chosen_candidate_id"] == candidate["id"]
        ready = wait_idle(socket, created["id"])
        assert ready["state"] == "ready"
        assert [a["action"] for a in ready["animations"]] == ["bob", "flash"]
        bob = ready["animations"][0]
        assert len(bob["frames"]) == 4 and bob["frames"][0]["enabled"] and bob["loop"] is True

        # コマを外す・並べ替える・長さを変える。もとの asset は残り、いちばん新しい版を見る。
        frames = [{"id": f["id"], "duration_ms": 200, "enabled": f["id"] != bob["frames"][1]["id"]} for f in reversed(bob["frames"])]
        edited = rpc(socket, "sprites.update_animation", {"sprite_id": created["id"], "action": "bob", "direction": 0, "loop": False, "frames": frames})
        again = next(a for a in edited["animations"] if a["action"] == "bob")
        assert [f["id"] for f in again["frames"]] == [f["id"] for f in frames]
        assert again["loop"] is False and [f["enabled"] for f in again["frames"]].count(False) == 1
        assert again["sheet"]["asset_id"] != bob["sheet"]["asset_id"]
        bad = rpc(socket, "sprites.update_animation", {"sprite_id": created["id"], "action": "bob", "direction": 0, "loop": True, "frames": frames[:2]}, expect_ok=False)
        assert bad["code"] == "invalid_sprite_request"

        sheet = rpc(socket, "sprites.export", {"sprite_id": created["id"], "format": "sheet", "scale": 2, "actions": []})
        assert sheet["files"][0]["asset_id"] and sheet["files"][0]["filename"].endswith(".png")
        png = client.get(f"/api/v1/assets/{sheet['files'][0]['asset_id']}/content").content
        assert Image.open(io.BytesIO(png)).size[0] == 16 * 2 * 4  # 4 コマ（外した 1 つを除く 3 コマ + flash の 4 コマ）× 倍率
        gif = rpc(socket, "sprites.export", {"sprite_id": created["id"], "format": "gif", "scale": 1, "actions": ["flash"]})
        names = zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/assets/{gif['files'][1]['asset_id']}/content").content)).namelist()
        assert any(name.endswith(".gif") for name in names)

        listed = rpc(socket, "sprites.list")["items"]
        assert [item["id"] for item in listed] == [created["id"]] and listed[0]["state"] == "ready" and listed[0]["action_count"] == 2
        library = rpc(socket, "library.list", {"limit": 60})["items"]
        assert any(item.get("game2d", {}).get("sprite_id") == created["id"] for item in library)


def test_cancel_stops_the_parent_job_and_keeps_finished_candidates(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        created = rpc(socket, "sprites.create", {"request": {**REQUEST, "candidates": 8}})
        rpc(socket, "jobs.cancel", {"job_id": created["job_id"]})
        project = wait_idle(socket, created["id"])
        assert client.get(f"/api/v1/jobs/{created['job_id']}").json()["status"] == "canceled"
        assert project["error_code"] == "canceled" and len(project["candidates"]) < 8


def test_assets_made_by_the_agent_flow_appear_in_the_same_list(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        source = wait_terminal(client, client.post("/api/v1/jobs", json=generate_input("robot")).json()["id"])["asset_ids"][0]
        made = client.post("/api/v1/sprite/postprocess", json={"asset_ids": [source], "name": "bot", "sprite": {"size": 16}}).json()
        listed = rpc(socket, "sprites.list")["items"]
        assert len(listed) == 1 and listed[0]["origin"] == "agent" and listed[0]["id"] == f"ext_{source}"
        project = rpc(socket, "sprites.get", {"sprite_id": listed[0]["id"]})
        assert project["candidates"][0]["id"] == made["asset_ids"][0] and project["chosen_candidate_id"] == made["asset_ids"][0]
        refused = rpc(socket, "sprites.regenerate", {"sprite_id": listed[0]["id"]}, expect_ok=False)
        assert refused["code"] == "sprite_not_editable"


def test_standalone_http_matches_the_socket(tmp_path: Path):
    client, _headers, _ = host_client(tmp_path)
    with client:
        options = client.post("/workspace-api/sprites/options", json={}).json()
        assert options["default_size"] == 32
        assert client.post("/workspace-api/sprites/get", json={"sprite_id": "spr_missing"}).status_code == 404
        assert client.get("/game2d").status_code == 200
