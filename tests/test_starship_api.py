"""艦船工廠の HTTP（画面 /api/v1/starship/*）と agent（/addon/v1/agent/starship/*）。

目的: 2 つの口が同じ本体を呼ぶこと（出力が同一）、艦隊が既存の image.generate job で作られること、
      取り付け位置の保存と書き出しが既存の素材・provenance・lineage に乗ること。
根拠: docs/design-starship-foundry.md §4。fake worker で動かす（GPU・モデル・ネットは使わない）。
"""
import io
import json
import zipfile
from pathlib import Path

from PIL import Image

from conftest import wait_terminal
from mediaforge import starship
from test_host_execution import host_client


def agent(client, headers, name, body):
    return client.post(f"/addon/v1/agent/starship/{name}", json={"input": body, "correlation": {"job_id": "host-starship"}},
                       headers=headers)


def ship_asset(client, side=(96, 64), colour=(30, 30, 30, 255), body=(40, 20, 60, 40)):
    """平らな背景の上に船があるだけの画像 asset を、既存の生成 job で作った asset の子として登録する代わりに生成 job で作る。"""
    created = client.post("/api/v1/jobs", json={"operation": "image.generate", "intent": "ship",
                                                "constraints": {"width": side[0], "height": side[1]}}).json()
    return wait_terminal(client, created["id"])["asset_ids"][0]


HARDPOINTS = {"version": 1, "width": 96, "height": 64, "bow": [95, 32],
              "points": [{"id": "t1", "kind": "turret", "x": 40, "y": 20, "angle": -45, "size": 12}]}


