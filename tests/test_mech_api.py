"""メカ工房の HTTP（画面 /api/v1/mech/*）・agent（/addon/v1/agent/mech/*）・RPC（mech.*）。

目的: 3 つの口が同じ本体を呼ぶこと（出力が同一）、部品が既存の image.generate job で 1 部品 1 件作られ、できた絵が節ごとの素材（元素材の子・operation mech.part）
      になって在庫に出ること、継ぎ手の直しが新しい版として残ること、設計図の保存と書き出しが既存の素材・provenance・lineage に乗ること。
根拠: docs/design-mech-workshop.md §7。fake worker で動かす（GPU・モデル・ネットは使わない）。
"""
import io
import json
import zipfile
from pathlib import Path

from PIL import Image

from conftest import wait_terminal
from mediaforge import mech, mech_outputs
from test_host_execution import host_client

import pytest


@pytest.fixture(autouse=True)
def _recipes_without_a_base_use_the_fake_worker(monkeypatch):
    """この試験の偽の環境には FLUX.2 Klein が入っていない。recipe の base は本番では manual 指定で
    未導入なら model_unavailable になる（test_a_missing_recipe_base_*）。ここでは base 無しの recipe にして偽 worker で回す。"""
    monkeypatch.setattr(mech, "_recipe_base", lambda cat, recipe_id: None)


BIPED = ["torso_upright_standard", "head_standard", "leg_biped_standard", "arm_standard"]


def agent(client, headers, name, body):
    return client.post(f"/addon/v1/agent/mech/{name}", json={"input": body, "correlation": {"job_id": "host-mech"}}, headers=headers)


def make_parts(client, civilization, templates, **extra):
    """部品を作り、仕事の終わりを待って部品の記録を取る。{template: 記録}。"""
    response = client.post("/api/v1/mech/parts", json={"civilization": civilization, "items": [{"template": t} for t in templates], **extra})
    assert response.status_code == 200, response.text
    records = {}
    for entry in response.json()["jobs"]:
        for job_id in entry["job_ids"]:  # 部品 1 個 = 節ごとの job。全部の終わりを待つ
            assert wait_terminal(client, job_id, timeout=20)["status"] == "succeeded"
        got = client.get("/api/v1/mech/part", params={"part_id": entry["part_id"]})
        assert got.status_code == 200, got.text
        records[entry["template"]] = got.json()
    return records


def blueprint_of(records, frame="biped", civilization="imperial"):
    mounts = {"torso": {"part": records["torso_upright_standard"]["part_id"]}, "head": {"part": records["head_standard"]["part_id"]},
              "leg": {"part": records["leg_biped_standard"]["part_id"]}, "arm": {"part": records["arm_standard"]["part_id"]}}
    return {"version": 1, "civilization": civilization, "frame": frame, "mounts": mounts, "motion": {"step": 4, "lift": 14, "joint": 8}}


def zip_of(client, asset_id):
    return zipfile.ZipFile(io.BytesIO(client.get(f"/api/v1/assets/{asset_id}/content").content))


# ── 同一性 ───────────────────────────────────────────────────────────────
def test_catalog_and_brief_are_identical_over_http_agent_and_rpc(tmp_path: Path):
    client, headers, _ = host_client(tmp_path, token="valid-user")

    def ws_call(method, params):
        with client.websocket_connect("/ws", headers=headers) as socket:
            socket.send_json({"id": "r1", "method": method, "params": params})
            reply = socket.receive_json()
        assert "result" in reply, reply
        return reply["result"]

    with client:
        api, tool = client.get("/api/v1/mech/catalog"), agent(client, headers, "catalog", {})
        assert api.status_code == tool.status_code == 200
        assert api.json() == tool.json() == mech.catalog() == ws_call("mech.catalog", {})
        body = {"civilization": "pirate", "template": "weapon_cannon_heavy", "extra": "scarred"}
        a = client.post("/api/v1/mech/brief", json=body)
        assert a.status_code == 200 and a.json() == mech.brief("pirate", "weapon_cannon_heavy", "scarred") == ws_call("mech.brief", body)
        assert client.post("/api/v1/mech/brief", json={"input": body}).json() == a.json()  # 封筒ありの形も同じ
        assert ws_call("mech.inventory", {}) == client.get("/api/v1/mech/inventory").json() == {"parts": []}


