"""Wan2.2 Animate-2（参照画像 1 枚 + 動きの手本の動画 1 本 -> 動画）の試験。GPU・重みは使わない。

目的: 次を機械で守る。
- 契約: video.generate は「画像 1 枚 + mp4/webm 1 本（順不同）」だけを動画つきの入力として受け、
  capability を video.character_animate にする。動画 1 本だけ・動画 2 本・3 件以上は今までどおり断る。
- worker への渡し方: 参照は source_path、手本は driving_path。受けられない adapter へ手本が来たら断る。
- adapter の分岐: diffusers.wan2.2-animate2 は joyai-diffusers の Python で動画 worker を起動する。
- 台帳: 固定した revision・Apache-2.0・weights の sha256・weights_hash が再計算と一致する。
- 注意: フレームごとの SDPA が、マスク付き注意の素朴な実装と数値で一致する（BlockMask を使わない代わりの経路）。
評価: 実 GPU の生成は NOT TESTED（docs/implementation-status.md）。ここは配線と数値の同値だけを見る。
対象: backend/mediaforge/jobs.py、backend/mediaforge/domain.py、worker_packs/video/animate2.py、
  worker_packs/video/worker.py、worker_packs/image/models.json
根拠: docs/api.md（Character animation）、diffusers 0.43.0 の WanAnimate2AttnProcessor（cached モード）の意味。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
MODEL_ID = "Wan-AI/Wan2.2-Animate-2-14B-Distilled-Diffusers"
ADAPTER = "diffusers.wan2.2-animate2"
REVISION = "59e4141466bcb1bf9733eca1bc78be6891c9fbdf"
# 本番の joyai-diffusers の Python（読むだけ・pyc は書かない）。無ければ数値の試験は skip する。
JOYAI_PYTHON = Path(
    "/data1tb/ControlDeck/data/feature-data/media-forge/runtimes/joyai-diffusers/.venv/bin/python"
)


def register(store, root: Path, mime: str) -> str:
    from mediaforge.domain import Asset, JobRequest, Provenance
    from mediaforge.store import utc_now

    content = uuid.uuid4().bytes
    asset_id = f"asset_{uuid.uuid4().hex}"
    provenance_id = f"prov_{uuid.uuid4().hex}"
    source = root / f"src-{uuid.uuid4().hex}"
    source.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    now = utc_now()
    job = store.create_job(JobRequest(operation="media.inspect", intent="fixture"))
    store.register_asset(
        Asset(
            id=asset_id, job_id=job.id, parent_asset_ids=[], mime_type=mime,
            size_bytes=len(content), sha256=digest, suggested_filename="f",
            provenance_id=provenance_id, created_at=now,
        ),
        Provenance(
            id=provenance_id, asset_id=asset_id, parent_asset_ids=[], operation="fixture",
            intent="fixture", model_id="none", model_version="0", weights_hash="none",
            license="CC0-1.0", runtime_adapter="test", runtime_version="1", tool_versions={},
            seed=0, parameters={}, reference_asset_hashes={}, postprocessing=[], validation=[],
            warnings=[], output_sha256=digest, created_at=now,
        ),
        source,
    )
    return asset_id


def manager_and_job(tmp_path: Path, mimes: list[str]):
    from mediaforge.domain import JobRequest
    from mediaforge.jobs import JobManager
    from mediaforge.store import Store

    store = Store(tmp_path / "data")
    store.initialize()
    ids = [register(store, tmp_path, mime) for mime in mimes]
    job = store.get_job(store.create_job(JobRequest(
        operation="video.generate", intent="the character dances", constraints={},
        inputs=[{"asset_id": item} for item in ids], output={"format": "mp4", "count": 1},
    )).id)
    return JobManager(store), job, ids


# ---- 契約 ---------------------------------------------------------------------------------

def test_the_request_with_one_image_and_one_video_is_accepted() -> None:
    from mediaforge.domain import JobRequest

    request = JobRequest(
        operation="video.generate", intent="x", output={"format": "mp4", "count": 1},
        inputs=[{"asset_id": f"asset_{index:032x}"} for index in range(2)],
    )
    assert len(request.inputs) == 2
    # 入力の上限は今までどおり 8 件。
    with pytest.raises(ValueError, match="at most eight"):
        JobRequest(
            operation="video.generate", intent="x", output={"format": "mp4", "count": 1},
            inputs=[{"asset_id": f"asset_{index:032x}"} for index in range(9)],
        )


def test_the_schema_still_bounds_video_inputs_and_names_the_combination() -> None:
    schema = json.loads((ROOT / "schemas/job-request.json").read_text(encoding="utf-8"))
    assert "video.character_animate" in schema["properties"]["inputs"]["description"]
    video_rule = next(
        rule for rule in schema["allOf"]
        if rule.get("if", {}).get("properties", {}).get("operation", {}).get("enum")
        == ["video.generate", "video.edit"]
    )
    assert video_rule["then"]["properties"]["inputs"]["maxItems"] == 8


@pytest.mark.parametrize("order", [("image/png", "video/mp4"), ("video/webm", "image/jpeg")])
def test_one_image_and_one_video_in_either_order_is_character_animate(tmp_path, order) -> None:
    manager, job, _ = manager_and_job(tmp_path, list(order))
    assert manager._model_capability(job) == "video.character_animate"
    manager._validate_input_assets(job)  # 断らない


@pytest.mark.parametrize(
    "mimes",
    [
        ["image/png", "image/png"],      # 画像 2 枚は multi_keyframe のまま
        ["video/mp4", "video/mp4"],      # 動画 2 本
        ["video/mp4", "application/zip"],
    ],
)
def test_other_pairs_do_not_become_character_animate(tmp_path, mimes) -> None:
    manager, job, _ = manager_and_job(tmp_path, mimes)
    assert manager._model_capability(job) == "video.multi_keyframe"


@pytest.mark.parametrize(
    "mimes",
    [["video/mp4"], ["video/mp4", "video/webm"], ["image/png", "image/png", "video/mp4"]],
)
def test_a_video_input_outside_the_one_combination_is_refused(tmp_path, mimes) -> None:
    from mediaforge.jobs import WorkerFailure

    manager, job, _ = manager_and_job(tmp_path, mimes)
    with pytest.raises(WorkerFailure) as caught:
        manager._validate_input_assets(job)
    assert caught.value.code == "unsupported_reference"


def test_one_image_and_two_images_keep_their_capabilities(tmp_path) -> None:
    manager, job, _ = manager_and_job(tmp_path, ["image/png"])
    assert manager._model_capability(job) == "video.image_to_video"
    manager._validate_input_assets(job)


# ---- worker への渡し方 ------------------------------------------------------------------------

def test_the_reference_and_the_driving_video_are_materialized_separately(tmp_path) -> None:
    manager, job, ids = manager_and_job(tmp_path, ["video/webm", "image/jpeg"])
    job_root = tmp_path / "job"
    job_root.mkdir()
    inputs = manager._materialize_worker_inputs(job, job_root)
    assert set(inputs) == {"source_path", "driving_path"}
    assert inputs["source_path"].endswith("source.jpg")
    assert inputs["driving_path"].endswith("driving.webm")
    for key, asset_id in (("driving_path", ids[0]), ("source_path", ids[1])):
        assert Path(inputs[key]).read_bytes() == manager.store.asset_path(asset_id).read_bytes()


def test_an_image_alone_is_still_passed_as_the_source(tmp_path) -> None:
    manager, job, _ = manager_and_job(tmp_path, ["image/png"])
    job_root = tmp_path / "job"
    job_root.mkdir()
    assert set(manager._materialize_worker_inputs(job, job_root)) == {"source_path"}


# ---- adapter の分岐 ----------------------------------------------------------------------------

def test_animate2_runs_the_video_worker_with_the_joyai_python(tmp_path) -> None:
    from dataclasses import replace

    from mediaforge.jobs import JobManager, WorkerFailure
    from mediaforge.models.adapters import VIDEO_ADAPTERS, is_runnable
    from mediaforge.store import Store

    from test_video_model_catalog import registry

    assert ADAPTER in VIDEO_ADAPTERS and is_runnable(ADAPTER)
    model = next(item for item in registry().all() if item.model_id == MODEL_ID)
    other = replace(model, runtime_adapter="diffusers.wan2.1-t2v")
    video_python = tmp_path / "video-python"
    joyai_python = tmp_path / "joyai-python"
    video_python.write_text("")
    joyai_python.write_text("")
    store = Store(tmp_path / "data")
    store.initialize()
    manager = JobManager(store, video_runtime_python=video_python, joyai_runtime_python=joyai_python)
    assert manager._video_worker_python(model) == joyai_python
    assert manager._video_worker_python(other) == video_python
    assert manager._is_video_model(model)
    # JoyAI の runtime が無ければ、動画の runtime で代わりに走らせず断る。
    missing = JobManager(store, video_runtime_python=video_python)
    with pytest.raises(WorkerFailure) as caught:
        missing._video_worker_python(model)
    assert caught.value.code == "worker_not_installed"


def test_video_defaults_for_animate2_are_49_frames_and_the_declared_size(tmp_path) -> None:
    from mediaforge.jobs import JobManager

    from test_video_model_catalog import registry

    model = next(item for item in registry().all() if item.model_id == MODEL_ID)
    manager, job, _ = manager_and_job(tmp_path, ["image/png", "video/mp4"])
    resolved = manager._resolved_video_request(job, model)["constraints"]
    assert (resolved["width"], resolved["height"]) == (768, 512)
    assert (resolved["steps"], resolved["frames"], resolved["fps"]) == (10, 49, JobManager.DEFAULT_VIDEO_FPS)


def worker(tmp_path: Path, monkeypatch):
    from worker_packs.video import worker as module

    models = tmp_path / "models"
    work = tmp_path / "work"
    (models / "a2").mkdir(parents=True)
    (work / "job").mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(models))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work))
    return module.VideoWorker()


def animate_payload(tmp_path: Path, adapter: str = ADAPTER, **inputs: str) -> dict:
    return {
        "model": {
            "id": MODEL_ID, "path": str(tmp_path / "models" / "a2"), "version": "1",
            "weights_hash": "sha256:" + "0" * 64, "license": "Apache-2.0", "runtime_adapter": adapter,
        },
        "request": {
            "intent": "the character dances",
            "constraints": {"width": 64, "height": 48, "frames": 9, "steps": 2, "fps": 16},
        },
        "worker_output_dir": str(tmp_path / "work" / "job"),
        "worker_inputs": inputs,
    }


def test_the_worker_refuses_animate2_without_both_inputs(tmp_path, monkeypatch) -> None:
    subject = worker(tmp_path, monkeypatch)
    image = tmp_path / "work" / "job" / "source.png"
    image.write_bytes(b"x")
    with pytest.raises(ValueError, match="driving video"):
        subject.handle(animate_payload(tmp_path))
    with pytest.raises(ValueError, match="one reference image and one driving video"):
        subject.handle(animate_payload(tmp_path, driving_path=str(image)))


def test_the_worker_refuses_a_driving_video_on_other_adapters(tmp_path, monkeypatch) -> None:
    subject = worker(tmp_path, monkeypatch)
    driving = tmp_path / "work" / "job" / "driving.mp4"
    driving.write_bytes(b"x")
    with pytest.raises(ValueError, match="cannot take a driving video"):
        subject.handle(animate_payload(tmp_path, "native.wan2.2", driving_path=str(driving)))


def test_animate2_output_is_normalized_like_every_other_video(tmp_path, monkeypatch) -> None:
    """生成（GPU）だけを差し替え、手本が短くて少ないフレームが返っても正規化が通ることを見る。"""
    from PIL import Image

    subject = worker(tmp_path, monkeypatch)
    job_dir = tmp_path / "work" / "job"
    image = job_dir / "source.png"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(image)
    driving = job_dir / "driving.mp4"
    driving.write_bytes(b"not decoded here")
    seen: dict = {}

    def fake_generate(path, **kwargs):
        seen.update(kwargs)
        return [Image.new("RGB", (64, 48), (index * 20, 40, 90)) for index in range(5)]

    monkeypatch.setattr(subject._animate2, "generate", fake_generate)
    # core の venv に diffusers は無い。版の記録だけを差し替える。
    monkeypatch.setattr("importlib.metadata.version", lambda name: "0.43.0")
    result = subject.handle(animate_payload(
        tmp_path, source_path=str(image), driving_path=str(driving),
    ))
    assert seen["frames"] == 9 and seen["steps"] == 2 and seen["fps"] == 16
    assert seen["image"] == image.resolve() and seen["driving"] == driving.resolve()
    output = result["outputs"][0]
    assert output["mime_type"] == "video/mp4"
    assert (output["width"], output["height"], output["frame_count"]) == (64, 48, 5)
    assert result["model"]["runtime_adapter"] == ADAPTER


def test_driving_frames_are_cut_to_4n_plus_1() -> None:
    from worker_packs.video.animate2 import round_frames

    assert round_frames(100, 49) == 49
    assert round_frames(30, 49) == 29
    assert round_frames(5, 49) == 5
    assert round_frames(4, 49) == 0
    assert round_frames(0, 49) == 0


# ---- 台帳 ---------------------------------------------------------------------------------------

def test_the_catalog_entry_is_pinned_and_reproducible() -> None:
    from test_video_model_catalog import registry

    model = next(item for item in registry().all() if item.model_id == MODEL_ID)
    assert model.revision == REVISION
    assert model.license == "Apache-2.0"
    assert model.runtime_adapter == ADAPTER
    assert model.capabilities == ("video.character_animate",)
    assert not model.installed  # 何も置いていない隔離 hf_home では導入済みにならない
    canonical = "".join(
        f"{weight.path}\0{weight.size_bytes}\0{weight.sha256}\n"
        for weight in sorted(model.weights, key=lambda item: item.path)
    ).encode()
    assert model.weights_hash == "sha256:" + hashlib.sha256(canonical).hexdigest()
    assert len(model.weights) == 11 and all(len(weight.sha256) == 64 for weight in model.weights)
    assert "transformer/diffusion_pytorch_model-00004-of-00004.safetensors" in {
        weight.path for weight in model.weights
    }
    assert {"model_index.json", "modular_model_index.json", "transformer/config.json"} <= set(
        model.required_files
    )
    # 2026-12-18 に gfx1201 で 768x512・49 フレーム・10 steps を実測（生成 262 秒・torch の最大 21GiB）。
    assert model.measurement_confidence == "measured"
    assert model.execution_peak_vram_bytes == 24_000_000_000


def test_the_installed_snapshot_is_detected_in_the_hub_layout(tmp_path) -> None:
    """hub/models--*/blobs/<sha256> と snapshots/<revision>/ の置き方で導入済みになる（小さな偽の重みで検査）。"""
    from dataclasses import replace

    from mediaforge.models import ModelRegistry
    from mediaforge.models.registry import WeightFile

    from test_video_model_catalog import registry

    model = next(item for item in registry().all() if item.model_id == MODEL_ID)
    repo = tmp_path / "hub" / ("models--" + MODEL_ID.replace("/", "--"))
    snapshot = repo / "snapshots" / REVISION
    (repo / "blobs").mkdir(parents=True)
    weights = []
    for index, weight in enumerate(model.weights):
        content = f"w{index}".encode()
        digest = hashlib.sha256(content).hexdigest()
        (repo / "blobs" / digest).write_bytes(content)
        target = snapshot / weight.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(os.path.relpath(repo / "blobs" / digest, target.parent))
        weights.append(WeightFile(path=weight.path, size_bytes=len(content), sha256=digest))
    for relative in model.required_files:
        target = snapshot / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}", encoding="utf-8")
    probe = ModelRegistry((replace(model, weights=tuple(weights)),)).detect_installations(
        hf_home=tmp_path
    )
    found = probe.all()[0]
    assert found.installed and found.local_path == snapshot.resolve()
    assert found.ownership.value == "external"


# ---- 注意の数値の同値 ----------------------------------------------------------------------------

_CHECK = r"""
import sys
sys.path.insert(0, sys.argv[1])
import torch
import torch.nn.functional as F
from worker_packs.video.animate2 import frame_wise_cached_attention

