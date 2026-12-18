"""メカの動きの流れの入口（HTTP API・エージェントの道具・CLI の口）を、実際の app に通して確かめる。

目的: 段の進行（test_mech_flow.py）が、実際の job の受付（/api/v1/jobs と同じ道・Host の貸し出しつきの道）と
      保存・所有者の分離・鍵つきの /local/v1 を通って動くことを確かめる。
根拠: 偽の worker で image.edit は実際に走る。video.generate（入力に動画）の受付は別の担当（video.character_animate）が
      広げる最中なので、ここでは「正しい形の要求が出たか」だけを見て、動画の結果は見ない。GPU は使わない。
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

import pytest

from conftest import fake_settings, wait_terminal
from mediaforge.app import create_app
from mediaforge.mech_flow import designs
from test_host_execution import host_client

BODY = {"name": "api 機", "system": "clockwork", "mech_type": "quad", "mode": "confirm", "candidates": 2}


@pytest.fixture(autouse=True)
def fake_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """実際の肉付けは Klein 4B を名指しする（manual）。試験の偽の worker には無いので、目録の model_id を外して routing（auto）に任せる。"""
    monkeypatch.setitem(designs.catalog(), "model_id", None)


def poll_until(client: TestClient, flow_id: str, state: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    flow = {}
    while time.monotonic() < deadline:
        flow = client.post(f"/api/v1/mech-flows/{flow_id}/action", json={"action": "status"}).json()
        if flow["state"] == state:
            return flow
        time.sleep(0.05)
    raise AssertionError(f"flow stayed {flow.get('state')}: {[(s['name'], s['state'], s['error_code']) for s in flow.get('stages', [])]}")


def test_standalone_api_runs_proxy_and_real_design_jobs_then_waits_for_a_pick(tmp_path: Path) -> None:
    with TestClient(create_app(fake_settings(tmp_path))) as client:
        created = client.post("/api/v1/mech-flows", json=BODY)
        assert created.status_code == 202, created.text
        flow = created.json()
        assert flow["stages"][0]["state"] == "succeeded" and flow["stages"][1]["state"] == "running"
        for job_id in flow["stages"][1]["job_ids"]:
            job = wait_terminal(client, job_id, timeout=20)
            assert job["status"] == "succeeded", job.get("error")
            assert job["request"]["operation"] == "image.edit"
            assert job["request"]["inputs"][0]["asset_id"] == flow["outputs"]["rest"]
        waiting = poll_until(client, flow["id"], "awaiting_pick")
        assert len(waiting["stages"][1]["data"]["scores"]) == 2
        # 読むだけの GET は進めない・一覧にも出る
        assert client.get(f"/api/v1/mech-flows/{flow['id']}").json()["state"] == "awaiting_pick"
        assert [item["id"] for item in client.get("/api/v1/mech-flows").json()["items"]] == [flow["id"]]
        assert client.get("/api/v1/mech-flows/mechflow_" + "0" * 32).status_code == 404
        # 選ぶと動画の job が、[選んだ絵, 手本の動画] の入力で出る
        picked = client.post(f"/api/v1/mech-flows/{flow['id']}/action", json={"action": "pick", "candidate": 1})
        assert picked.status_code == 200, picked.text
        flow = picked.json()
        assert flow["stages"][2]["data"]["chosen_by"] == "user"
        animate = flow["stages"][3]
        assert animate["state"] in {"running", "failed"}, animate
        job = client.get(f"/api/v1/jobs/{animate['job_ids'][0]}").json()
        assert job["request"]["operation"] == "video.generate"
        assert [i["asset_id"] for i in job["request"]["inputs"]] == [flow["outputs"]["picked"], flow["outputs"]["drive"]]
        assert client.get(f"/api/v1/assets/{flow['outputs']['drive']}/provenance").json()["operation"] == "mech_flow.proxy.drive"


def test_standalone_api_rejects_bad_requests_with_a_code(tmp_path: Path) -> None:
    with TestClient(create_app(fake_settings(tmp_path))) as client:
        bad = client.post("/api/v1/mech-flows", json={**BODY, "system": "bio"})
        assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_mech_flow"
        wrong = client.post("/api/v1/mech-flows/mechflow_" + "0" * 32 + "/action", json={"action": "pick"})
        assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "invalid_mech_flow_action"
        missing = client.post("/api/v1/mech-flows/mechflow_" + "0" * 32 + "/action", json={"action": "status"})
        assert missing.status_code == 404


def test_agent_tools_start_status_pick_through_the_host_contract_and_isolate_actors(tmp_path: Path) -> None:
    client, headers, _ = host_client(tmp_path, token="valid-user")
    with client:
        started = client.post("/addon/v1/agent/mech-flow/start", headers=headers, json={"input": BODY})
        assert started.status_code == 200, started.json()
        flow = started.json()
        assert flow["stages"][0]["state"] == "succeeded"
        for job_id in flow["stages"][1]["job_ids"]:
            assert wait_terminal(client, job_id, timeout=20)["status"] == "succeeded"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            polled = client.post("/addon/v1/agent/mech-flow/status", headers=headers,
                                 json={"input": {"flow_id": flow["id"]}}).json()
            if polled["state"] == "awaiting_pick":
                break
            time.sleep(0.05)
        assert polled["state"] == "awaiting_pick", polled
        other = {**headers, "Authorization": "Bearer valid-other"}
        denied = client.post("/addon/v1/agent/mech-flow/status", headers=other, json={"input": {"flow_id": flow["id"]}})
        assert denied.status_code == 404
        picked = client.post("/addon/v1/agent/mech-flow/pick", headers=headers,
                             json={"input": {"flow_id": flow["id"], "candidate": 0}})
        assert picked.status_code == 200, picked.json()
        assert picked.json()["stages"][2]["state"] == "succeeded"
        invalid = client.post("/addon/v1/agent/mech-flow/pick", headers=headers, json={"input": {"flow_id": flow["id"]}})
        assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "invalid_mech_flow_pick"
        health = client.get("/health").json()["contributions"]
        for tool in ("start", "status", "pick"):
            assert health[f"agent_tool:media.mech.flow.{tool}"] == "available"


def test_local_admin_door_needs_the_data_dir_key(tmp_path: Path) -> None:
    from mediaforge.local_admin import read_local_admin_token

    settings = fake_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert client.post("/local/v1/mech-flows", json=BODY).status_code == 403
        token = read_local_admin_token(settings.data_dir)
        auth = {"Authorization": f"Bearer {token}"}
        created = client.post("/local/v1/mech-flows", json=BODY, headers=auth)
        assert created.status_code == 202, created.text
        flow_id = created.json()["id"]
        assert client.post(f"/local/v1/mech-flows/{flow_id}/action", json={"action": "status"}).status_code == 403
        status = client.post(f"/local/v1/mech-flows/{flow_id}/action", json={"action": "status"}, headers=auth)
        assert status.status_code == 200 and status.json()["id"] == flow_id


def test_cli_asks_the_running_server_through_the_local_door(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import httpx
    import json as jsonlib

    from mediaforge import mech_flow_cli as cli

    settings = fake_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        def forward(request: httpx.Request) -> httpx.Response:
            reply = client.request(request.method, request.url.path, content=request.content,
                                   headers={k: v for k, v in request.headers.items() if k.lower() in {"authorization", "content-type"}})
            return httpx.Response(reply.status_code, json=reply.json())

        transport = httpx.MockTransport(forward)
        common = ["--data-dir", str(settings.data_dir)]
        assert cli.main([*common, "--json", "start", "--system", "ancient", "--type", "biped", "--candidates", "1"],
                        transport=transport) == 0
        flow = jsonlib.loads(capsys.readouterr().out)
        assert flow["request"]["mech_type"] == "biped" and flow["stages"][0]["state"] == "succeeded"
        # まだ status で進めていない（design の job が走っている）ので pick は断られ、理由の code が出る（終了コード 2）
        assert cli.main([*common, "pick", flow["id"], "--candidate", "0"], transport=transport) == 2
        assert "flow_is_not_awaiting_pick" in capsys.readouterr().err
        assert cli.main([*common, "status", flow["id"]], transport=transport) == 0
        text = capsys.readouterr().out
        assert flow["id"] in text and "proxy" in text and "design" in text
        assert cli.main([*common, "cancel", flow["id"]], transport=transport) == 0
        assert "canceled" in capsys.readouterr().out
    # 鍵が読めなければ（サーバーが別の data dir）、理由つきで断る
    assert cli.main(["--data-dir", str(tmp_path / "nowhere"), "status", "mechflow_" + "0" * 32]) == 2
    assert "local_admin_token_missing" in capsys.readouterr().err


def test_cli_summary_lists_the_candidates_while_waiting_for_a_pick() -> None:
    from mediaforge import mech_flow_cli as cli

    flow = {"id": "mechflow_" + "1" * 32, "name": "n", "state": "awaiting_pick", "outputs": {"rest": "asset_" + "2" * 32},
            "stages": [{"name": n, "state": "succeeded", "data": {}, "asset_ids": []} for n in ("proxy", "design")] + [
                {"name": "pick", "state": "awaiting_pick", "data": {}, "asset_ids": []}]}
    flow["stages"][1].update(data={"scores": [{"total": 1.5}, {"total": 1.7}], "best": 1}, asset_ids=["asset_" + "3" * 32, "asset_" + "4" * 32])
    text = cli.summary(flow)
    assert "#1:1.7" in text and "最良 #1" in text and "#0  asset_" + "3" * 32 in text and "--candidate N" in text


def test_hostless_start_is_refused_when_real_models_are_configured(tmp_path: Path) -> None:
    """実のモデルが構成されているとき、Host の身元の無い口（/api/v1・/local/v1）からは始めない。

    目的: 段を始めてから肉付けの job が host_lease_required で落ちる、を防ぐ（使える口を返す）。
    根拠: jobs は実のモデルを選ぶと ControlDeck の execution（GPU 貸し出し）を要る。CLI の口には無い。
    """
    with TestClient(create_app(fake_settings(tmp_path))) as client:
        assert client.post("/api/v1/mech-flows", json=BODY).status_code == 202   # 偽の worker の構成では始める
    with TestClient(create_app(fake_settings(tmp_path / "real"))) as client:
        import mediaforge.jobs as jobs_module
        original = jobs_module.JobManager.generates_with_real_models
        jobs_module.JobManager.generates_with_real_models = lambda self: True
        try:
            refused = client.post("/api/v1/mech-flows", json=BODY)
        finally:
            jobs_module.JobManager.generates_with_real_models = original
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "host_lease_required"
        assert "media.mech.flow.start" in refused.json()["detail"]["message"]
        assert client.get("/api/v1/mech-flows").json()["items"] == []
