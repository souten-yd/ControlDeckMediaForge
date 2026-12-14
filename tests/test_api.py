from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import jsonschema
from fastapi.testclient import TestClient

from mediaforge import __version__ as mediaforge_version
from conftest import fake_settings, wait_terminal
from mediaforge.app import create_app
from mediaforge.config import Settings
from mediaforge.domain import JobRequest
from mediaforge.store import Store


def request(intent: str = "a tiny blue robot", **constraints):
    return {
        "operation": "image.generate",
        "intent": intent,
        "model_policy": "auto",
        "constraints": {"width": 96, "height": 64, **constraints},
        "output": {"format": "png", "count": 1},
        "local_only": True,
    }


def test_health_defaults_to_setup_required(client):
    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "setup_required"
    assert payload["contract_version"] == "2.0"
    assert payload["contributions"]["navigation:workspace"] == "available"
    assert payload["contributions"]["workflow_executor:media.generate"] == "available"
    assert payload["contributions"]["agent_tool:media.pack"] == "available"
    assert payload["contributions"]["context_action:edit-image"] == "available"


def test_health_uses_only_control_deck_reason_codes(client):
    allowed = {
        "service_not_running", "service_unreachable", "setup_incomplete", "worker_not_installed",
        "model_not_installed", "runtime_incompatible", "contract_incompatible", "capability_not_granted",
        "permission_denied", "resource_unavailable", "dependency_unavailable", "health_check_failed", "unknown",
    }
    payload = client.get("/health").json()
    for contribution in payload["contributions"].values():
        if isinstance(contribution, dict):
            assert contribution["reason_code"] in allowed


def test_health_supports_all_states_only_when_test_endpoint_is_enabled(client, monkeypatch):
    monkeypatch.setenv("MEDIA_FORGE_ENABLE_TEST_ENDPOINTS", "1")
    for state in ("healthy", "degraded", "unavailable", "setup_required"):
        response = client.post("/test/health", json={"status": state})
        assert response.status_code == 200
        assert response.json()["status"] == state


def test_health_switch_is_hidden_by_default(client, monkeypatch):
    monkeypatch.delenv("MEDIA_FORGE_ENABLE_TEST_ENDPOINTS", raising=False)
    response = client.post("/test/health", json={"status": "healthy"})

    assert response.status_code == 404


def test_schema_path_cannot_escape_schema_directory(client):
    assert client.get("/schemas/not-present.json").status_code == 404


def test_all_public_schemas_fit_host_discovery_without_contract_changes(client):
    root = Path(__file__).parents[1] / "schemas"
    for path in sorted(root.glob("*.json")):
        response = client.get(f"/schemas/{path.name}")
        assert response.status_code == 200, path.name
        assert response.headers["content-type"] == "application/schema+json"
        assert len(response.content) <= 64 * 1024, path.name
        assert response.json() == json.loads(path.read_text(encoding="utf-8")), path.name


def test_fake_generation_registers_asset_and_complete_provenance(client):
    created = client.post("/api/v1/jobs", json=request())
    assert created.status_code == 202
    assert created.headers["location"].startswith("/api/v1/jobs/job_")
    job = wait_terminal(client, created.json()["id"])
    assert job["status"] == "succeeded"
    assert len(job["asset_ids"]) == 1

    asset_id = job["asset_ids"][0]
    asset = client.get(f"/api/v1/assets/{asset_id}").json()
    assert (asset["width"], asset["height"], asset["mime_type"]) == (96, 64, "image/png")
    content = client.get(f"/api/v1/assets/{asset_id}/content")
    assert content.status_code == 200 and content.content.startswith(b"\x89PNG")

    provenance = client.get(f"/api/v1/assets/{asset_id}/provenance").json()
    assert provenance["asset_id"] == asset_id
    assert provenance["model_id"] == "media-forge/fake-image"
    assert provenance["weights_hash"] and provenance["license"] == "CC0-1.0"
    # 版は毎リリース動く。固定値ではなく、実際に動いている版が記録されることを見る。
    assert provenance["tool_versions"]["media-forge"] == mediaforge_version
    assert provenance["output_sha256"] == asset["sha256"]
    assert provenance["parent_asset_ids"] == []
    assert provenance["warnings"] == []
    assert {item["validator"] for item in provenance["validation"]} == {
        "image.non_empty",
        "image.dimensions",
        "image.mode",
        "image.alpha",
    }
    root = Path(__file__).parents[1]
    jsonschema.validate(asset, json.loads((root / "schemas/asset.json").read_text(encoding="utf-8")))
    jsonschema.validate(provenance, json.loads((root / "schemas/provenance.json").read_text(encoding="utf-8")))
    stored = client.app.state.store.asset_path(asset_id)
    sidecar = client.app.state.store.asset_dir / f"{asset_id}.provenance.json"
    assert stored.stat().st_mode & 0o777 == 0o600
    assert sidecar.stat().st_mode & 0o777 == 0o600
    assert list(client.app.state.store.work_dir.iterdir()) == []