def test_the_agent_routes_need_the_host_and_bad_input_is_a_422_with_a_code(tmp_path: Path):
    client, headers, _ = host_client(tmp_path)
    with client:
        assert client.post("/addon/v1/agent/mech/catalog", json={"input": {}}).status_code in (401, 403)
        for path, body, code in [
            ("brief", {"civilization": "x", "template": "arm_heavy"}, "unknown_civilization"),
            ("brief", {"civilization": "bio", "template": "nope"}, "unknown_part_template"),
            ("brief", {"civilization": "bio", "template": "arm_heavy", "extra": 5}, "invalid_mech_request"),
            ("brief", {"civilization": "bio", "template": "arm_heavy", "model": "x"}, "invalid_mech_request"),
            ("parts", {"civilization": "bio", "items": []}, "invalid_mech_request"),
            ("parts", {"civilization": "bio", "items": [{"template": "nope"}]}, "unknown_part_template"),
            ("assemble", {"blueprint": {"version": 1}}, "invalid_blueprint"),
            ("assemble", {"blueprint": {"version": 1, "civilization": "bio", "frame": "nope", "mounts": {}, "motion": {"step": 4, "lift": 14, "joint": 8}}}, "unknown_frame"),
            ("export", {"blueprint": {"version": 1}, "formats": ["zip"]}, "invalid_mech_request"),
        ]:
            api = client.post(f"/api/v1/mech/{path}", json=body)
            assert api.status_code == 422, (path, api.text)
            assert api.json()["detail"]["code"] == code, (path, api.text)
            if path != "brief":
                tool = agent(client, headers, path, body)
                assert tool.status_code == 422 and tool.json()["detail"]["code"] == code
        assert client.post("/api/v1/mech/brief", json=[1]).status_code == 422
        assert agent(client, headers, "export", {"blueprint": {}, "path": "/etc/passwd"}).status_code == 422  # ホストの path は受け取らない（AGENTS.md の守り 4）
        for bad in ("nope!", "x" * 80):
            assert client.get("/api/v1/mech/part", params={"part_id": bad}).status_code == 422
        assert client.get("/api/v1/mech/part").status_code == 422
        assert client.get("/api/v1/mech/inventory", params={"slot": "A B"}).status_code == 422


