"""評価に合格しなくても、基盤があれば使える（取り込んだモデル・LoRA）。

目的: 評価前（experimental・未計測）の取り込みモデルを、指名（manual）では断らず、自動では
評価済みを優先しつつ評価済みが無いときに使うこと。healthy の意味は変えず、実測が無いときは
安全側の見積もり（cpu_offload・多め）で申告すること。
根拠: 評価は計測と品質の確認で、通るまで使えないと取り込んだものが何も作れなかった。
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mediaforge.host.resources import image_model_request
from mediaforge.models import ModelDescriptor, ModelState
from mediaforge.models.registry import UNEVALUATED_MIN_PEAK_BYTES, WeightFile
from mediaforge.routing import ModelRouteError, route

GIB = 1024**3


def model(identifier: str = "civitai/1@2", **overrides) -> ModelDescriptor:
    values = dict(
        model_id=identifier, family="custom", version="1", revision="a" * 40,
        weights_hash="sha256:" + "b" * 64, license="Apache-2.0", runtime_adapter="diffusers.sdxl",
        capabilities=("image.text_to_image",), hardware_backends=("rocm",),
        state=ModelState.EXPERIMENTAL, policy_rank={"auto": 1_000_000}, required_files=(),
        weights=(WeightFile(path="w.safetensors", size_bytes=10 * GIB, sha256="c" * 64),),
        installed=True, healthy=False, local_path=Path("/m/x"), measurement_confidence="low",
        domains=("general",),
    )
    values.update(overrides)
    return ModelDescriptor(**values)


def measured(identifier: str = "ship/ok", vram: int = 8 * GIB) -> ModelDescriptor:
    return model(
        identifier, family="shipped", state=ModelState.AVAILABLE, healthy=True,
        measurement_confidence="measured", policy_rank={"auto": 10},
        resident_vram_bytes=0, execution_peak_vram_bytes=vram, cold_load_peak_vram_bytes=vram,
        headroom_vram_bytes=GIB, measured_runtime_sec=5.0,
    )


def pick(models, **kw):
    return route(
        tuple(models), capability="image.text_to_image", policy=kw.pop("policy", "auto"),
        hardware_backend="rocm", free_vram_bytes=kw.pop("free", 2**62), **kw,
    )


def test_unevaluated_is_usable_but_not_healthy():
    item = model()
    assert item.usable_unevaluated and item.selectable
    assert item.healthy is False  # 貸し借り・VRAM の見積もりが読む healthy の意味は変えない


@pytest.mark.parametrize("change", [
    {"family": "shipped"},            # 出荷 manifest の experimental は対象にしない
    {"installed": False},
    {"local_path": None},
    {"runtime_adapter": "unsupported"},
    {"runtime_adapter": "native.wan2.2"},
    {"measurement_confidence": "measured"},
    {"state": ModelState.UNAVAILABLE},
])
def test_things_that_are_not_usable_before_evaluation(change):
    assert not model(**change).usable_unevaluated


def test_lora_adapter_is_usable_before_evaluation():
    assert model(runtime_adapter="lora.diffusers", capabilities=("image.lora",)).usable_unevaluated


def test_manual_choice_is_not_refused_before_evaluation():
    decision = pick([model()], policy="manual", model_id="civitai/1@2")
    assert decision.unevaluated and decision.model.model_id == "civitai/1@2"


def test_auto_prefers_evaluated_models():
    decision = pick([model(), measured()])
    assert decision.model.model_id == "ship/ok" and not decision.unevaluated


def test_auto_uses_an_unevaluated_model_when_nothing_is_evaluated():
    decision = pick([model()])
    assert decision.unevaluated and decision.model.model_id == "civitai/1@2"


def test_auto_never_uses_a_shipped_experimental_model():
    with pytest.raises(ModelRouteError):
        pick([model(family="shipped")])


def test_auto_respects_manual_only():
    with pytest.raises(ModelRouteError):
        pick([model(manual_only=True)])


def test_the_routed_model_has_safe_estimates_and_offload():
    chosen = pick([model()]).model
    assert chosen.measured_vram_bytes is not None
    assert chosen.measured_vram_bytes >= UNEVALUATED_MIN_PEAK_BYTES + GIB
    assert chosen.measured_vram_bytes >= int(10 * GIB * 0.6)  # 重みの合計から多めに
    assert chosen.device_mode == "cpu_offload"
    assert chosen.measurement_confidence == "low"


def test_a_declared_device_mode_is_kept_and_measured_models_are_untouched():
    assert model(device_mode="direct_device_map").with_safe_estimates().device_mode == "direct_device_map"
    done = measured()
    assert done.with_safe_estimates() is done


def test_the_estimate_must_fit_the_free_vram():
    with pytest.raises(ModelRouteError):
        pick([model()], free=GIB)


def test_the_host_lease_request_can_be_built_for_an_unevaluated_model():
    request = image_model_request("job_1", pick([model()]).model)
    assert request["vram"]["confidence"] == "low"
    assert request["vram"]["execution_peak_bytes"] >= UNEVALUATED_MIN_PEAK_BYTES


def test_without_estimates_the_lease_request_still_refuses():
    with pytest.raises(ValueError):
        image_model_request("job_1", model())


def test_a_measured_import_is_ordinary(tmp_path):
    assert not replace(model(), state=ModelState.AVAILABLE, healthy=True,
                       measurement_confidence="measured").usable_unevaluated