def test_same_intent_and_seed_are_deterministic(client):
    hashes = []
    for _ in range(2):
        created = client.post("/api/v1/jobs", json=request(seed=17)).json()
        job = wait_terminal(client, created["id"])
        hashes.append(client.get(f"/api/v1/assets/{job['asset_ids'][0]}").json()["sha256"])
    assert hashes[0] == hashes[1]


def test_local_only_remote_request_is_rejected_by_backend(client):
    payload = request()
    payload["local_only"] = False
    response = client.post("/api/v1/jobs", json=payload)
    assert response.status_code == 422
    assert client.get("/api/v1/jobs").json()["items"] == []


def test_video_request_shape_is_bounded_before_runtime_admission(client):
    base = {
        "operation": "video.generate",
        "intent": "turn toward the camera",
        "output": {"format": "mp4"},
    }
    assert client.post("/api/v1/jobs", json=base).status_code == 202

    wrong_format = {**base, "output": {"format": "png"}}
    assert client.post("/api/v1/jobs", json=wrong_format).status_code == 422

    image_as_video = request()
    image_as_video["output"] = {"format": "mp4"}
    assert client.post("/api/v1/jobs", json=image_as_video).status_code == 422

    edit_without_input = {**base, "operation": "video.edit"}
    assert client.post("/api/v1/jobs", json=edit_without_input).status_code == 422

    too_many_keyframes = {
        **base,
        "inputs": [{"asset_id": f"asset_{index:032x}"} for index in range(9)],
    }
    assert client.post("/api/v1/jobs", json=too_many_keyframes).status_code == 422


def test_capability_discovery_does_not_expose_model_names(client):
    response = client.get("/api/v1/capabilities")

    assert response.status_code == 200
    capabilities = response.json()["capabilities"]
    assert "image.single_reference_edit" in capabilities
    assert "image.inpaint" in capabilities
    assert "image.outpaint" in capabilities
    assert "image.multi_reference_edit" in capabilities
    assert "image.variation" in capabilities
    serialized = json.dumps(response.json()).lower()
    assert "fake-image" not in serialized
    assert "flux" not in serialized
    assert "qwen" not in serialized


def test_model_catalog_reports_candidate_without_exposing_local_paths(client):
    response = client.get("/api/v1/models")

    assert response.status_code == 200
    model = response.json()["items"][0]
    assert model["id"] == "black-forest-labs/FLUX.2-klein-4B"
    assert model["state"] == "experimental"
    assert model["healthy"] is False
    assert model["license"] == "Apache-2.0"
    serialized = json.dumps(response.json())
    assert "/data" not in serialized and "/home" not in serialized


def test_model_catalog_adds_trusted_presentation_metadata(tmp_path: Path):
    root = Path(__file__).parents[1]
    app = create_app(Settings(
        data_dir=tmp_path / "data",
        model_manifest=root / "worker_packs/image/models.json",
        model_catalog_manifest=root / "worker_packs/image/catalog.json",
        model_store_root=tmp_path / "models",
        hf_home=tmp_path / "hf",
    ))

    with TestClient(app) as value:
        response = value.get("/api/v1/models")

    assert response.status_code == 200
    images = [item for item in response.json()["items"] if "image" in item["media_types"]]
    assert [item["display_name"] for item in images] == [
        "FLUX.2 Klein 4B",
        "Qwen Image 2512",
        "Illustrious XL v2.0",
        "Segmind SSD-1B (FP16)",
        # 直す道具も、画像を扱う道具として同じ一覧に並ぶ。
        "SwinIR 実写 4倍",
        "NAFNet ブレ補正",
        "LaMa 消して埋める",
        # 32B は python の拡散スタックに載らないので GGUF を native の駆動系で
        # 回す。経路が違っても、選べる道具として同じ一覧に並ぶ。
        "FLUX.2 dev 32B (GGUF Q4_K_M)",
        # 切り抜きの重みも、画像を扱う道具として並ぶ。生成の routing には
        # 出ない（capabilities が image.matting だけである）。
        "BiRefNet Lite 切り抜き",
        "Qwen-Image-2.1 Q8 (Vulkan / Research)",
        # sprite-forge 移植の 2 本。Anima は Vulkan（非商用ライセンスの同意が要る gated）、
        # JoyAI は ROCm の複数参照編集（Apache-2.0・外部）。どちらも手動選択のみ。
        "Anima 2B (Base v1.0 / Turbo v1.1, Vulkan)",
        "JoyAI-Image-Edit-Plus 16B (複数参照の編集)",
    ]
    anima = next(item for item in images if item["id"] == "circlestone-labs/Anima")
    assert anima["gated"] is True and "Non-Commercial" in anima["license_notice"]
    joy = next(item for item in images if item["id"].startswith("jdopensource/JoyAI"))
    assert joy["gated"] is False
    assert all(item["source"]["revision"] == item["revision"] for item in images)
    assert all("path" not in item for item in response.json()["items"])


