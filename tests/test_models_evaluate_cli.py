"""`./mf.sh models evaluate` と、稼働中のサーバーへ頼む口（/local/v1/models/...）。

目的: 評価を別 process で行わず稼働中のサーバーに頼むこと、その口が鍵なしでは開かないこと、
Host の貸し出しを要る評価は受けないこと、LoRA は単体で評価せず土台の順を案内すること、
評価済みを測り直さないこと、--direct が稼働中のサーバーを壊さないこと。
根拠: 別 process が本番の data dir を開くと Store の起動時の整理が走り、実行中の job を失敗にする。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import fake_settings
from mediaforge.app import create_app
from mediaforge.local_admin import LOCAL_ADMIN_TOKEN_NAME, read_local_admin_token
from mediaforge.models import ModelOperation, ModelOperationAction, ModelOperationState
from mediaforge import models_evaluate_cli as cli
from mediaforge.local_client import BackendError


class FakeEvaluator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def available_model_ids(self) -> list[str]:
        return ["owner/image"]

    def evaluates_without_host_lease(self, model_id: str) -> bool:
        return model_id == "owner/image"

    def evaluate(self, model_id: str, identity) -> ModelOperation:
        self.calls.append((model_id, identity))
        return ModelOperation(
            id="modelop_1", model_id=model_id, action=ModelOperationAction.EVALUATE,
            state=ModelOperationState.QUEUED, bytes_total=0, bytes_done=0,
            created_at="2026-12-14T00:00:00+00:00", updated_at="2026-12-14T00:00:00+00:00",
        )


@pytest.fixture
def served(tmp_path):
    evaluator = FakeEvaluator()
    settings = fake_settings(tmp_path)
    with TestClient(create_app(settings, native_model_evaluator=evaluator)) as client:  # type: ignore[arg-type]
        yield client, evaluator, settings


def test_the_door_is_closed_without_the_key(served):
    client, evaluator, _ = served
    assert client.post("/local/v1/models/evaluate", json={"model_id": "owner/image"}).status_code == 403
    wrong = {"Authorization": "Bearer nope"}
    assert client.post("/local/v1/models/evaluate", json={"model_id": "owner/image"}, headers=wrong).status_code == 403
    assert client.get("/local/v1/models/operations/modelop_1", headers=wrong).status_code == 403
    assert evaluator.calls == []


def test_the_key_file_is_private_and_only_the_service_user_can_read_it(served):
    _, _, settings = served
    path = settings.data_dir / "secrets" / LOCAL_ADMIN_TOKEN_NAME
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert read_local_admin_token(settings.data_dir)


def test_the_server_evaluates_an_image_model_for_the_cli(served):
    client, evaluator, settings = served
    headers = {"Authorization": f"Bearer {read_local_admin_token(settings.data_dir)}"}
    answer = client.post("/local/v1/models/evaluate", json={"model_id": "owner/image"}, headers=headers)
    assert answer.status_code == 200 and answer.json()["operation"]["action"] == "evaluate"
    assert len(evaluator.calls) == 1
    # CLI の身元には Host の資格を持たせない（lease を要る評価は受けない）。
    assert evaluator.calls[0][1].authorization == ""


def test_an_evaluation_that_needs_a_host_lease_is_not_accepted_here(served):
    client, evaluator, settings = served
    headers = {"Authorization": f"Bearer {read_local_admin_token(settings.data_dir)}"}
    answer = client.post("/local/v1/models/evaluate", json={"model_id": "owner/video"}, headers=headers)
    assert answer.status_code == 422
    assert answer.json()["detail"]["code"] == "local_evaluation_unsupported"
    assert evaluator.calls == []


def test_extra_fields_are_rejected(served):
    client, _, settings = served
    headers = {"Authorization": f"Bearer {read_local_admin_token(settings.data_dir)}"}
    answer = client.post("/local/v1/models/evaluate",
                         json={"model_id": "owner/image", "prompt": "x"}, headers=headers)
    assert answer.status_code == 422


# ── CLI の判断（サーバーは偽） ───────────────────────────────────────────


def descriptor(model_id: str, *, lora=False, measured=False, installed=True, base="Z-Image", healthy=True):
    return SimpleNamespace(
        model_id=model_id, is_lora=lora, installed=installed, healthy=healthy, base_model=base,
        measurement_confidence="measured" if measured else "low",
        family="custom", license="Apache-2.0", state=SimpleNamespace(value="available" if measured else "experimental"),
        measured_vram_bytes=2**30 if measured else None, measured_runtime_sec=5.0 if measured else None,
    )


class FakeImporter:
    def __init__(self, models):
        self._models = models

    def models(self):
        return self._models


class FakeBackend:
    def __init__(self, final: dict | None = None, error: BackendError | None = None):
        self.final = final or {"id": "op1", "state": "ready", "result": {"measurements": {"execution_peak_vram_bytes": 2**30}}}
        self.error = error
        self.evaluated: list[str] = []

    async def evaluate(self, model_id):
        if self.error:
            raise self.error
        self.evaluated.append(model_id)
        return {"id": "op1", "state": "queued"}

    async def get(self, operation_id):
        return self.final


def evaluate(model_id, models, backend):
    return asyncio.run(cli.evaluate_one(
        model_id, backend, FakeImporter(models), timeout_sec=5, poll_sec=0.001, progress=lambda _t: None))


def test_unknown_and_not_installed_models_fail_with_a_reason():
    assert evaluate("x/y", [], FakeBackend()).code == "model_not_found"
    assert evaluate("x/y", [descriptor("x/y", installed=False)], FakeBackend()).code == "model_not_installed"


def test_an_evaluated_model_is_not_measured_again():
    backend = FakeBackend()
    outcome = evaluate("x/y", [descriptor("x/y", measured=True)], backend)
    assert outcome.status == "already_evaluated" and backend.evaluated == []


def test_a_lora_is_guided_to_evaluate_its_base_first():
    backend = FakeBackend()
    models = [descriptor("lora/a", lora=True), descriptor("base/z")]
    outcome = evaluate("lora/a", models, backend)
    assert outcome.status == "not_applicable" and backend.evaluated == []
    assert "./mf.sh models evaluate base/z" in outcome.message
    assert outcome.detail["base_pending_evaluation"] == ["base/z"]


def test_a_lora_without_a_base_is_guided_to_import_one():
    outcome = evaluate("lora/a", [descriptor("lora/a", lora=True)], FakeBackend())
    assert outcome.status == "not_applicable" and "models import" in outcome.message


def test_a_lora_with_an_evaluated_base_is_already_usable():
    outcome = evaluate("lora/a", [descriptor("lora/a", lora=True), descriptor("base/z", measured=True)], FakeBackend())
    assert outcome.status == "not_applicable" and "そのまま載せられます" in outcome.message


def test_an_image_model_is_evaluated_through_the_backend():
    backend = FakeBackend()
    outcome = evaluate("x/y", [descriptor("x/y")], backend)
    assert outcome.status == "evaluated" and backend.evaluated == ["x/y"]
    assert outcome.detail["result"]["measurements"]["execution_peak_vram_bytes"] == 2**30


def test_a_failed_evaluation_reports_the_server_s_reason():
    backend = FakeBackend(final={"id": "op1", "state": "failed", "error_code": "model_evaluation_timeout", "error_message": "時間切れ"})
    outcome = evaluate("x/y", [descriptor("x/y")], backend)
    assert outcome.status == "failed" and outcome.code == "model_evaluation_timeout"


def test_a_refusal_from_the_server_is_reported():
    backend = FakeBackend(error=BackendError("local_evaluation_unsupported", "画面の評価から"))
    assert evaluate("x/y", [descriptor("x/y")], backend).code == "local_evaluation_unsupported"


def test_without_a_key_file_nothing_is_attempted(tmp_path):
    settings = fake_settings(tmp_path)
    results = asyncio.run(cli.run(["x/y"], settings=settings, url="http://127.0.0.1:1", direct=False, timeout_sec=1))
    assert results[0].code == "local_admin_token_missing"


def test_direct_mode_refuses_while_the_server_answers(tmp_path):
    settings = fake_settings(tmp_path)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"status": "ok"}))
    results = asyncio.run(cli.run(["x/y"], settings=settings, url="http://127.0.0.1:9130", direct=True,
                                  timeout_sec=1, transport=transport))
    assert results[0].code == "server_running"
    assert not (settings.data_dir / "media-forge.sqlite3").exists()  # data dir を開いていない


def test_non_loopback_urls_are_refused(capsys):
    with pytest.raises(SystemExit):
        cli.main(["x/y", "--url", "http://example.com:9130"])