# ── 同一性 ───────────────────────────────────────────────────────────────
def test_catalog_and_brief_are_identical_over_http_and_agent(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        api = client.get("/api/v1/starship/catalog")
        tool = agent(client, headers, "catalog", {})
        assert api.status_code == tool.status_code == 200
        assert api.json() == tool.json() == starship.catalog()
        body = {"faction": "pirate", "ship_class": "carrier", "view": "top_down", "extra": "scarred"}
        a = client.post("/api/v1/starship/brief", json=body)
        b = agent(client, headers, "brief", body)
        assert a.status_code == b.status_code == 200
        assert a.json() == b.json() == starship.brief("pirate", "carrier", "top_down", "scarred", envelope=FITTED)
        # agent の封筒なしの形も同じ（画面は封筒を使わない）
        assert client.post("/api/v1/starship/brief", json={"input": body}).json() == a.json()


def test_the_agent_routes_need_the_host_and_bad_input_is_a_422_with_a_code(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        assert client.post("/addon/v1/agent/starship/catalog", json={"input": {}}).status_code in (401, 403)
        for path, body, code in [
            ("brief", {"faction": "x", "ship_class": "cruiser", "view": "side"}, "unknown_faction"),
            ("brief", {"faction": "bio", "ship_class": "cruiser", "view": "side", "extra": 5}, "invalid_starship_request"),
            ("brief", {"faction": "bio", "ship_class": "cruiser", "view": "side", "model": "x"}, "invalid_starship_request"),
            ("fleet", {"faction": "bio", "classes": ["cruiser", "cruiser"], "view": "side"}, "invalid_starship_request"),
            ("hardpoints", {"asset_id": "nope", "doc": {}}, "invalid_starship_request"),
        ]:
            api = client.post(f"/api/v1/starship/{path}", json=body)
            tool = agent(client, headers, path, body)
            assert api.status_code == tool.status_code == 422, (path, api.text)
            assert api.json()["detail"]["code"] == tool.json()["detail"]["code"] == code
        assert client.post("/api/v1/starship/brief", json=[1]).status_code == 422
        # ホストの path は受け取らない（AGENTS.md の守り 4）
        assert agent(client, headers, "export", {"items": [{"asset_id": "asset_" + "0" * 32}], "path": "/etc/passwd"}).status_code == 422


# 偽の環境の生成の上限（入っているモデルの最小。app.size_envelope）。目録の views はここへ縮んで返る。
FITTED = {"max_side": 1024, "max_pixels": 1024 * 1024, "multiple_of": 16}


# ── 艦隊 ─────────────────────────────────────────────────────────────────
def test_the_screen_fleet_submits_one_image_job_per_ship_and_returns_immediately(client):
    response = client.post("/api/v1/starship/fleet", json={
        "faction": "machine", "classes": ["corvette", "cruiser"], "view": "side", "count": 2, "seed": 7})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_id"].startswith("starship_") and body["view"] == "side"
    assert [(j["ship_class"], j["index"], j["seed"]) for j in body["jobs"]] == [
        ("corvette", 0, 7), ("corvette", 1, 8), ("cruiser", 0, 9), ("cruiser", 1, 10)]
    for entry in body["jobs"]:
        job = wait_terminal(client, entry["job_id"], timeout=20)
        assert job["status"] == "succeeded" and len(job["asset_ids"]) == 1
        request = client.get(f"/api/v1/jobs/{entry['job_id']}").json()["request"]
        assert request["operation"] == "image.generate" and request["model_policy"] == "auto"
        assert request["constraints"]["starship"]["batch_id"] == body["batch_id"]
        assert (request["constraints"]["width"], request["constraints"]["height"]) == (1024, 576)  # 目録の 1344×768 は、入っているモデルの上限（1024²）へ縦横比のまま縮む
        assert "machine intelligence" in request["intent"]


def test_naming_a_model_makes_the_policy_manual(client):
    response = client.post("/api/v1/starship/fleet", json={
        "faction": "bio", "classes": ["destroyer"], "view": "side", "model_id": "no-such/model"})
    assert response.status_code == 200
    (entry,) = response.json()["jobs"]
    request = client.get(f"/api/v1/jobs/{entry['job_id']}").json()["request"]
    assert (request["model_policy"], request["model_id"]) == ("manual", "no-such/model")
    assert wait_terminal(client, entry["job_id"], timeout=20)["status"] == "failed"  # 未導入の名指しは隠さず失敗として返る


def test_the_agent_fleet_waits_for_each_job_with_a_host_lease(tmp_path: Path):
    client, headers, state = host_client(tmp_path)
    with client:
        response = agent(client, headers, "fleet", {"faction": "advanced", "classes": ["corvette", "destroyer"], "view": "side", "seed": 5})
        assert response.status_code == 200, response.text
        body = response.json()
        assert [j["status"] for j in body["jobs"]] == ["succeeded", "succeeded"]
        assert all(len(j["asset_ids"]) == 1 for j in body["jobs"])
        assert len(state["resource_requests"]) == 2  # 1 件ずつ、Host の lease を取って直列に走る


# ── 取り付け位置の保存 ─────────────────────────────────────────────────────
def zip_of(client, asset_id):
    return zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/assets/{asset_id}/content").content))


def test_hardpoints_are_saved_as_a_child_asset_with_provenance(client):
    source = ship_asset(client)
    response = client.post("/api/v1/starship/hardpoints", json={"asset_id": source, "doc": HARDPOINTS})
    assert response.status_code == 200, response.text
    body = response.json()
    png_id, bundle_id = body["asset_ids"]
    assert body["hardpoints"]["points"][0]["angle"] == 315
    assert client.get(f"/api/v1/assets/{png_id}").json()["parent_asset_ids"] == [source]
    provenance = client.get(f"/api/v1/assets/{png_id}/provenance").json()
    assert provenance["operation"] == "starship.hardpoints" and provenance["parent_asset_ids"] == [source]
    assert json.loads(zip_of(client, bundle_id).read("hardpoints.json")) == body["hardpoints"]
    assert client.get(f"/api/v1/assets/{png_id}/content").content == client.get(f"/api/v1/assets/{source}/content").content


def test_saved_hardpoints_can_be_read_back_and_a_missing_one_is_404(client):
    source = ship_asset(client)
    miss = client.get("/api/v1/starship/hardpoints", params={"asset_id": source})
    assert (miss.status_code, miss.json()["detail"]["code"]) == (404, "hardpoints_not_found")
    saved = client.post("/api/v1/starship/hardpoints", json={"asset_id": source, "doc": HARDPOINTS}).json()
    again = {**HARDPOINTS, "points": [{"id": "n", "kind": "engine", "x": 5, "y": 5}]}
    newest = client.post("/api/v1/starship/hardpoints", json={"asset_id": source, "doc": again}).json()
    got = client.get("/api/v1/starship/hardpoints", params={"asset_id": source})
    assert got.status_code == 200 and got.json() == {"hardpoints": newest["hardpoints"]} != {"hardpoints": saved["hardpoints"]}
    assert client.get("/api/v1/starship/hardpoints").status_code == 422
    assert client.get("/api/v1/starship/hardpoints", params={"asset_id": "asset_" + "0" * 32}).status_code == 404


def test_the_embedded_ws_rpc_returns_what_http_returns(tmp_path: Path):
    client, headers, _ = host_client(tmp_path, token="valid-user")

    def ws_call(_client, method, params):
        with client.websocket_connect("/ws", headers=headers) as socket:
            socket.send_json({"id": "r1", "method": method, "params": params})
            reply = socket.receive_json()
        assert "result" in reply, reply
        return reply["result"]

    with client:
        source = ship_asset(client)
        body = {"faction": "bio", "ship_class": "cruiser", "view": "side"}
        calls = [("catalog", {}, starship.catalog()), ("brief", body, starship.brief("bio", "cruiser", "side", envelope=FITTED))]
        for name, params, expected in calls:
            assert ws_call(client, f"starship.{name}", params) == expected
        saved = ws_call(client, "starship.hardpoints", {"asset_id": source, "doc": HARDPOINTS})
        assert ws_call(client, "starship.hardpoints.get", {"asset_id": source}) == {"hardpoints": saved["hardpoints"]}
        exported = ws_call(client, "starship.export", {"items": [{"asset_id": source}], "sizes": [128], "formats": ["sheet"]})
        assert exported["items"][0]["files"] == ["ship.png", "sheet.json", "sheet.png", "ship_128.png"]
        fleet = ws_call(client, "starship.fleet", {"faction": "bio", "classes": ["corvette"], "view": "side", "seed": 3})
        assert fleet["jobs"][0]["job_id"] and fleet["jobs"][0]["seed"] == 3


def test_hardpoints_refuse_a_mismatch_an_unknown_asset_and_a_bad_document(client):
    source = ship_asset(client)
    wrong_size = {**HARDPOINTS, "width": 97}
    r = client.post("/api/v1/starship/hardpoints", json={"asset_id": source, "doc": wrong_size})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "hardpoints_size_mismatch")
    outside = {**HARDPOINTS, "points": [{"id": "a", "kind": "light", "x": 96, "y": 1}]}
    r = client.post("/api/v1/starship/hardpoints", json={"asset_id": source, "doc": outside})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "hardpoint_out_of_image")
    r = client.post("/api/v1/starship/hardpoints", json={"asset_id": "asset_" + "0" * 32, "doc": HARDPOINTS})
    assert (r.status_code, r.json()["detail"]["code"]) == (404, "asset_not_found")