# ── 部品の生成 ────────────────────────────────────────────────────────────
def test_parts_submit_one_image_job_per_part_and_become_segment_assets_in_the_inventory(client):
    response = client.post("/api/v1/mech/parts", json={"civilization": "machine", "items": [{"template": "leg_biped_standard", "count": 2}, {"template": "head_simple"}], "seed": 7})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["batch_id"].startswith("mech_")
    assert [(j["template"], j["index"], j["seed"]) for j in body["jobs"]] == [("leg_biped_standard", 0, 7), ("leg_biped_standard", 1, 8), ("head_simple", 0, 9)]
    first = body["jobs"][0]
    assert len(first["job_ids"]) == 3 and first["job_id"] == first["job_ids"][0] and len(body["jobs"][2]["job_ids"]) == 1  # 脚は 3 節・頭は 1 節
    for job_id in first["job_ids"]:
        assert wait_terminal(client, job_id, timeout=20)["status"] == "succeeded"
    request = client.get(f"/api/v1/jobs/{first['job_id']}").json()["request"]
    assert request["operation"] == "image.generate" and request["constraints"]["mech"]["part_id"] == first["part_id"]
    assert request["constraints"]["mech"]["batch_id"] == body["batch_id"] and "machine" in request["intent"].lower()
    record = client.get("/api/v1/mech/part", params={"part_id": first["part_id"]}).json()
    assert record["state"] == "ready" and record["template"] == "leg_biped_standard" and record["civilization"] == "machine"
    assert (record["slot"], record["variant"], record["family"], record["seed"], record["job_id"]) == ("leg", "biped", "standard", 7, first["job_id"])
    spec = next(p for p in mech.raw_catalog()["parts"] if p["id"] == "leg_biped_standard")
    assert [s["id"] for s in record["segments"]] == ["upper", "lower", "foot"] and [s.get("attach") for s in record["segments"]] == [None, "knee", "ankle"]
    assert record["job_ids"] == first["job_ids"]
    for segment, template, job_id in zip(record["segments"], spec["segments"], first["job_ids"]):
        source = client.get(f"/api/v1/jobs/{job_id}").json()["asset_ids"][0]  # 節ごとに別の生成画像が親
        image = Image.open(io.BytesIO(client.get(f"/api/v1/assets/{segment['asset_id']}/content").content))
        assert image.size == (template["width"], template["height"]) == (segment["hardpoints"]["width"], segment["hardpoints"]["height"]) and image.mode == "RGBA"
        assert client.get(f"/api/v1/assets/{segment['asset_id']}").json()["parent_asset_ids"] == [source]
        provenance = client.get(f"/api/v1/assets/{segment['asset_id']}/provenance").json()
        assert provenance["operation"] == "mech.part" and provenance["parent_asset_ids"] == [source]
        # 継ぎ手は実画像の alpha から置いた値（目録の点と同じ id・向き。位置は不透明な画素の上）
        assert [(p["id"], p.get("angle")) for p in segment["hardpoints"]["points"]] == [(p["id"], p.get("angle")) for p in template["points"]]
        assert all(image.getpixel((p["x"], p["y"]))[3] > 8 for p in segment["hardpoints"]["points"])
    # 同じ部品の 2 回目の取り出しは新しい素材を作らない
    again = client.get("/api/v1/mech/part", params={"part_id": first["part_id"]}).json()
    assert again == record
    # 在庫（できた部品だけ・新しい順）。残りの job の終わりを待ってから取る
    for entry in body["jobs"][1:]:
        for job_id in entry["job_ids"]:
            wait_terminal(client, job_id, timeout=20)
        client.get("/api/v1/mech/part", params={"part_id": entry["part_id"]})
    stock = client.get("/api/v1/mech/inventory").json()["parts"]
    assert {p["part_id"] for p in stock} == {j["part_id"] for j in body["jobs"]}
    assert [p["template"] for p in client.get("/api/v1/mech/inventory", params={"slot": "head"}).json()["parts"]] == ["head_simple"]
    assert client.get("/api/v1/mech/inventory", params={"civilization": "bio"}).json() == {"parts": []}
    assert len(client.get("/api/v1/mech/inventory", params={"civilization": "machine", "slot": "leg"}).json()["parts"]) == 2


def test_a_part_whose_job_is_still_running_is_generating_and_a_failed_one_is_failed_and_an_unknown_one_is_404(client):
    unknown = client.get("/api/v1/mech/part", params={"part_id": "part_" + "0" * 32})
    assert (unknown.status_code, unknown.json()["detail"]["code"]) == (404, "part_not_found")
    failing = client.post("/api/v1/mech/parts", json={"civilization": "bio", "items": [{"template": "head_simple"}], "model_id": "no-such/model"}).json()["jobs"][0]
    assert wait_terminal(client, failing["job_id"], timeout=20)["status"] == "failed"
    record = client.get("/api/v1/mech/part", params={"part_id": failing["part_id"]}).json()
    assert record["state"] == "failed" and record["segments"] == [] and record["error"]["code"]
    assert client.get("/api/v1/mech/inventory").json() == {"parts": []}  # できた部品だけ
    assert client.post("/api/v1/mech/part", json={"part_id": failing["part_id"], "segments": [{"id": "main", "hardpoints": {}}]}).status_code == 404
    # 待っている仕事は generating（記録はまだ無く、在庫にも出ない）
    waiting = mech.part_requests("bio", [{"template": "head_simple"}])[0]
    store = client.app.state.store
    store.create_job(waiting.jobs[0].request)
    record = client.get("/api/v1/mech/part", params={"part_id": waiting.part_id}).json()
    assert record["state"] == "generating" and record["segments"] == [] and record["template"] == "head_simple"
    assert client.get("/api/v1/mech/inventory").json() == {"parts": []}


