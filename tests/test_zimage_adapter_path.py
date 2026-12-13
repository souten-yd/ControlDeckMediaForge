"""Z-Image（HF Tongyi-MAI/Z-Image-Turbo）の取り込みが、本物の Z-Image の道を通ること。

registry の runtime_adapter は "diffusers.sdxl" と出るが、これは SDXL 専用の意味ではなく
「Diffusers の AutoPipelineForText2Image を通る adapter」の名前（worker の ADAPTERS 表）で、
pipeline クラスは model_index.json の _class_name（ZImagePipeline）で決まる。この試験は
  1. pipeline クラス → adapter の選び方（取り込み時）
  2. 導入後に観測した既定（bf16・guidance 0・9 歩・系統 Z-Image）が評価・生成の worker 要求に届くこと
  3. 偽の worker（GPU を使わない）に実際の評価の経路で渡った中身
を固定する。GPU の実生成はしない。
"""
from __future__ import annotations

import asyncio
import json
import stat
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from mediaforge import image_evaluation
from mediaforge.custom_models import _PIPELINE_ADAPTERS, UNSUPPORTED_ADAPTER, _adapter_for, _hf_base_model
from mediaforge.image_evaluation import measure_image_model, worker_payload
from mediaforge.models import ModelRegistry
from mediaforge.models.registry import WeightFile

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("pipeline", ["ZImagePipeline", "ZImageOmniPipeline"])
def test_z_image_pipelines_are_adopted_on_the_auto_pipeline_adapter(pipeline):
    adapter, capabilities, _warnings = _adapter_for("diffusers", "text-to-image", pipeline)
    assert adapter == "diffusers.sdxl" and capabilities == ("image.text_to_image",)
    assert _hf_base_model("Tongyi-MAI/Z-Image-Turbo", pipeline) == "Z-Image"


def test_z_image_does_not_share_the_dedicated_flux_adapter():
    assert _PIPELINE_ADAPTERS["ZImagePipeline"] != _PIPELINE_ADAPTERS["Flux2KleinPipeline"]
    # 専用の adapter が要るものは AutoPipeline の道へ入れない（逆も同じ）。
    assert _adapter_for("diffusers", "text-to-image", "Flux2KleinPipeline")[0] == "diffusers.flux2-klein"


def test_the_worker_serves_that_adapter_with_the_z_image_aware_class():
    source = (ROOT / "worker_packs/image/worker.py").read_text(encoding="utf-8")
    assert '"diffusers.sdxl": "DiffusersStableDiffusionAdapter"' in source
    adapter_source = (ROOT / "worker_packs/image/adapters/diffusers_sd.py").read_text(encoding="utf-8")
    assert "AutoPipelineForText2Image" in adapter_source and "is_zimage" in adapter_source


def installed_z_image(tmp_path: Path):
    snapshot = tmp_path / "snap"
    (snapshot / "transformer").mkdir(parents=True)
    (snapshot / "vae").mkdir()
    (snapshot / "model_index.json").write_text('{"_class_name": "ZImagePipeline"}', encoding="utf-8")
    (snapshot / "transformer" / "config.json").write_text("{}", encoding="utf-8")
    (snapshot / "vae" / "config.json").write_text(
        json.dumps({"sample_size": 1024, "block_out_channels": [1, 2, 3, 4]}), encoding="utf-8")
    base = next(iter(ModelRegistry.load(
        ROOT / "worker_packs/image/models.json", catalog_manifest=ROOT / "worker_packs/image/catalog.json",
        hf_home=tmp_path / "hf", model_store_root=tmp_path / "m").all()))
    descriptor = replace(
        base, model_id="Tongyi-MAI/Z-Image-Turbo", family="custom", runtime_adapter="diffusers.sdxl",
        base_model="", default_steps=None, guidance_scale=None, dtype=None, device_mode="full_device",
        weights=(WeightFile(path="w.safetensors", size_bytes=10, sha256="c" * 64),),
        installed=True, local_path=snapshot, native_width=None, native_height=None,
    )
    return replace(descriptor, **ModelRegistry._observed_defaults(descriptor, snapshot))


def test_the_observed_defaults_reach_the_evaluation_request(tmp_path):
    payload = worker_payload(installed_z_image(tmp_path), tmp_path)
    options = payload["model"]["runtime_options"]
    assert payload["model"]["runtime_adapter"] == "diffusers.sdxl"
    assert options["dtype"] == "bf16"
    assert options["guidance_scale"] == 0.0
    assert options["base_model"] == "Z-Image"
    assert payload["request"]["constraints"]["steps"] == 9


def test_a_fake_worker_receives_the_z_image_request_through_the_real_evaluation_path(tmp_path, monkeypatch):
    """GPU を使わない偽の worker に、実際の measure_image_model の経路で渡す。"""
    seen = tmp_path / "seen.json"
    worker = tmp_path / "fake-python"
    # measure_image_model は `<python> -m worker_packs.image.worker` で起動する。引数は無視して、
    # stdin の要求を保存し、成功の包みを返す偽の実行ファイル。
    worker.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "request = json.loads(sys.stdin.readline())\n"
        f"pathlib.Path({str(seen)!r}).write_text(json.dumps(request))\n"
        "out = pathlib.Path(request['worker_output_dir']); out.mkdir(parents=True, exist_ok=True)\n"
        "(out / 'a.png').write_bytes(b'png')\n"
        "print(json.dumps({'ok': True, 'result': {'outputs': [{'path': str(out / 'a.png'), 'width': 1024, 'height': 1024}],"
        " 'runtime_metrics': {'peak_vram_bytes': 1234}}}))\n",
        encoding="utf-8",
    )
    worker.chmod(worker.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(image_evaluation, "device_used_bytes", lambda: 0)

    measurement = asyncio.run(measure_image_model(
        installed_z_image(tmp_path), runtime_python=worker, work_root=tmp_path / "work",
        repository_root=ROOT, timeout_sec=30,
    ))

    request = json.loads(seen.read_text(encoding="utf-8"))
    assert request["model"]["runtime_adapter"] == "diffusers.sdxl"
    assert request["model"]["runtime_options"]["dtype"] == "bf16"
    assert request["model"]["runtime_options"]["guidance_scale"] == 0.0
    assert request["request"]["constraints"]["steps"] == 9
    assert measurement.execution_peak_vram_bytes == 1234