# ── 書き出し ─────────────────────────────────────────────────────────────
def test_export_makes_a_png_and_a_bundle_with_hardpoints_and_a_shrunken_sprite(client):
    source = ship_asset(client)
    response = client.post("/api/v1/starship/export", json={
        "items": [{"asset_id": source, "hardpoints": HARDPOINTS}], "sizes": [32], "formats": ["png", "json", "sprite"]})
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert item["source_asset_id"] == source and item["transparency"] in {"background_cut", "background_not_flat", "already_transparent"}
    assert item["files"] == ["ship.png", "hardpoints.json", "ship_32.png", "sprite_32.png"]
    image = Image.open(io.BytesIO(client.get(f"/api/v1/assets/{item['png_asset_id']}/content").content))
    assert image.size == (96, 64) and image.mode == "RGBA"
    names = set(zip_of(client, item["bundle_asset_id"]).namelist())
    assert names == {"hardpoints.json", "ship_32.png", "sprite_32.png"}
    small = Image.open(io.BytesIO(zip_of(client, item["bundle_asset_id"]).read("sprite_32.png")))
    assert max(small.size) <= 32
    provenance = client.get(f"/api/v1/assets/{item['png_asset_id']}/provenance").json()
    assert provenance["operation"] == "starship.export" and provenance["parent_asset_ids"] == [source]


def test_export_cuts_a_flat_background_and_defaults_to_png_and_json(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        source = ship_asset(client, side=(256, 192))
        # 平らな背景＋中央に別の色の船にした素材（既存の素材を内容ごと差し替えず、export が読む画素だけを検査する）
        from mediaforge.starship_outputs import export_items
        flat = Image.new("RGBA", (256, 192), (20, 20, 24, 255))
        for x in range(80, 180):
            for y in range(60, 130):
                flat.putpixel((x, y), (220, 200, 120, 255))
        store = client.app.state.store
        path = store.asset_path(source)
        flat.save(path, format="PNG")
        a = export_items(store, [{"asset_id": source}])
        b = agent(client, headers, "export", {"items": [{"asset_id": source}]}).json()
        for item in (a["items"][0], b["items"][0]):
            assert item["transparency"] == "background_cut" and item["files"] == ["ship.png"]
            out = Image.open(io.BytesIO(client.get(f"/api/v1/assets/{item['png_asset_id']}/content").content)).convert("RGBA")
            assert out.getpixel((0, 0))[3] == 0 and out.getpixel((128, 96))[3] == 255


def test_export_refuses_bad_options(client):
    source = ship_asset(client)
    for body in ({"items": []}, {"items": [{"asset_id": source}], "sizes": [4]}, {"items": [{"asset_id": source}], "formats": ["gif"]},
                 {"items": [{"asset_id": source, "hardpoints": {**HARDPOINTS, "width": 1}}]}):
        assert client.post("/api/v1/starship/export", json=body).status_code == 422, body
    assert client.post("/api/v1/starship/export", json={"items": [{"asset_id": "asset_" + "1" * 32}]}).status_code == 404