def test_the_agent_parts_wait_for_each_job_with_a_host_lease_and_return_the_made_parts(tmp_path: Path):
    client, headers, state = host_client(tmp_path)
    with client:
        response = agent(client, headers, "parts", {"civilization": "advanced", "items": [{"template": "head_standard"}, {"template": "arm_standard"}], "seed": 5})
        assert response.status_code == 200, response.text
        jobs = response.json()["jobs"]
        assert [j["status"] for j in jobs] == ["succeeded", "succeeded"] and [j["state"] for j in jobs] == ["ready", "ready"]
        assert [len(j["segments"]) for j in jobs] == [1, 2] and all(j["asset_ids"] for j in jobs)
        assert len(state["resource_requests"]) == 3  # 節ごとに 1 件ずつ（頭 1 + 腕 2）、Host の lease を取って直列に走る
        assert [p["template"] for p in client.get("/api/v1/mech/inventory").json()["parts"]] == ["arm_standard", "head_standard"]


# ── 継ぎ手の保存 ──────────────────────────────────────────────────────────
def test_a_saved_joint_is_a_new_revision_of_the_same_picture_and_the_newest_one_wins(client):
    record = make_parts(client, "imperial", ["arm_standard"])["arm_standard"]
    part_id = record["part_id"]
    images = [s["asset_id"] for s in record["segments"]]
    upper = json.loads(json.dumps(record["segments"][0]["hardpoints"]))
    next(p for p in upper["points"] if p["id"] == "elbow").update(x=40, y=120, arc=90)
    response = client.post("/api/v1/mech/part", json={"part_id": part_id, "segments": [{"id": "upper", "hardpoints": upper}]})
    assert response.status_code == 200, response.text
    saved = response.json()
    assert [s["asset_id"] for s in saved["segments"]] == images  # 絵の id は版を重ねても変わらない
    elbow = next(p for p in saved["segments"][0]["hardpoints"]["points"] if p["id"] == "elbow")
    assert (elbow["x"], elbow["y"], elbow["arc"]) == (40, 120, 90)
    assert saved["segments"][1]["hardpoints"] == record["segments"][1]["hardpoints"]  # 送らなかった節はそのまま
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json() == saved
    upper["points"][1]["x"] = 41
    third = client.post("/api/v1/mech/part", json={"part_id": part_id, "segments": [{"id": "upper", "hardpoints": upper}]}).json()
    assert next(p for p in third["segments"][0]["hardpoints"]["points"] if p["id"] == "elbow")["x"] == 41
    assert len(client.get("/api/v1/mech/inventory").json()["parts"]) == 1  # 版は在庫に重ならない
    # 直した版は元の絵の子として provenance に残る
    revised = client.get("/api/v1/mech/part", params={"part_id": part_id}).json()
    assert revised == third


def test_a_bad_joint_save_is_refused(client):
    record = make_parts(client, "imperial", ["arm_standard"])["arm_standard"]
    part_id = record["part_id"]
    upper = json.loads(json.dumps(record["segments"][0]["hardpoints"]))

    def save(segments, pid=part_id):
        return client.post("/api/v1/mech/part", json={"part_id": pid, "segments": segments})

    outside = json.loads(json.dumps(upper)); outside["points"][0]["x"] = 70
    two = json.loads(json.dumps(upper)); two["points"][1].update(kind="socket", role="plug")
    for segments, code in [
        ([{"id": "upper", "hardpoints": {**upper, "width": 71}}], "invalid_hardpoints"),   # 絵の大きさと違う
        ([{"id": "upper", "hardpoints": outside}], "invalid_hardpoints"),
        ([{"id": "upper", "hardpoints": two}], "invalid_hardpoints"),
        ([{"id": "nowhere", "hardpoints": upper}], "invalid_mech_request"),
        ([{"id": "upper", "hardpoints": upper}, {"id": "upper", "hardpoints": upper}], "invalid_mech_request"),
    ]:
        response = save(segments)
        assert (response.status_code, response.json()["detail"]["code"]) == (422, code), segments
    assert client.post("/api/v1/mech/part", json={"part_id": "x y", "segments": []}).status_code == 422
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json() == record  # 失敗は何も変えない


