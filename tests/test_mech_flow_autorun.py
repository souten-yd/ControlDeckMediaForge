"""メカの動きの流れを、Host の身元のある start 1 回で裏の task が最後まで進めることを確かめる。

目的: (1) start だけで awaiting_pick まで進む (2) 期限の近い身元は Host Job の credential で更新されてから段の job が出る
      (3) 進捗と終わりが Host Job に出る (4) cancel で task と走っている job が止まる (5) status の並行呼び出しでも二重に進めない
      (6) 再起動で裏の流れが「再開できない」になる。
根拠: 偽の ControlDeck（test_host_execution.py の host_client）と偽の worker。GPU は使わない。
      動画の段（video.generate）の結果は偽の worker では見ない（test_mech_flow_api.py と同じ）。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient

from conftest import fake_settings
from mediaforge.app import create_app
from mediaforge.mech_flow import designs
from mediaforge.mech_flow.model import MechFlowRequest
from mediaforge.mech_flow.runner import new_flow
from mediaforge.store import Store
from test_host_execution import host_client

BODY = {"name": "裏の機", "system": "clockwork", "mech_type": "quad", "mode": "confirm", "candidates": 2}
FAST = {"mech_flow_poll_sec": 0.05}


@pytest.fixture(autouse=True)
def fake_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(designs.catalog(), "model_id", None)


def tool(client: TestClient, headers: dict[str, str], name: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = client.post(f"/addon/v1/agent/mech-flow/{name}", headers=headers, json={"input": payload})
    assert response.status_code == 200, response.text
    return response.json()


def peek(client: TestClient, flow: dict[str, Any]) -> Callable[[], dict[str, Any]]:
    """store を直接読む（status と違い 1 歩も進めない）。"""
    store: Store = client.app.state.store
    return lambda: store.get_mech_flow(flow["id"], flow["owner"]).model_dump(mode="json")


def wait_for(read: Callable[[], dict[str, Any]], states: set[str], timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    flow: dict[str, Any] = {}
    while time.monotonic() < deadline:
        flow = read()
        if flow["state"] in states:
            return flow
        time.sleep(0.05)
    raise AssertionError(f"flow stayed {flow.get('state')}: {[(s['name'], s['state'], s['error_code']) for s in flow['stages']]}")


def test_one_start_alone_runs_to_awaiting_pick_and_reports_to_a_host_job(tmp_path: Path) -> None:
    client, headers, state = host_client(tmp_path, token="valid-user", **FAST)
    with client:
        flow = tool(client, headers, "start", BODY)
        assert flow["autorun"] is True and flow["host_job_id"].startswith("host-created-")
        read = peek(client, flow)
        # status を呼ばない。裏の task が肉付けの job の完了を拾って awaiting_pick まで進める。
        waiting = wait_for(read, {"awaiting_pick"})
        assert len(waiting["stages"][1]["data"]["scores"]) == 2
        host_job = flow["host_job_id"]
        phases = [u["phase"] for u in state["job_updates"] if u["job_id"] == host_job]
        assert phases and phases[-1] == "mech_flow_awaiting_pick"
        assert state["jobs"][host_job]["status"] == "running"
        # 待っている間は task は止まっている
        stamp = read()["updated_at"]
        time.sleep(0.4)
        assert read()["updated_at"] == stamp
        assert client.app.state.mech_flow_autorun.runs[flow["id"]].task.done()
        # pick を受けると再び進む（動画の段が出る）
        tool(client, headers, "pick", {"flow_id": flow["id"], "candidate": 1})
        after = wait_for(read, {"failed", "succeeded"}, timeout=60)
        assert after["stages"][3]["job_ids"], after["stages"][3]
        deadline = time.monotonic() + 5
        while state["jobs"][host_job]["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert state["jobs"][host_job]["status"] == after["state"]
        assert flow["id"] not in client.app.state.mech_flow_autorun.runs


def test_identity_close_to_expiry_is_refreshed_through_the_host_job_before_jobs_are_submitted(tmp_path: Path) -> None:
    client, headers, state = host_client(tmp_path, token="valid-user", **FAST)
    state["token_ttl_sec"] = 100          # 更新の目安（残り 120 秒）より短い身元で始める
    with client:
        flow = tool(client, headers, "start", BODY)
        waiting = wait_for(peek(client, flow), {"awaiting_pick"})
        assert waiting["stages"][1]["state"] == "succeeded"
        # 更新は Host Job の credential で行う（lease ではない）
        assert state["job_credential_refreshes"] and set(state["job_credential_refreshes"]) == {flow["host_job_id"]}
        run = client.app.state.mech_flow_autorun.runs[flow["id"]]
        assert run.execution.identity.expires_at - time.time() > 300


def test_cancel_stops_the_background_task_cancels_running_jobs_and_closes_the_host_job(tmp_path: Path) -> None:
    client, headers, state = host_client(tmp_path, token="valid-user", **FAST)
    with client:
        flow = tool(client, headers, "start", BODY)
        autorun = client.app.state.mech_flow_autorun
        task = autorun.runs[flow["id"]].task
        canceled = tool(client, headers, "status", {"flow_id": flow["id"], "action": "cancel"})
        assert canceled["state"] == "canceled"
        deadline = time.monotonic() + 5
        while not task.done() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert task.done() and flow["id"] not in autorun.runs
        last = [u for u in state["job_updates"] if u["job_id"] == flow["host_job_id"]][-1]
        assert last["status"] == "canceled"
        settled = {client.get(f"/api/v1/jobs/{job_id}").json()["status"] for job_id in canceled["stages"][1]["job_ids"]}
        assert settled <= {"canceled", "succeeded"}
        # 止まった後は進めない
        stamp = peek(client, flow)()["updated_at"]
        time.sleep(0.3)
        assert peek(client, flow)()["updated_at"] == stamp


def test_concurrent_status_calls_do_not_double_step_the_flow(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    client, headers, _ = host_client(tmp_path, token="valid-user", **FAST)
    with client:
        flow = tool(client, headers, "start", BODY)
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(lambda _: tool(client, headers, "status", {"flow_id": flow["id"]}), range(24)))
        waiting = wait_for(peek(client, flow), {"awaiting_pick"})
        assert len(waiting["stages"][1]["job_ids"]) == BODY["candidates"]
        assert len(set(waiting["stages"][1]["job_ids"])) == BODY["candidates"]


def test_restart_marks_background_flows_as_not_resumable_and_leaves_others_alone(tmp_path: Path) -> None:
    settings = fake_settings(tmp_path)
    store = Store(settings.data_dir)
    store.initialize()
    value = MechFlowRequest.model_validate({"name": "x", "system": "ancient", "mech_type": "biped"})
    lost = new_flow("mechflow_" + "1" * 32, "7", value, "2026-12-18T00:00:00+00:00")
    lost.autorun, lost.stages[0].state = True, "succeeded"
    lost.stages[1].state = "running"
    cli = new_flow("mechflow_" + "2" * 32, "standalone", value, "2026-12-18T00:00:00+00:00")
    waiting = new_flow("mechflow_" + "3" * 32, "7", value, "2026-12-18T00:00:00+00:00")
    waiting.autorun, waiting.state = True, "awaiting_pick"
    for item in (lost, cli, waiting):
        store.save_mech_flow(item)
    with TestClient(create_app(settings)):
        pass
    after = store.get_mech_flow(lost.id, "7")
    assert after.state == "failed" and after.stages[1].state == "failed" and after.stages[1].error_code == "mech_flow_not_resumable"
    assert store.get_mech_flow(cli.id, "standalone").state == "running"
    assert store.get_mech_flow(waiting.id, "7").state == "awaiting_pick"