torch.manual_seed(0)
B, H, D = 2, 3, 8
for frames, hw, ref_frames, ref_hw, tail in [(4, 6, 3, 5, 0), (3, 4, 1, 4, 2), (5, 2, 8, 3, 1), (1, 3, 2, 2, 0)]:
    valid = frames * hw
    L = valid + tail
    q = torch.randn(B, L, H, D)
    k = torch.randn(B, L, H, D)
    v = torch.randn(B, L, H, D)
    k_ref = torch.randn(B, ref_frames * ref_hw, H, D)
    v_ref = torch.randn(B, ref_frames * ref_hw, H, D)
    got = frame_wise_cached_attention(
        q, k, v, k_ref, v_ref, frames=frames, height_width=hw, ref_frames=ref_frames, ref_height_width=ref_hw
    )
    # 素朴な実装: 全 K/V（生成 + 参照）に対し、フレーム f の query には
    # 「生成の全 token」と「参照のフレーム f-1」だけを通す真偽マスクをかける。
    keys = torch.cat([k[:, :valid], k_ref], dim=1).transpose(1, 2)
    values = torch.cat([v[:, :valid], v_ref], dim=1).transpose(1, 2)
    mask = torch.zeros(valid, valid + ref_frames * ref_hw, dtype=torch.bool)
    mask[:, :valid] = True
    for f in range(frames):
        j = f - 1
        if 0 <= j < ref_frames:
            mask[f * hw:(f + 1) * hw, valid + j * ref_hw: valid + (j + 1) * ref_hw] = True
    expected = F.scaled_dot_product_attention(q[:, :valid].transpose(1, 2), keys, values, attn_mask=mask)
    expected = expected.transpose(1, 2)
    assert got.shape == q.shape, (got.shape, q.shape)
    assert torch.allclose(got[:, :valid], expected, atol=1e-5, rtol=1e-4), (frames, hw, (got[:, :valid] - expected).abs().max())
    assert torch.equal(got[:, valid:], q[:, valid:])  # padding の query は触らない
    # 参照が実際に効いている（効かなければマスクの試験にならない）
    no_ref = F.scaled_dot_product_attention(q[:, :valid].transpose(1, 2), k[:, :valid].transpose(1, 2), v[:, :valid].transpose(1, 2)).transpose(1, 2)
    if frames > 1:
        assert not torch.allclose(got[:, hw:valid], no_ref[:, hw:], atol=1e-5)