# ── 設計図と書き出し ──────────────────────────────────────────────────────
def test_assemble_saves_the_blueprint_and_returns_the_rig_and_problems(client):
    records = make_parts(client, "imperial", BIPED)
    blueprint = blueprint_of(records)
    response = client.post("/api/v1/mech/assemble", json={"blueprint": blueprint})
    assert response.status_code == 200, response.text
    body = response.json()
    saved = body["blueprint"]
    assert saved["id"].startswith("mech_") and saved["name"] == "" and saved["mounts"]["head"]["part"] == blueprint["mounts"]["head"]["part"]
    assert saved["mounts"]["weapon"] == {"part": None}  # 書かれていない取り付け口は空で補う
    assert body["rig"]["version"] == 1 and len(body["rig"]["legs"]) == 2 and len(body["rig"]["arms"]) == 2
    from mediaforge import mech_rig
    assert mech_rig.parse_rig(body["rig"], 512, 512)
    assert {"missing", "not_ready"}.isdisjoint({p["code"] for p in body["problems"]})
    # 保存した設計図: 組んだ絵（rest.png）と blueprint.json の束。部品の絵が親
    png_id, bundle_id = body["asset_ids"]
    provenance = client.get(f"/api/v1/assets/{png_id}/provenance").json()
    assert provenance["operation"] == "mech.blueprint"
    used = {s["asset_id"] for r in records.values() for s in r["segments"]}
    assert set(provenance["parent_asset_ids"]) == used
    assert json.loads(zip_of(client, bundle_id).read("blueprint.json")) == saved
    # 送り返すと同じ id を保つ
    again = client.post("/api/v1/mech/assemble", json={"blueprint": saved}).json()
    assert again["blueprint"]["id"] == saved["id"] and again["rig"] == body["rig"]


def test_assemble_reports_a_missing_required_part_and_an_unready_one_and_refuses_an_unknown_part(client):
    records = make_parts(client, "imperial", BIPED)
    blueprint = blueprint_of(records)
    blueprint["mounts"]["head"] = {"part": None}
    failing = client.post("/api/v1/mech/parts", json={"civilization": "imperial", "items": [{"template": "arm_standard"}], "model_id": "no-such/model"}).json()["jobs"][0]
    wait_terminal(client, failing["job_id"], timeout=20)
    blueprint["mounts"]["arm"] = {"part": failing["part_id"]}
    body = client.post("/api/v1/mech/assemble", json={"blueprint": blueprint}).json()
    pairs = {(p["code"], p.get("mount")) for p in body["problems"]}
    assert ("missing", "head") in pairs and ("not_ready", "arm") in pairs
    assert body["blueprint"]["id"]
    unknown = {**blueprint, "mounts": {**blueprint["mounts"], "arm": {"part": "part_" + "1" * 32}}}
    response = client.post("/api/v1/mech/assemble", json={"blueprint": unknown})
    assert (response.status_code, response.json()["detail"]["code"]) == (404, "part_not_found")