def test_manual_model_policy_is_explicit_opt_in(client):
    missing = request()
    missing["model_policy"] = "manual"
    assert client.post("/api/v1/jobs", json=missing).status_code == 422

    implicit = request()
    implicit["model_id"] = "media-forge/fake-image"
    assert client.post("/api/v1/jobs", json=implicit).status_code == 422


def test_fake_worker_rejects_unsupported_output_format_explicitly(client):
    payload = request()
    payload["output"]["format"] = "webp"
    created = client.post("/api/v1/jobs", json=payload).json()
    failed = wait_terminal(client, created["id"])

    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "unsupported_output_format"


def test_worker_crash_fails_only_that_job_and_runner_survives(client):
    crashed = client.post("/api/v1/jobs", json=request(_fake_crash=True)).json()
    failed = wait_terminal(client, crashed["id"])
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "worker_crash"
    # Worker-provided text is never copied to the job; its exit status is enough.
    message = failed["error"]["message"]
    assert "exited with code 19" in message
    assert "SYNTHETIC_PRIVATE_TEXT" not in message and "hf_abcdefgh" not in message

    healthy = client.post("/api/v1/jobs", json=request("the next request")).json()
    assert wait_terminal(client, healthy["id"])["status"] == "succeeded"
    assert client.get("/health").status_code == 200


def test_running_and_queued_jobs_can_be_canceled(client):
    running = client.post("/api/v1/jobs", json=request(_fake_delay_sec=1)).json()
    deadline = time.monotonic() + 2
    while client.get(f"/api/v1/jobs/{running['id']}").json()["status"] == "queued":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    queued = client.post("/api/v1/jobs", json=request("queued cancellation")).json()

    assert client.delete(f"/api/v1/jobs/{queued['id']}").json()["status"] == "canceled"
    assert client.delete(f"/api/v1/jobs/{running['id']}").status_code == 200
    assert wait_terminal(client, running["id"])["status"] == "canceled"
    assert list(client.app.state.store.work_dir.iterdir()) == []


def test_worker_timeout_is_explicit_and_core_survives(tmp_path: Path):
    app = create_app(fake_settings(tmp_path / "timeout", worker_timeout_sec=0.05))
    with TestClient(app) as client:
        created = client.post("/api/v1/jobs", json=request(_fake_delay_sec=1)).json()
        failed = wait_terminal(client, created["id"])
        assert failed["status"] == "failed"
        assert failed["error"]["code"] == "worker_timeout"
        assert client.get("/health").status_code == 200


def test_graceful_service_stop_is_not_reported_as_worker_crash(tmp_path: Path):
    data_dir = tmp_path / "shutdown"
    app = create_app(fake_settings(tmp_path / "shutdown-settings", data_dir=data_dir, worker_timeout_sec=3))
    with TestClient(app) as client:
        created = client.post("/api/v1/jobs", json=request(_fake_delay_sec=2)).json()
        deadline = time.monotonic() + 2
        while client.get(f"/api/v1/jobs/{created['id']}").json()["status"] == "queued":
            assert time.monotonic() < deadline
            time.sleep(0.01)

    stopped = Store(data_dir).get_job(created["id"])
    assert stopped.status == "failed"
    assert stopped.error is not None and stopped.error.code == "service_stopped"


