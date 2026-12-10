"""JoyAI-Image-Edit-Plus の組み込み（専用 runtime・出力サイズの bucket・停滞の検知・cuDNN の戻し）の試験。
GPU・重み・torch は使わない（実機の 1 枚は docs/implementation-status.md に実測を残した）。

目的と根拠（2026-12-10 の実機評価 / R9700・ROCm 7.2.1）:
- VAE の conv3d は MIOpen で 1 枚目が 7〜9 分固まる。VAE の encode/decode の間だけ cuDNN を切り、後で必ず戻す
  （全体で切ると transformer が 10 倍以上遅い）。
- 出力 736 は半分壊れ、768 は雑音になる（例外も NaN も無い）。確かめた bucket（512/640/704/1024）へ寄せ、外は断る。
  それでも歩ごとの潜在の標準偏差が下がらない（0.83 以上で停滞）なら、保存せず失敗にする。
- 別の runtime（Diffusers 0.43）が要るので、未導入なら job を作る前に 503 と install を返す。
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_host_execution import host_client

from mediaforge import sprite_runtime
from worker_packs.image.adapters import DiffusersJoyImageEditPlusAdapter, ImageEditRequest
from worker_packs.image.adapters import diffusers_joyimage as joy

MODEL = "jdopensource/JoyAI-Image-Edit-Plus-Diffusers"


# ── 出力の大きさ ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("asked,expected", [
    (512, 512), (640, 640), (704, 704), (1024, 1024),
    (1008, 1024),  # 16 の倍数で 32 以内なら寄せる
    (720, 704), (736, 704),  # 736 は壊れる大きさ。確かめた 704 へ寄せる（736 のまま走らせない）
    (528, 512),
])
def test_sizes_snap_to_a_verified_bucket(asked, expected):
    assert joy.snap_output_size(asked, asked) == (expected, expected)


@pytest.mark.parametrize("width,height", [
    (768, 768),  # 雑音になる大きさ（近い bucket が 64 以上離れている）
    (800, 800), (576, 576), (896, 896), (256, 256), (2048, 2048),
    (512, 1024), (1024, 640),  # 縦横比は確かめていない
])
def test_other_sizes_are_refused(width, height):
    with pytest.raises(joy.JoyAIOutputSizeError, match="not a verified size"):
        joy.snap_output_size(width, height)


def test_a_refused_size_fails_before_any_weights_are_loaded(tmp_path: Path):
    adapter = DiffusersJoyImageEditPlusAdapter(tmp_path)
    request = ImageEditRequest(prompt="x", source_path=tmp_path / "a.png", mask_path=None, width=768, height=768,
                               steps=4, seed=1, output_path=tmp_path / "o.png", strict_edit=False)
    with pytest.raises(joy.JoyAIOutputSizeError):
        adapter.edit(request)
    assert adapter.pipeline is None


def test_verified_sizes_exclude_the_measured_bad_ones():
    assert 736 not in joy.VERIFIED_SIZES and 768 not in joy.VERIFIED_SIZES
    assert joy.VERIFIED_SIZES == (512, 640, 704, 1024)


# ── 停滞の検知 ────────────────────────────────────────────────────────────

def test_stagnant_latents_fail_the_run():
    with pytest.raises(joy.JoyAIStagnationError, match="did not settle"):
        joy.check_denoising([0.85, 0.84, 0.84, 0.83], steps=4)
    with pytest.raises(joy.JoyAIStagnationError):
        joy.check_denoising([0.86] * 20, steps=20)


def test_settling_latents_pass_and_short_runs_are_not_judged():
    joy.check_denoising([0.85, 0.80, 0.75, 0.70], steps=4)
    joy.check_denoising([0.85] * 20 + [0.72], steps=21)
    joy.check_denoising([0.9], steps=1)  # 1〜3 歩は正常でも下がり切らない
    joy.check_denoising([], steps=4)


# ── cuDNN は VAE の呼び出しの間だけ切る ───────────────────────────────────

def test_cudnn_is_off_only_inside_the_block_and_restored_after_an_exception():
    cudnn = SimpleNamespace(enabled=True)
    with joy.cudnn_disabled(cudnn):
        assert cudnn.enabled is False
    assert cudnn.enabled is True
    with pytest.raises(RuntimeError):
        with joy.cudnn_disabled(cudnn):
            raise RuntimeError("boom")
    assert cudnn.enabled is True
    cudnn.enabled = False  # もともと切ってあれば、切ったままに戻す
    with joy.cudnn_disabled(cudnn):
        pass
    assert cudnn.enabled is False


def test_guard_vae_wraps_encode_and_decode_only():
    cudnn = SimpleNamespace(enabled=True)
    seen = []

    class Vae:
        def encode(self, x):
            seen.append(("encode", cudnn.enabled))
            return x

        def decode(self, x):
            seen.append(("decode", cudnn.enabled))
            raise ValueError("decode failed")

        def other(self):
            seen.append(("other", cudnn.enabled))

    vae = Vae()
    joy.guard_vae(vae, cudnn)
    assert vae.encode(3) == 3
    with pytest.raises(ValueError):
        vae.decode(1)
    vae.other()
    assert seen == [("encode", False), ("decode", False), ("other", True)]
    assert cudnn.enabled is True


# ── 載せ方 ────────────────────────────────────────────────────────────────

def test_bf16_streams_layers_and_int8_moves_whole_components(tmp_path: Path):
    assert DiffusersJoyImageEditPlusAdapter(tmp_path, device_mode="cpu_offload").offload_shape == "sequential"
    assert DiffusersJoyImageEditPlusAdapter(
        tmp_path, device_mode="cpu_offload", transformer_quantization="int8").offload_shape == "model"
    assert DiffusersJoyImageEditPlusAdapter(
        tmp_path, device_mode="cpu_offload", text_encoder_quantization="int8").offload_shape == "model"


def test_catalog_defaults_to_bf16_sequential_offload():
    import json
    root = Path(joy.__file__).resolve().parents[1]
    entry = {m["model_id"]: m for m in json.loads((root / "models.json").read_text())["models"]}[MODEL]
    options = entry["runtime_options"]
    assert options["device_mode"] == "cpu_offload"
    assert options["transformer_quantization"] == "none" and options["text_encoder_quantization"] == "none"
    assert entry["manual_only"] is True
    assert entry["measurements"]["measured_runtime_sec"] > 0 and entry["measurement_confidence"] == "measured"


# ── 専用 runtime ──────────────────────────────────────────────────────────

def test_requirements_are_fully_hash_pinned_and_keep_rocm_torch_separate():
    """目的: 供給網（全行 sha256）と、rocm-torch の diffusers==0.40.0 固定を上げないこと。"""
    path = sprite_runtime.JOYAI_REQUIREMENTS
    text = path.read_text(encoding="utf-8")
    logical = [ln for ln in re.sub(r"\\\n", " ", text).splitlines() if ln.strip() and not ln.lstrip().startswith(("#", "--find-links"))]
    assert len(logical) >= 50
    for line in logical:
        assert re.match(r"^[A-Za-z0-9_.-]+==[0-9][^ ]* ", line), line
        assert re.search(r"--hash=sha256:[0-9a-f]{64}", line), line
    names = {line.split("==")[0].lower() for line in logical}
    assert {"torch", "diffusers", "transformers", "optimum-quanto", "accelerate"} <= names
    assert "diffusers==0.43.0 " in " ".join(logical) and "+rocm7.2.1" in text
    rocm = (path.parents[1] / "rocm-torch" / "requirements.txt").read_text(encoding="utf-8")
    assert "diffusers==0.40.0" in rocm and "huggingface-hub==1.28.0" in rocm


def test_install_goes_through_one_function_for_screen_http_and_cli():
    import inspect
    assert "--require-hashes" in inspect.getsource(sprite_runtime._install_venv)
    assert "joyai-diffusers" in sprite_runtime.TOOLS
    hint = sprite_runtime.install_hint("joyai-diffusers")
    assert hint["cli"] == "./mf.sh env build joyai-diffusers" and hint["bytes"] > 0
    mf = (Path(__file__).resolve().parents[1] / "mf.sh").read_text(encoding="utf-8")
    assert "build_joyai_runtime" in mf and "joyai-diffusers" in mf
    assert sprite_runtime.runtime_for_model(MODEL) == "joyai-diffusers"
    assert sprite_runtime.runtime_for_model("black-forest-labs/FLUX.2-klein-4B") is None


def _manual_job():
    return {"operation": "image.edit", "intent": "smile", "model_policy": "manual", "model_id": MODEL,
            "inputs": [{"asset_id": "asset_" + "0" * 32}],
            "constraints": {"width": 1024, "height": 1024}, "output": {"format": "png", "count": 1}, "local_only": True}


def test_job_naming_joyai_answers_503_with_install_when_runtime_is_missing(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sprite_runtime, "JOYAI_ROOT", tmp_path / "none")
    client, _, _ = host_client(tmp_path)
    with client:
        reply = client.post("/api/v1/jobs", json=_manual_job())
        assert reply.status_code == 503
        detail = reply.json()["detail"]
        assert detail["code"] == "runtime_not_installed"
        assert detail["install"]["id"] == "joyai-diffusers" and detail["install"]["cli"].endswith("env build joyai-diffusers")
        assert client.get("/api/v1/jobs").json()["items"] == []  # job は作らない


def test_job_naming_joyai_passes_the_gate_when_runtime_is_ready(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sprite_runtime, "status_of", lambda tool: "ready")
    client, _, _ = host_client(tmp_path)
    with client:
        assert client.post("/api/v1/jobs", json=_manual_job()).status_code != 503


def test_joyai_worker_runs_in_its_own_python_and_waits_at_least_ten_minutes():
    from mediaforge import jobs
    from mediaforge.models.adapters import JOYAI_ADAPTER, JOYAI_MIN_TIMEOUT_SEC
    assert JOYAI_ADAPTER == "diffusers.joyimage-edit-plus" and JOYAI_MIN_TIMEOUT_SEC >= 600
    import inspect
    source = inspect.getsource(jobs.JobManager._execute_worker)
    assert "self.joyai_runtime_python" in source and "JOYAI_MIN_TIMEOUT_SEC" in source