def test_export_makes_a_bundle_with_parts_rig_layers_and_sheets(client):
    records = make_parts(client, "imperial", BIPED)
    blueprint = blueprint_of(records)
    response = client.post("/api/v1/mech/export", json={"blueprint": blueprint, "actions": ["idle", "walk"], "sizes": [64]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rig"] is True and body["job_id"]
    names = set(zip_of(client, body["bundle_asset_id"]).namelist())
    assert {"blueprint.json", "parts.json", "rig.json", "sheet.json", "sheet_idle.png", "sheet_walk.png", "sheet_idle_64.png", "sheet_walk_64.png",
            "layers/body.png", "layers/leg0.upper.png", "layers/arm1.lower.png", "parts/torso.main.png", "parts/leg.foot.png", "parts/arm_far.upper.png"} <= names
    assert "sheet_attack.png" not in names and set(body["files"]) == names | {"rest.png"}
    bundle = zip_of(client, body["bundle_asset_id"])
    sheet = Image.open(io.BytesIO(bundle.read("sheet_walk.png")))
    atlas = json.loads(bundle.read("sheet.json"))
    cell = atlas["actions"]["walk"]
    source = atlas["crop"]["source"]
    assert sheet.size == (cell["width"] * 4, cell["height"] * 4) and sheet.getchannel("A").getbbox()
    assert (source["width"], source["height"]) == (640, 640) and cell["width"] < source["width"] and cell["height"] < source["height"]  # 元のコマより詰まる
    assert mech_outputs.occupancy(sheet, cell["width"], cell["height"]) >= 0.7  # 機体がコマの 7〜8 割を占める
    assert all(atlas["actions"][name]["width"] == cell["width"] and atlas["actions"][name]["height"] == cell["height"] for name in atlas["actions"])  # 全動作で同じ枠
    small = Image.open(io.BytesIO(bundle.read("sheet_walk_64.png")))
    assert small.width // 4 == cell["sizes"]["64"]["width"] <= 64
    assert [r["action"] for r in atlas["report"]] == ["idle", "walk"]
    from mediaforge import mech_rig
    assert mech_rig.parse_rig(json.loads(bundle.read("rig.json")), 512, 512)
    provenance = client.get(f"/api/v1/assets/{body['png_asset_id']}/provenance").json()
    assert provenance["operation"] == "mech.export" and set(provenance["parent_asset_ids"]) == {s["asset_id"] for r in records.values() for s in r["segments"]}
    # formats で絞る
    only = client.post("/api/v1/mech/export", json={"blueprint": blueprint, "formats": ["blueprint"]}).json()
    assert set(zip_of(client, only["bundle_asset_id"]).namelist()) == {"blueprint.json"}


def test_a_tank_exports_its_sheet_without_a_rig_and_a_blueprint_that_cannot_be_assembled_is_refused(client):
    records = make_parts(client, "machine", ["torso_upright_standard", "head_standard", "leg_tank_heavy", "arm_standard"])
    tank = {"version": 1, "civilization": "machine", "frame": "tank", "motion": {"step": 4, "lift": 14, "joint": 8}, "mounts": {
        "torso": {"part": records["torso_upright_standard"]["part_id"]}, "head": {"part": records["head_standard"]["part_id"]},
        "leg": {"part": records["leg_tank_heavy"]["part_id"]}, "arm": {"part": records["arm_standard"]["part_id"]}}}
    assembled = client.post("/api/v1/mech/assemble", json={"blueprint": tank}).json()
    assert "rig" not in assembled and any(p["code"] == "legs" for p in assembled["problems"])
    body = client.post("/api/v1/mech/export", json={"blueprint": tank, "actions": ["idle"]}).json()
    assert body["rig"] is False
    names = set(zip_of(client, body["bundle_asset_id"]).namelist())
    assert "rig.json" not in names and {"blueprint.json", "sheet_idle.png", "parts.json"} <= names
    sheet = Image.open(io.BytesIO(zip_of(client, body["bundle_asset_id"]).read("sheet_idle.png")))
    assert sheet.getchannel("A").getbbox()
    # 必須の枠が無い設計図は書き出さない
    broken = {**tank, "mounts": {**tank["mounts"], "head": {"part": None}}}
    response = client.post("/api/v1/mech/export", json={"blueprint": broken})
    assert (response.status_code, response.json()["detail"]["code"]) == (422, "invalid_blueprint")


def test_the_embedded_ws_rpc_runs_the_whole_flow(tmp_path: Path):
    client, headers, _ = host_client(tmp_path, token="valid-user")

    def ws_call(method, params):
        with client.websocket_connect("/ws", headers=headers) as socket:
            socket.send_json({"id": "r1", "method": method, "params": params})
            reply = socket.receive_json()
        return reply

    with client:
        reply = ws_call("mech.parts", {"civilization": "bio", "items": [{"template": "head_simple"}], "seed": 3})
        job = reply["result"]["jobs"][0]
        assert job["job_id"] and job["seed"] == 3 and job["part_id"]
        wait_terminal(client, job["job_id"], timeout=20)
        record = ws_call("mech.part.get", {"part_id": job["part_id"]})["result"]
        assert record["state"] == "ready" and record == client.get("/api/v1/mech/part", params={"part_id": job["part_id"]}).json()
        saved = ws_call("mech.part", {"part_id": job["part_id"], "segments": [{"id": "main", "hardpoints": record["segments"][0]["hardpoints"]}]})["result"]
        assert saved["part_id"] == job["part_id"]
        assert ws_call("mech.inventory", {"slot": "head"})["result"]["parts"][0]["part_id"] == job["part_id"]
        assert "error" in ws_call("mech.nope", {})
        assert "error" in ws_call("mech.part.get", {"part_id": "bad id"})


def test_a_missing_recipe_base_stops_with_a_clear_model_unavailable_error(client, monkeypatch):
    monkeypatch.undo()  # 実物の _recipe_base（recipe の base = Klein 4B）に戻す
    job = client.post("/api/v1/mech/parts", json={"civilization": "bio", "items": [{"template": "head_simple"}]}).json()["jobs"][0]
    failed = wait_terminal(client, job["job_id"], timeout=20)
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "model_unavailable"
    assert "black-forest-labs/FLUX.2-klein-4B" in failed["error"]["message"] and "Install" in failed["error"]["message"]


def test_editing_a_nonfirst_joint_preserves_its_own_image_job_seed_and_lineage(client):
    record = make_parts(client, "imperial", ["arm_standard"], seed=41)["arm_standard"]
    store = client.app.state.store
    upper, lower = record["segments"]
    original = store.get_provenance(lower["asset_id"]).parameters["mech"]
    assert original["job_id"] != store.get_provenance(upper["asset_id"]).parameters["mech"]["job_id"]
    assert original["seed"] != store.get_provenance(upper["asset_id"]).parameters["mech"]["seed"]
    payload = {"part_id": record["part_id"], "segments": [{"id": lower["id"], "hardpoints": lower["hardpoints"]}]}
    saved = client.post("/api/v1/mech/part", json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["job_ids"] == record["job_ids"] and saved.json()["segments"] == record["segments"]
    revisions = [(a, p) for a, p in mech_outputs._rows(store, record["part_id"])
                 if a.mime_type.startswith("image/") and p.parameters["mech"]["revision"] == 1]
    [(asset, provenance)] = revisions
    info = provenance.parameters["mech"]
    assert info["seed"] == provenance.seed == original["seed"]
    assert info["job_id"] == original["job_id"]
    assert info["image_asset_id"] == lower["asset_id"]
    assert asset.parent_asset_ids == provenance.parent_asset_ids == [lower["asset_id"]]
    assert asset.job_id != info["job_id"]   # The edit's publishing job is separate from the image generation job.


def _pending_fixture_part(client, template):
    response = client.post("/api/v1/mech/parts", json={"civilization": "imperial", "items": [{"template": template}]})
    assert response.status_code == 200
    entry = response.json()["jobs"][0]
    assert all(wait_terminal(client, job_id, timeout=20)["status"] == "succeeded" for job_id in entry["job_ids"])
    return entry


def _legacy_delete_drawings(store, part_id):
    rows = mech_outputs._rows(store, part_id)
    for asset, _ in [*filter(lambda pair: not pair[0].mime_type.startswith("image/"), rows),
                     *filter(lambda pair: pair[0].mime_type.startswith("image/"), rows)]:
        store.delete_asset(asset.id)


def test_failed_partial_publication_is_not_ready_or_retried_after_all_rows_are_deleted(client, monkeypatch):
    entry = _pending_fixture_part(client, "arm_standard")
    part_id = entry["part_id"]
    store = client.app.state.store
    publish = mech_outputs._publish_segment
    segments = []

    def fail_after_first(store, **kw):
        segments.append(kw["info"]["segment"])
        if len(segments) == 2:
            raise OSError("fixture publication interrupted")
        return publish(store, **kw)

    monkeypatch.setattr(mech_outputs, "_publish_segment", fail_after_first)
    first = client.get("/api/v1/mech/part", params={"part_id": part_id})
    assert first.status_code == 200, first.text
    assert (first.json()["state"], first.json()["segments"], first.json()["error"]["code"]) == ("failed", [], "part_incomplete")
    assert mech_outputs._rows(store, part_id)
    assert client.get("/api/v1/mech/inventory").json()["parts"] == []
    _legacy_delete_drawings(store, part_id)
    assert not mech_outputs._rows(store, part_id)
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json()["state"] == "failed"
    assert len(segments) == 2  # The read did not republish any deleted assets.
    assert all(store.get_job(job_id).status == "succeeded" for job_id in entry["job_ids"])


def test_deleting_a_published_image_never_republishes_it_from_the_source_job(client):
    record = make_parts(client, "imperial", ["arm_standard"])["arm_standard"]
    part_id = record["part_id"]
    store = client.app.state.store
    expected_parent = store.get_asset(record["segments"][0]["asset_id"]).parent_asset_ids[0]
    image = record["segments"][0]["asset_id"]
    for asset, _ in mech_outputs._rows(store, part_id):
        if asset.parent_asset_ids == [image]:
            store.delete_asset(asset.id)
    store.delete_asset(image)
    assert store.get_asset(expected_parent)  # Original generation source was deliberately retained.
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json()["state"] == "failed"
    assert client.get("/api/v1/mech/inventory").json()["parts"] == []
    _legacy_delete_drawings(store, part_id)
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json()["state"] == "failed"
    assert mech_outputs._rows(store, part_id) == []


def test_deleting_a_revision_leaves_the_original_ready_and_does_not_recreate_the_revision(client):
    record = make_parts(client, "imperial", ["arm_standard"])["arm_standard"]
    part_id = record["part_id"]
    store = client.app.state.store
    original = record["segments"][0]
    moved = json.loads(json.dumps(original["hardpoints"]))
    next(p for p in moved["points"] if p["id"] == "elbow").update(x=40, y=120, arc=90)
    reply = client.post("/api/v1/mech/part", json={"part_id": part_id, "segments": [{"id": original["id"], "hardpoints": moved}]})
    assert reply.status_code == 200 and reply.json()["segments"][0]["hardpoints"] == moved
    rows = mech_outputs._rows(store, part_id)
    for asset, p in rows:
        if p.parameters["mech"]["revision"] == 1:
            store.delete_asset(asset.id)  # Listing is newest first, so the bundle is deleted before its image.
    got = client.get("/api/v1/mech/part", params={"part_id": part_id}).json()
    assert got == record
    assert all(p.parameters["mech"]["revision"] == 0 for _, p in mech_outputs._rows(store, part_id))


def test_a_legacy_trashed_part_stays_deleted_and_can_restore_original_ids(client):
    from mediaforge.library_trash import LibraryTrash

    record = make_parts(client, "imperial", ["head_standard"])["head_standard"]
    part_id = record["part_id"]
    store = client.app.state.store
    store.update_job(record["job_id"], phase=None)  # Fixture for a publication made before the durable marker.
    ids = [asset.id for asset, _ in mech_outputs._rows(store, part_id)]
    trash = LibraryTrash(store)

    def change(action):
        payload = {"asset_ids": ids, "action": action}
        plan = trash.preview("user:mech-test", payload)
        trash.apply("user:mech-test", {**payload, "confirmation_fingerprint": plan["confirmation_fingerprint"]})

    change("trash")
    assert mech_outputs._rows(store, part_id) == []
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json()["state"] == "failed"
    assert client.get("/api/v1/mech/inventory").json()["parts"] == []
    change("restore")
    assert client.get("/api/v1/mech/part", params={"part_id": part_id}).json() == record


def test_a_revision_cannot_substitute_an_image_owned_by_another_part(client):
    first = make_parts(client, "imperial", ["head_standard"])["head_standard"]
    second = make_parts(client, "imperial", ["head_standard"])["head_standard"]
    store = client.app.state.store
    original = first["segments"][0]
    foreign = second["segments"][0]
    info = store.get_provenance(original["asset_id"]).parameters["mech"]
    saved = mech_outputs._publish_segment(
        store, png=store.asset_path(foreign["asset_id"]).read_bytes(), info=info, hardpoints=foreign["hardpoints"],
        parent=foreign["asset_id"], revision=1, image_asset_id=foreign["asset_id"], job_id=None, finish_job=True,
    )
    assert saved["asset_ids"]
    assert client.get("/api/v1/mech/part", params={"part_id": first["part_id"]}).json() == first
    assert client.get("/api/v1/mech/part", params={"part_id": second["part_id"]}).json() == second