def test_queued_job_resumes_after_service_start(tmp_path: Path):
    data_dir = tmp_path / "resume"
    store = Store(data_dir)
    store.initialize()
    queued = store.create_job(JobRequest(operation="image.generate", intent="resume queued job"))

    with TestClient(create_app(fake_settings(tmp_path / "resume-settings", data_dir=data_dir, worker_timeout_sec=3))) as client:
        resumed = wait_terminal(client, queued.id)

    assert resumed["status"] == "succeeded"


def test_unavailable_operation_fails_explicitly(client):
    payload = request()
    payload["operation"] = "asset.pack"
    payload["inputs"] = [{"asset_id": "asset_" + "0" * 32}]
    payload["output"] = {"format": "zip", "count": 1}
    created = client.post("/api/v1/jobs", json=payload).json()
    failed = wait_terminal(client, created["id"])
    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "unsupported_pack_profile"


def test_available_real_model_requires_host_managed_lease(tmp_path: Path):
    model_id = "owner/model"
    revision = "d" * 40
    hf_home = tmp_path / "hf"
    repo = hf_home / "hub/models--owner--model"
    blob_content = b"test"
    digest = hashlib.sha256(blob_content).hexdigest()
    blob = repo / "blobs" / digest
    blob.parent.mkdir(parents=True)
    blob.write_bytes(blob_content)
    config_blob = repo / "blobs" / ("f" * 64)
    config_blob.write_text("{}", encoding="utf-8")
    snapshot = repo / "snapshots" / revision
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").symlink_to(config_blob)
    (snapshot / "model.safetensors").symlink_to(blob)
    manifest = tmp_path / "models.json"
    manifest.write_text(json.dumps({
        "schema_version": "1.0",
        "models": [{
            "model_id": model_id,
            "family": "test",
            "version": "1",
            "revision": revision,
            "weights_hash": "sha256:" + "e" * 64,
            "license": "Apache-2.0",
            "runtime_adapter": "test",
            "capabilities": ["image.text_to_image"],
            "hardware_backends": ["rocm"],
            "state": "available",
            "measurements": {
                "resident_vram_bytes": 1,
                "execution_peak_vram_bytes": 2,
                "cold_load_peak_vram_bytes": 3,
                "headroom_vram_bytes": 4,
                "measured_runtime_sec": 1,
            },
            "policy_rank": {"auto": 1},
            "required_files": ["config.json"],
            "weights": [{"path": "model.safetensors", "size_bytes": 4, "sha256": digest}],
        }],
    }), encoding="utf-8")
    app = create_app(Settings(data_dir=tmp_path / "data", model_manifest=manifest, hf_home=hf_home))

    with TestClient(app) as local_client:
        created = local_client.post("/api/v1/jobs", json=request()).json()
        failed = wait_terminal(local_client, created["id"])

    assert failed["status"] == "failed"
    assert failed["error"]["code"] == "host_lease_required"


def test_workspace_asset_delete_reports_each_outcome_separately(client):
    """まとめ削除は一括で成否が決まらない。どれが残ったのかを言えること。"""
    first = wait_terminal(client, client.post("/api/v1/jobs", json=request()).json()["id"])
    second = wait_terminal(
        client, client.post("/api/v1/jobs", json=request(intent="another one")).json()["id"]
    )
    kept = first["asset_ids"][0]
    removed = second["asset_ids"][0]
    missing = "asset_" + "f" * 32

    response = client.post(
        "/workspace-api/assets/delete", json={"asset_ids": [removed, missing]}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["deleted_count"] == 1
    outcomes = {item["asset_id"]: item for item in body["items"]}
    assert outcomes[removed]["deleted"] is True
    assert outcomes[missing] == {
        "asset_id": missing, "deleted": False,
        "code": "asset_not_found", "message": "already gone",
    }

    assert client.get(f"/api/v1/assets/{removed}").status_code == 404
    assert client.get(f"/api/v1/assets/{kept}").status_code == 200
    assert not client.app.state.store.asset_dir.joinpath(f"{removed}.provenance.json").exists()


def test_workspace_asset_delete_is_not_a_public_api(client):
    assert "/workspace-api/assets/delete" not in client.get("/openapi.json").json()["paths"]
    assert client.post("/workspace-api/assets/delete", json={"asset_ids": []}).status_code == 422


def test_a_batch_loads_the_model_once(tmp_path: Path, monkeypatch):
    """続けて来る job は worker を使い回す。

    差分を 4 枚作る creative batch は count=1 の job 4 本に展開される。
    worker の main() は stdin を1行ずつ読む loop で、ImageWorker は
    読み込んだ adapter を持ち続ける作りなのに、呼び出し側が communicate() で
    stdin を閉じてプロセスごと捨てていた。実機では 1 本ごとに載せ直して
    load_sec=13.15 / 12.78 を続けて払っていた（service.log, 2026-09-04）。
    """
    import asyncio

    spawned = 0
    real = asyncio.create_subprocess_exec

    async def counting(*args, **kwargs):
        nonlocal spawned
        spawned += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting)
    app = create_app(fake_settings(tmp_path / "batch"))
    with TestClient(app) as client:
        created = [client.post("/api/v1/jobs", json=request()).json()["id"] for _ in range(4)]
        for job_id in created:
            assert wait_terminal(client, job_id, timeout=15)["status"] == "succeeded"
    assert spawned == 1