print("OK")
"""


def test_frame_wise_sdpa_matches_the_masked_attention() -> None:
    """core の venv に torch は無い（AGENTS.md 規則 2）。joyai-diffusers の Python で CPU 上に走らせる。"""
    if not JOYAI_PYTHON.is_file():
        pytest.skip("the joyai-diffusers runtime (torch) is not installed on this machine")
    env = {
        "PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
        "CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "", "ROCR_VISIBLE_DEVICES": "",
    }
    completed = subprocess.run(
        [str(JOYAI_PYTHON), "-I", "-c", _CHECK, str(ROOT)],
        check=False, capture_output=True, text=True, timeout=240, env=env,
    )
    assert completed.returncode == 0, completed.stderr[-1500:]
    assert completed.stdout.strip().endswith("OK")


def test_the_processor_replaces_the_mask_and_every_block() -> None:
    """install が BlockMask を作らせず、全 block の自己注意を差し替える（GPU を使わない偽の transformer で）。"""
    if not JOYAI_PYTHON.is_file():
        pytest.skip("the joyai-diffusers runtime (diffusers) is not installed on this machine")
    script = r"""
import sys, types
sys.path.insert(0, sys.argv[1])
from worker_packs.video.animate2 import install_frame_sdpa, make_processor_class
blocks = [types.SimpleNamespace(self_attn=types.SimpleNamespace(processor=None)) for _ in range(3)]
transformer = types.SimpleNamespace(blocks=blocks, create_mask=lambda *a, **k: 'mask')
assert install_frame_sdpa(transformer) == 3
assert transformer.create_mask(1, 2, x=3) is None
cls = make_processor_class()
assert all(type(b.self_attn.processor).__name__ == cls.__name__ for b in blocks)
print("OK")
"""
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1",
           "CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "", "ROCR_VISIBLE_DEVICES": ""}
    completed = subprocess.run(
        [str(JOYAI_PYTHON), "-I", "-c", script, str(ROOT)],
        check=False, capture_output=True, text=True, timeout=240, env=env,
    )
    assert completed.returncode == 0, completed.stderr[-1500:]
    assert completed.stdout.strip().endswith("OK")


def test_animate2_worker_gets_the_allocator_setting_that_survives_back_to_back_jobs() -> None:
    """目的: 同じ worker process で続けて作っても VAE の符号化で OOM しない割り当てを渡す。
    根拠: 既定では 5 本目で「予約済み・未使用 20GiB」でも 7.6GiB が取れず落ちた。512MB を超える塊を
    分けない設定で 5 本続けて通った（2026-12-18・gfx1201）。jobs は animate2 の worker にだけこれを足す。
    """
    import inspect

    from mediaforge import jobs
    from mediaforge.models.adapters import ANIMATE2_ALLOCATOR_ENV

    for name in ("PYTORCH_HIP_ALLOC_CONF", "PYTORCH_CUDA_ALLOC_CONF"):
        assert "max_split_size_mb:512" in ANIMATE2_ALLOCATOR_ENV[name]
    source = inspect.getsource(jobs.JobManager)
    assert "selected.runtime_adapter == ANIMATE2_ADAPTER" in source
    assert "environment.update(ANIMATE2_ALLOCATOR_ENV)" in source
