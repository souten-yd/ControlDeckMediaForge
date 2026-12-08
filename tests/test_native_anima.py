"""Anima を Vulkan の sd-cli で回す adapter の試験（GPU は使わない・偽の sd-cli）。

目的: 実機で測る前に、次を機械で守る。
- 歩数でモデルと CFG が決まる（Turbo は 12 歩以下・CFG1、Base は CFG4 と negative）。
- LoRA は prompt の <lora:...> と --lora-model-dir で渡り、work の外を指さない。
- Qwen-Image-2.1 と同じ build を共有し、build の改ざん・別 GPU・lease 無しでは走らない。
- 姿勢の骨格画像はパッチ版 runtime（patch と sha256 が一致）でだけ渡し、それ以外は黙って無視せず断る。
根拠: docs/design-sprite-forge-diffusion.md、upstream docs/models/anima.md（Turbo は CFG1・8〜12 歩）。
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from mediaforge.models.adapters import NATIVE_VULKAN_ADAPTERS, runtime_installed, with_runtime_availability
from mediaforge.models.generation_defaults import normalize_base_model
from worker_packs.image import worker as image_worker
from worker_packs.image.adapters import ImageGenerationRequest, NativeAnimaAdapter

ARGV_LOG = "argv.json"


@pytest.fixture
def native_setup(tmp_path: Path, monkeypatch):
    runtime = tmp_path / "runtime"
    executable = runtime / "build/bin/sd-cli"
    executable.parent.mkdir(parents=True)
    log = tmp_path / ARGV_LOG
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\nfrom PIL import Image\n"
        "if '--list-devices' in sys.argv:\n"
        " print('Vulkan0\\tTest GPU');sys.exit(0)\n"
        "args=sys.argv\n"
        f"open({str(log)!r},'w').write(json.dumps(args))\n"
        f"open({str(log)!r}+'.env','w').write(os.environ.get('SD_ANIMA_CONTROL_EMBEDDER',''))\n"
        "Image.new('RGB',(int(args[args.index('-W')+1]),int(args[args.index('-H')+1])),(10,20,30)).save(args[args.index('--output')+1])\n"
    )
    executable.chmod(0o700)
    (runtime / "runtime.json").write_text(json.dumps({
        "commit": NativeAnimaAdapter.RUNTIME_COMMIT, "backend": "vulkan",
        "vulkan_device_index": 1, "broker_device_id": "gpu0", "device_name": "Test GPU",
        "binary_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
    }))
    model = tmp_path / "models/owner/snapshots/revision"
    for relative in (NativeAnimaAdapter.TURBO, NativeAnimaAdapter.BASE,
                     NativeAnimaAdapter.TEXT_ENCODER, NativeAnimaAdapter.VAE):
        path = model / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test weights")
    monkeypatch.setenv("MEDIA_FORGE_NATIVE_VULKAN_RUNTIME_ROOT", str(runtime))
    monkeypatch.setenv("MEDIA_FORGE_GPU_DEVICE_ID", "gpu0")
    monkeypatch.setenv("MEDIA_FORGE_VRAM_BUDGET_BYTES", str(12 * 1024**3))
    request = ImageGenerationRequest("1girl, solo", 1024, 1024, 8, 42, tmp_path / "work/out.png")
    return runtime, model, request, log


def _argv(log: Path) -> list[str]:
    return json.loads(log.read_text())


def test_low_steps_use_turbo_with_cfg_one_and_no_negative(native_setup):
    _, model, request, log = native_setup
    NativeAnimaAdapter(model, negative_prompt="worst quality").generate(request)
    argv = _argv(log)
    assert argv[argv.index("--diffusion-model") + 1].endswith("anima-turbo-v1.1.safetensors")
    assert argv[argv.index("--cfg-scale") + 1] == "1.0"
    assert "--negative-prompt" not in argv


def test_many_steps_use_base_with_its_cfg_and_negative(native_setup):
    _, model, request, log = native_setup
    NativeAnimaAdapter(model, guidance_scale=4.0, negative_prompt="worst quality").generate(replace(request, steps=28))
    argv = _argv(log)
    assert argv[argv.index("--diffusion-model") + 1].endswith("anima-base-v1.0.safetensors")
    assert argv[argv.index("--cfg-scale") + 1] == "4.0"
    assert argv[argv.index("--negative-prompt") + 1] == "worst quality"


def test_loras_travel_as_prompt_tags_inside_the_work_folder(native_setup, tmp_path):
    _, model, request, log = native_setup
    lora = tmp_path / "loras/style.safetensors"
    lora.parent.mkdir()
    lora.write_bytes(b"lora")
    adapter = NativeAnimaAdapter(model)
    adapter.apply_loras([{"path": str(lora), "weight": 0.8}])
    adapter.generate(request)
    argv = _argv(log)
    assert argv[argv.index("--prompt") + 1] == "1girl, solo <lora:lora0:0.8>"
    directory = Path(argv[argv.index("--lora-model-dir") + 1])
    assert directory.is_relative_to(request.output_path.parent)
    assert (directory / "lora0.safetensors").resolve() == lora.resolve()
    # 外せば次の job に残らない。
    adapter.apply_loras([])
    adapter.generate(request)
    assert "--lora-model-dir" not in _argv(log)


POSE_PATCH = {"patch": NativeAnimaAdapter.POSE_PATCH, "patch_sha256": NativeAnimaAdapter.POSE_PATCH_SHA256}


def _patched(runtime: Path, model: Path, **extra) -> None:
    profile = json.loads((runtime / "runtime.json").read_text())
    profile.update(extra or POSE_PATCH)
    (runtime / "runtime.json").write_text(json.dumps(profile))
    adapter = model / NativeAnimaAdapter.POSE_ADAPTER
    adapter.parent.mkdir(parents=True, exist_ok=True)
    adapter.write_bytes(b"pose adapter")


def _skeleton(request, size=None) -> Path:
    path = request.output_path.parent / "skeleton.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size or (request.width, request.height)).save(path)
    return path


def test_pose_is_refused_on_the_stock_runtime_not_ignored(native_setup):
    _, model, request, _ = native_setup
    with pytest.raises(ValueError, match="patched Anima runtime"):
        NativeAnimaAdapter(model).generate(replace(request, reference_paths=(_skeleton(request),)))


def test_pose_runs_on_the_patched_runtime_with_control_image_and_adapter(native_setup):
    runtime, model, request, log = native_setup
    _patched(runtime, model)
    skeleton = _skeleton(request)
    NativeAnimaAdapter(model).generate(replace(request, reference_paths=(skeleton,)))
    argv = _argv(log)
    assert argv[argv.index("--control-image") + 1] == str(skeleton)
    assert argv[argv.index("--control-strength") + 1] == "1.0"
    assert argv[argv.index("--prompt") + 1] == "1girl, solo <lora:pose:1>"
    directory = Path(argv[argv.index("--lora-model-dir") + 1])
    assert directory.is_relative_to(request.output_path.parent)
    assert Path(log.with_name(log.name + ".env").read_text()) == (model / NativeAnimaAdapter.POSE_ADAPTER)
    # 骨格が無い次の job には、制御の引数も環境も残らない。
    NativeAnimaAdapter(model).generate(request)
    assert "--control-image" not in _argv(log)
    assert log.with_name(log.name + ".env").read_text() == ""


def test_pose_refuses_a_wrong_patch_missing_adapter_wrong_size_or_many_images(native_setup):
    runtime, model, request, _ = native_setup
    _patched(runtime, model, patch=NativeAnimaAdapter.POSE_PATCH, patch_sha256="0" * 64)
    with pytest.raises(ValueError, match="patched Anima runtime"):
        NativeAnimaAdapter(model).generate(replace(request, reference_paths=(_skeleton(request),)))
    _patched(runtime, model)
    with pytest.raises(ValueError, match="match the output size"):
        NativeAnimaAdapter(model).generate(replace(request, reference_paths=(_skeleton(request, (512, 512)),)))
    with pytest.raises(ValueError, match="one pose skeleton"):
        NativeAnimaAdapter(model).generate(replace(request, reference_paths=(_skeleton(request),) * 2))
    (model / NativeAnimaAdapter.POSE_ADAPTER).unlink()
    with pytest.raises(ValueError):
        NativeAnimaAdapter(model).generate(replace(request, reference_paths=(_skeleton(request),)))


@pytest.mark.parametrize("width,height", [(1000, 1024), (256, 256), (1600, 1024)])
def test_dimensions_must_fit_the_model_grid(native_setup, width, height):
    _, model, request, _ = native_setup
    with pytest.raises(ValueError, match="multiples of 16"):
        NativeAnimaAdapter(model).generate(replace(request, width=width, height=height))


def test_generation_needs_an_admitted_vram_budget_and_no_cpu_mode(native_setup, monkeypatch):
    _, model, request, _ = native_setup
    monkeypatch.setenv("MEDIA_FORGE_VRAM_BUDGET_BYTES", "0")
    with pytest.raises(ValueError, match="admitted VRAM"):
        NativeAnimaAdapter(model).generate(request)
    with pytest.raises(ValueError, match="Vulkan GPU lease"):
        NativeAnimaAdapter(model, device_mode="cpu")


@pytest.mark.parametrize("fault", ["checksum", "version", "device", "missing_lease"])
def test_shared_runtime_fails_closed(native_setup, monkeypatch, fault):
    runtime, model, request, log = native_setup
    profile = json.loads((runtime / "runtime.json").read_text())
    if fault == "checksum":
        profile["binary_sha256"] = "0" * 64
    elif fault == "version":
        profile["commit"] = "0" * 40
    elif fault == "device":
        profile["device_name"] = "another GPU"
    else:
        monkeypatch.delenv("MEDIA_FORGE_GPU_DEVICE_ID")
    (runtime / "runtime.json").write_text(json.dumps(profile))
    with pytest.raises(ValueError):
        NativeAnimaAdapter(model).generate(request)
    assert not request.output_path.exists() and not log.exists()


def test_weights_cannot_escape_repository(native_setup, tmp_path):
    _, model, request, _ = native_setup
    outside = tmp_path / "outside.safetensors"
    outside.write_bytes(b"outside")
    weight = model / NativeAnimaAdapter.TEXT_ENCODER
    weight.unlink()
    weight.symlink_to(outside)
    with pytest.raises(ValueError, match="outside"):
        NativeAnimaAdapter(model).generate(request)


def test_worker_runs_anima_without_torch_and_sets_opaque(native_setup, monkeypatch):
    _, model, request, _ = native_setup
    work = request.output_path.parent
    work.mkdir()
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model.parent.parent))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work))

    def forbidden():
        pytest.fail("Vulkan execution must not use the Torch allocator")

    monkeypatch.setattr(image_worker, "_apply_vram_budget", forbidden)
    monkeypatch.setattr(image_worker, "_own_vram_peak", forbidden)
    result = image_worker.ImageWorker().handle({
        "model": {"id": "test/anima", "path": str(model), "version": "v", "weights_hash": "sha256:" + "a" * 64,
                  "license": "test", "runtime_adapter": "native.stable-diffusion-cpp-anima",
                  "runtime_options": {"default_steps": 8, "guidance_scale": 4.0}},
        "request": {"operation": "image.generate", "intent": "1girl",
                    "constraints": {"width": 512, "height": 512, "steps": 8, "seed": 1},
                    "output": {"format": "png", "count": 1}},
        "worker_output_dir": str(work / "outputs"),
    })
    assert result["postprocessing"] == ["alpha.set_opaque"]
    assert result["model"]["runtime_version"] == NativeAnimaAdapter.RUNTIME_COMMIT
    with Image.open(result["outputs"][0]["path"]) as image:
        assert image.mode == "RGBA" and image.getchannel("A").getextrema() == (255, 255)


def test_core_knows_the_adapter_and_gates_on_the_shared_build(native_setup):
    from test_model_routing import descriptor
    runtime, *_ = native_setup
    assert "native.stable-diffusion-cpp-anima" in NATIVE_VULKAN_ADAPTERS
    assert set(image_worker.ADAPTERS) >= NATIVE_VULKAN_ADAPTERS
    model = replace(descriptor("anima", rank=100, vram=10), runtime_adapter="native.stable-diffusion-cpp-anima",
                    hardware_backends=("vulkan",))
    assert runtime_installed(model.runtime_adapter, vulkan_root=runtime)
    (missing,) = with_runtime_availability((model,), vulkan_root=runtime / "missing")
    assert missing.healthy is False


def test_civitai_anima_loras_resolve_to_the_anima_family():
    for declared in ("Anima", "Anima Preview", "Anima 1.0"):
        assert normalize_base_model(declared) == "anima"
    assert normalize_base_model("Illustrious") == "illustrious"


def test_catalog_declares_anima_as_gated_manual_vulkan_model():
    from mediaforge.models import ModelRegistry  # noqa: F401  (import check only)
    root = Path(image_worker.__file__).parent
    models = {m["model_id"]: m for m in json.loads((root / "models.json").read_text())["models"]}
    catalog = {m["model_id"]: m for m in json.loads((root / "catalog.json").read_text())["models"]}
    entry, card = models["circlestone-labs/Anima"], catalog["circlestone-labs/Anima"]
    assert entry["manual_only"] is True and entry["hardware_backends"] == ["vulkan"]
    assert entry["runtime_adapter"] == "native.stable-diffusion-cpp-anima"
    assert card["gated"] is True and "Non-Commercial" in card["license_notice"]
    declared = {w["path"] for w in entry["weights"]}
    assert {NativeAnimaAdapter.TURBO, NativeAnimaAdapter.BASE,
            NativeAnimaAdapter.TEXT_ENCODER, NativeAnimaAdapter.VAE} <= declared
    assert card["approx_download_bytes"] == sum(w["size_bytes"] for w in entry["weights"])