def test_a_finished_batch_does_not_keep_the_model_loaded(tmp_path: Path):
    """続きが無くなったら下ろす。載せたままにするのは待っている job がある間だけ。"""
    app = create_app(fake_settings(tmp_path / "release"))
    with TestClient(app) as client:
        created = client.post("/api/v1/jobs", json=request()).json()["id"]
        assert wait_terminal(client, created)["status"] == "succeeded"
        assert client.app.state.jobs._warm_worker is None


def test_worker_exit_description_names_the_signal():
    from mediaforge.jobs import describe_worker_exit

    assert describe_worker_exit(19) == "worker exited with code 19"
    assert describe_worker_exit(-9) == "worker was killed by SIGKILL"
    assert "unknown" in describe_worker_exit(None)


def test_image_worker_diagnostic_content_cannot_reach_local_api_logs_or_owned_host_outbox(tmp_path, caplog):
    import sqlite3
    from types import SimpleNamespace

    from mediaforge.domain import JobStatus

    reports = []

    class Reporter:
        execution = SimpleNamespace(owns_terminal=True)

        async def progress(self, *_args, **_kwargs):
            pass

        async def terminal(self, status, **fields):
            reports.append((status, fields))

    app = create_app(fake_settings(tmp_path))
    with TestClient(app) as local:
        manager = local.app.state.jobs
        for key, expected in (("_fake_crash", "worker_crash"), ("_fake_private_error", "worker_error")):
            job = manager.store.create_job(
                JobRequest.model_validate(request(**{key: True})), host_managed=True,
                initial_status=JobStatus.RUNNING, owned_host_binding=(f"synthetic-host-job-{key}", "media-forge"),
            )
            # Run the real synthetic child, real update/outbox and HTTP API; only Host transport is substituted.
            local.portal.call(manager._execute_worker, job.id, Reporter())
            response = local.get(f"/api/v1/jobs/{job.id}")
            assert response.status_code == 200
            doc = response.json()
            assert doc["status"] == "failed" and doc["error"]["code"] == expected
            assert "exited with code 19" in doc["error"]["message"]
            with sqlite3.connect(manager.store.db_path) as db:
                error, terminal, sent = db.execute(
                    "SELECT j.error_json,o.terminal_json,o.sent FROM jobs j "
                    "JOIN owned_job_terminals o ON o.job_id=j.id WHERE j.id = ?", (job.id,),
                ).fetchone()
            assert sent == 1
            assert {k: v for k, v in json.loads(error).items() if not k.startswith("_")} == doc["error"]
            assert reports[-1][0] == "failed"
            assert reports[-1][1]["error"] == json.loads(terminal)["error"] == doc["error"]["message"]
            observed = " ".join([response.text, error, terminal, json.dumps(reports[-1]), caplog.text])
            for marker in ("SYNTHETIC_PRIVATE_TEXT_6B2", "SYNTHETIC_PRIVATE_CODE_6B2",
                           "hf_abcdefgh", "/tmp/synthetic-home-6b2"):
                assert marker not in observed
    assert "exited with code 19" in caplog.text


def test_legacy_worker_diagnostics_are_filtered_at_api_and_pending_host_replay(tmp_path):
    import sqlite3

    from mediaforge.domain import ErrorDetail, JobStatus

    app = create_app(fake_settings(tmp_path))
    marker = "SYNTHETIC_LEGACY_PRIVATE_6B2 /tmp/private-old"
    legacy = f"worker exited with code 19\n--- worker stderr (tail) ---\n{marker}"
    with TestClient(app) as local:
        store = local.app.state.jobs.store
        for sent in (0, 1):
            job = store.create_job(JobRequest.model_validate(request()), host_managed=True,
                                   initial_status=JobStatus.FAILED,
                                   owned_host_binding=(f"fixture-legacy-{sent}", "media-forge"))
            with sqlite3.connect(store.db_path) as db:
                db.execute("UPDATE jobs SET error_json=? WHERE id=?", (ErrorDetail(code="worker_crash", message=legacy).model_dump_json(), job.id))
                db.execute("UPDATE owned_job_terminals SET terminal_json=?,sent=? WHERE job_id=?",
                           (json.dumps({"status": "failed", "error": legacy}, sort_keys=True), sent, job.id))
            api = local.get(f"/api/v1/jobs/{job.id}").json()
            outbox = store.owned_job_terminal(job.id)
            assert api["id"] == job.id and api["status"] == outbox["payload"]["status"] == "failed"
            assert api["error"]["message"] == outbox["payload"]["error"]
            assert marker not in api["error"]["message"] and "exited with code 19" in api["error"]["message"]
            with sqlite3.connect(store.db_path) as db:
                historical, actual_sent = db.execute("SELECT terminal_json,sent FROM owned_job_terminals WHERE job_id=?", (job.id,)).fetchone()
            assert actual_sent == sent
            assert (marker in json.loads(historical)["error"]) == bool(sent)
            if not sent:
                store.acknowledge_owned_job_terminal(job.id, outbox["payload"], sent=True)
                assert store.owned_job_terminal(job.id)["sent"]


def test_legacy_unknown_worker_codes_and_oom_do_not_escape_but_safe_application_class_survives(tmp_path):
    import sqlite3

    from mediaforge.domain import ErrorDetail, JobStatus

    app = create_app(fake_settings(tmp_path))
    marker = "SYNTHETIC_UNCLASSIFIED_PRIVATE_6B2"
    cases = [
        ("resource_oom", "resource_oom", "memory"),
        (marker, "worker_error", "worker failed"),
        ("service_restarted", "service_restarted", "failure code"),
    ]
    with TestClient(app) as local:
        store = local.app.state.jobs.store
        for index, (old_code, new_code, hint) in enumerate(cases):
            job = store.create_job(JobRequest.model_validate(request()), host_managed=True,
                                   initial_status=JobStatus.FAILED,
                                   owned_host_binding=(f"legacy-classification-{index}", "media-forge"))
            with sqlite3.connect(store.db_path) as db:
                db.execute("UPDATE jobs SET error_json=? WHERE id=?",
                           (ErrorDetail(code=old_code, message=marker).model_dump_json(), job.id))
                db.execute("UPDATE owned_job_terminals SET terminal_json=? WHERE job_id=?",
                           (json.dumps({"status": "failed", "error": marker}, sort_keys=True), job.id))
            response = local.get(f"/api/v1/jobs/{job.id}").json()
            outbox = store.owned_job_terminal(job.id)
            assert response["error"]["code"] == new_code and hint in response["error"]["message"]
            assert outbox["payload"]["error"] == response["error"]["message"]
            assert marker not in json.dumps(response) + json.dumps(outbox)
            store.acknowledge_owned_job_terminal(job.id, outbox["payload"], sent=True)
            assert store.owned_job_terminal(job.id)["sent"]


def test_bounded_worker_read_error_retires_worker_and_does_not_leak_details(tmp_path, monkeypatch, caplog):
    from mediaforge.jobs import JobManager

    async def blocked_line(*_args, **_kwargs):
        raise ValueError("SYNTHETIC_OVERSIZED_OUTPUT_PRIVATE_6B2")

    monkeypatch.setattr(JobManager, "_exchange_while_progressing", blocked_line)
    with TestClient(create_app(fake_settings(tmp_path))) as local:
        job = local.post("/api/v1/jobs", json=request()).json()
        failed = wait_terminal(local, job["id"])
        assert local.app.state.jobs._warm_worker is None
    assert failed["error"] == {"code": "worker_output_too_large", "message": "worker output exceeded its bound"}
    assert "SYNTHETIC_OVERSIZED_OUTPUT_PRIVATE_6B2" not in caplog.text


def test_resource_oom_message_says_the_gpu_is_shared_and_how_to_wait_or_free_it():
    from mediaforge.jobs import OOM_USER_HINT

    assert "GPU" in OOM_USER_HINT and "待って" in OOM_USER_HINT and "空け" in OOM_USER_HINT
