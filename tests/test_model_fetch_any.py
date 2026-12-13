"""どのモデル・LoRA でも取れる（鍵・系統・種類・LoRA の当て方・Z-Image の既定）。

目的: Civitai / Hugging Face の許可が要る配布物を鍵で取れること、知らない系統でも
拒否せず保存して「土台がまだありません」と状態で言うこと、Z-Image・FLUX.2 Klein に
LoRA を当てられること、Z-Image を bf16・CFG なしで回すこと。
根拠: ネットへは出ない（httpx の模擬）。実モデルでの生成は試験していない。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import fake_settings
from mediaforge.app import create_app
from mediaforge.credentials import CredentialError, CredentialStore, token_for
from mediaforge.custom_models import UNSUPPORTED_ADAPTER, CustomModelCatalog
from mediaforge.models import ModelRegistry
from test_civitai_source import version_document
from test_host_execution import host_client
from test_workspace_transport import call

SECRET = "sk-test-SECRETVALUE-0123456789"


# ── 鍵 ──────────────────────────────────────────────────────────────────────


def test_a_saved_key_is_a_private_file_and_status_never_carries_the_value(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CIVITAI_TOKEN", raising=False)
    store = CredentialStore(tmp_path / "secrets")

    assert store.status()["civitai"] == {"configured": False}
    store.set("civitai", SECRET)

    assert store.status()["civitai"] == {"configured": True}
    assert SECRET not in json.dumps(store.status())
    file = tmp_path / "secrets" / "civitai_token"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "secrets").stat().st_mode) == 0o700
    store.delete("civitai")
    assert store.status()["civitai"] == {"configured": False}


def test_the_environment_key_wins_over_the_saved_one(tmp_path: Path, monkeypatch):
    store = CredentialStore(tmp_path / "secrets")
    store.set("huggingface", SECRET)
    monkeypatch.setenv("HF_TOKEN", "env-token-ABCDEFGH")

    assert store.get("huggingface") == "env-token-ABCDEFGH"
    monkeypatch.delenv("HF_TOKEN")
    assert store.get("huggingface") == SECRET
    # store が無い構成でも env は効く。
    monkeypatch.setenv("CIVITAI_TOKEN", "env-civitai-ABCDEFGH")
    assert token_for(None, "civitai") == "env-civitai-ABCDEFGH"


@pytest.mark.parametrize("bad", ["", "short", "has space in it", "line\nbreak-12345678", "x" * 600, 12345, None])
def test_an_invalid_key_is_refused_without_echoing_it(tmp_path: Path, bad):
    store = CredentialStore(tmp_path / "secrets")
    with pytest.raises(CredentialError) as failure:
        store.set("civitai", bad)
    assert failure.value.code == "credential_value_invalid"
    assert str(bad) not in str(failure.value) or bad in ("", None)
    assert not (tmp_path / "secrets" / "civitai_token").exists()


def test_an_unknown_key_name_cannot_make_a_file(tmp_path: Path):
    store = CredentialStore(tmp_path / "secrets")
    with pytest.raises(CredentialError):
        store.set("../../etc/passwd", SECRET)
    assert not (tmp_path / "secrets").exists() or not list((tmp_path / "secrets").iterdir())


def test_http_credentials_never_return_the_value(tmp_path: Path, monkeypatch, caplog):
    monkeypatch.delenv("CIVITAI_TOKEN", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    app = create_app(fake_settings(tmp_path, worker_timeout_sec=3))
    caplog.set_level(logging.DEBUG)
    with TestClient(app) as client:
        before = client.get("/workspace-api/credentials")
        saved = client.put("/workspace-api/credentials/civitai", json={"token": SECRET})
        listed = client.get("/workspace-api/credentials")
        rejected = client.put("/workspace-api/credentials/civitai", json={"token": "bad value " + SECRET})
        unknown = client.put("/workspace-api/credentials/other", json={"token": SECRET})
        removed = client.delete("/workspace-api/credentials/civitai")

    assert before.json() == {"credentials": {
        "civitai": {"configured": False}, "huggingface": {"configured": False}}}
    assert saved.json()["credentials"]["civitai"] == {"configured": True}
    assert listed.json()["credentials"]["civitai"] == {"configured": True}
    assert rejected.status_code == 422 and unknown.status_code == 422
    assert removed.json()["credentials"]["civitai"] == {"configured": False}
    for response in (before, saved, listed, rejected, unknown, removed):
        assert SECRET not in response.text
    assert SECRET not in caplog.text
    # 保存先は data dir の専用ファイル。DB・preferences には入らない。
    data = tmp_path / "data"
    for path in data.rglob("*"):
        if path.is_file() and path.parent.name != "secrets":
            assert SECRET.encode() not in path.read_bytes(), path


def test_rpc_credentials_never_return_the_value(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CIVITAI_TOKEN", raising=False)
    client, headers, _state = host_client(tmp_path, token="valid-user")
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        saved = call(socket, "credentials.set", {"name": "huggingface", "token": SECRET})
        status = call(socket, "credentials.get")
        bad = call(socket, "credentials.set", {"name": "huggingface", "token": "no way " + SECRET})
        removed = call(socket, "credentials.delete", {"name": "huggingface"})

    assert saved["ok"] is True and saved["result"]["credentials"]["huggingface"] == {"configured": True}
    assert status["result"]["credentials"]["huggingface"] == {"configured": True}
    assert bad["ok"] is False and bad["error"]["code"] == "credential_value_invalid"
    assert removed["result"]["credentials"]["huggingface"] == {"configured": False}
    for message in (saved, status, bad, removed):
        assert SECRET not in json.dumps(message)


def test_credentials_rpc_rejects_host_path_strings(tmp_path: Path):
    client, headers, _state = host_client(tmp_path, token="valid-user")
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        socket.send_json({"id": "p", "method": "credentials.get", "params": {"hint": "/etc/passwd"}})
        message = socket.receive_json()
    assert message["ok"] is False and message["error"]["code"] == "unscoped_host_path"


def test_each_key_goes_only_to_its_own_source(tmp_path: Path, monkeypatch):
    from mediaforge.model_manager import ModelOperationManager
    from mediaforge.models import ModelSource

    monkeypatch.delenv("CIVITAI_TOKEN", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    store = CredentialStore(tmp_path / "secrets")
    store.set("civitai", "civitai-key-AAAAAAAA")
    store.set("huggingface", "hf-key-BBBBBBBB")
    build = ModelOperationManager.__new__(ModelOperationManager)
    build.credentials = store

    civitai = json.dumps(build._download_headers(ModelSource("civitai", "civitai/1", "2")))
    hugging = json.dumps(build._download_headers(ModelSource("huggingface", "o/m", "a" * 40)))

    assert "civitai-key-AAAAAAAA" in civitai and "hf-key-BBBBBBBB" not in civitai
    assert "hf-key-BBBBBBBB" in hugging and "civitai-key-AAAAAAAA" not in hugging


def test_the_source_apis_carry_only_their_own_key(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CIVITAI_TOKEN", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    store = CredentialStore(tmp_path / "secrets")
    store.set("civitai", "civitai-key-AAAAAAAA")
    store.set("huggingface", "hf-key-BBBBBBBB")
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization", "")))
        if "civitai" in request.url.host:
            return httpx.Response(200, json=version_document())
        return httpx.Response(404, json={})

    catalog = CustomModelCatalog(
        tmp_path / "custom.json", origin="https://huggingface.co",
        transport=httpx.MockTransport(handler), credentials=store,
    )
    asyncio.run(catalog.resolve_source("civitai", "civitai/4384", "128713"))
    with pytest.raises(Exception):
        asyncio.run(catalog.resolve_source("huggingface", "owner/gated-model", "main"))

    by_host = {host: auth for host, auth in seen}
    assert by_host["civitai.com"] == "Bearer civitai-key-AAAAAAAA"
    assert by_host["huggingface.co"] == "Bearer hf-key-BBBBBBBB"


# ── 系統の表 ────────────────────────────────────────────────────────────────

FAMILIES = {
    "SD 1.5": "sd15", "SD 1.5 Hyper": "sd15", "SD 1.4": "sd15", "SD 2.1": "sd21",
    "SDXL 1.0": "sdxl", "SDXL Turbo": "sdxl", "Pony": "pony", "Illustrious": "illustrious",
    "NoobAI": "noobai", "SD 3": "sd3", "SD 3.5 Large": "sd35", "Anima": "anima",
    "ZImageTurbo": "zimage", "ZImageBase": "zimage", "Z-Image": "zimage",
    "Flux.2 Klein 4B": "flux2klein4b", "Flux.2 Klein 9B": "flux2klein9b",
    "Flux.2 Klein 9B-base": "flux2klein9b", "Flux.2 Klein": "flux2klein", "Flux.2 D": "flux2",
    "Flux.1 D": "flux1d", "Flux.1 S": "flux1s", "Flux.1 Dev": "flux1d",
    "Flux.1 Schnell": "flux1s", "Flux.1 Krea": "flux1krea", "Flux.1 Kontext": "flux1kontext",
    "Qwen": "qwenimage", "Qwen-Image": "qwenimage", "Qwen Image Edit": "qwenimageedit",
    "HunyuanImage-2.1": "hunyuanimage", "Hunyuan Video": "hunyuanvideo", "Hunyuan 1": "hunyuandit",
    "Pony V7": "auraflow", "Chroma": "chroma", "Lumina": "lumina", "Kolors": "kolors",
    "PixArt a": "pixart", "HiDream": "hidream", "Wan Video 14B": "wan", "LTXV": "ltxv",
    "": "", "なんだこれ": "", "Other": "",
}


@pytest.mark.parametrize(("declared", "family"), FAMILIES.items())
def test_the_family_table_covers_the_sites_spellings(declared: str, family: str):
    from mediaforge.models.generation_defaults import normalize_base_model
    from worker_packs.image.adapters.diffusers_single_file import normalize_base_model as worker_side

    assert normalize_base_model(declared) == family
    assert worker_side(declared) == family


def test_the_two_family_tables_are_identical():
    from mediaforge.models.generation_defaults import _FAMILY_PREFIXES
    from worker_packs.image.adapters.diffusers_single_file import FAMILY_PREFIXES

    assert tuple(_FAMILY_PREFIXES) == tuple(FAMILY_PREFIXES)


def test_klein_sizes_are_not_interchangeable_but_z_image_variants_are():
    from mediaforge.models.generation_defaults import LORA_BASE_FAMILIES, TWO_LORA_FAMILIES

    assert {"flux2klein4b", "flux2klein9b", "zimage"} <= LORA_BASE_FAMILIES
    assert TWO_LORA_FAMILIES == {"zimage", "flux2klein4b", "flux2klein9b"}
    assert "flux1d" not in LORA_BASE_FAMILIES and "qwenimage" not in LORA_BASE_FAMILIES


# ── 未対応の系統でも取れる ──────────────────────────────────────────────────


def civitai_catalog(tmp_path: Path, *, base: str, kind: str, version_id: int = 9001) -> CustomModelCatalog:
    def handler(_request: httpx.Request) -> httpx.Response:
        document = version_document(
            id=version_id, baseModel=base, model={"type": kind},
            trainedWords=["trig"] if kind == "LORA" else [],
        )
        return httpx.Response(200, json=document)

    return CustomModelCatalog(tmp_path / "custom.json", transport=httpx.MockTransport(handler))


def add_and_load(tmp_path: Path, catalog: CustomModelCatalog, resolution):
    catalog.add(resolution, display_name="x", license_acceptance=resolution.license)
    extra_models, extra_catalog = catalog.manifests()
    root = Path(__file__).parents[1]
    return {item.model_id: item for item in ModelRegistry.load(
        root / "worker_packs/image/models.json",
        catalog_manifest=root / "worker_packs/image/catalog.json",
        hf_home=tmp_path / "hf", model_store_root=tmp_path / "models",
        extra_models=extra_models, extra_catalog=extra_catalog,
    ).all()}


@pytest.mark.parametrize("base", ["Flux.1 D", "Qwen Image", "HunyuanImage-2.1", "Wan Video 14B", "Something New"])
def test_a_checkpoint_of_a_family_without_a_base_is_saved_and_says_so(tmp_path: Path, base: str):
    catalog = civitai_catalog(tmp_path, base=base, kind="Checkpoint")
    resolution = asyncio.run(catalog.resolve_source("civitai", "civitai/77", "9001"))

    assert resolution.runtime_adapter == UNSUPPORTED_ADAPTER
    assert resolution.usable_for_generation is False
    assert resolution.base_available is False
    assert resolution.document()["base_available"] is False
    assert base in " ".join(resolution.warnings) and "土台がまだありません" in " ".join(resolution.warnings)
    found = add_and_load(tmp_path, catalog, resolution)["civitai/77@9001"]
    assert found.asset_kind == "model" and found.base_model == base
    assert not found.healthy  # 実験扱いで、生成の候補にならない


@pytest.mark.parametrize("base", ["Flux.1 D", "Qwen Image Edit", "HunyuanImage-2.1", "Something New"])
def test_a_lora_of_a_family_without_a_base_is_saved_and_says_so(tmp_path: Path, base: str):
    catalog = civitai_catalog(tmp_path, base=base, kind="LORA")
    resolution = asyncio.run(catalog.resolve_source("civitai", "civitai/78", "9001"))

    assert resolution.asset_kind == "lora" and resolution.base_available is False
    assert f"この LoRA を載せる土台がまだありません（{base}）" in " ".join(resolution.warnings)
    found = add_and_load(tmp_path, catalog, resolution)["civitai/78@9001"]
    assert found.is_lora and found.asset_kind == "lora"
    report = asyncio.run(catalog.lora_base_requirement(base, {"sdxl"}))
    assert report["satisfied"] is False and report["no_base_yet"] is True
    assert report["candidate"] is None  # 動かせない checkpoint を「必要な土台」として勧めない
    assert "土台がまだありません" in report["message"]


@pytest.mark.parametrize("base", ["ZImageTurbo", "Flux.2 Klein 4B", "Flux.2 Klein 9B"])
def test_a_lora_for_z_image_or_klein_has_a_base_but_it_comes_from_hugging_face(tmp_path: Path, base: str):
    catalog = civitai_catalog(tmp_path, base=base, kind="LORA")
    resolution = asyncio.run(catalog.resolve_source("civitai", "civitai/79", "9001"))
    assert resolution.base_available is True

    from mediaforge.models.generation_defaults import normalize_base_model
    family = normalize_base_model(base)
    missing = asyncio.run(catalog.lora_base_requirement(base, {"sdxl"}))
    present = asyncio.run(catalog.lora_base_requirement(base, {family}))
    assert missing["manual_base"] is True and missing["candidate"] is None
    assert present["satisfied"] is True


@pytest.mark.parametrize(("civitai_type", "kind", "capability"), [
    ("VAE", "vae", "image.vae"),
    ("TextualInversion", "embedding", "image.embedding"),
    ("Hypernetwork", "other", "asset.other"),
])
def test_vae_embedding_and_other_kinds_are_kept_apart(tmp_path: Path, civitai_type, kind, capability):
    catalog = civitai_catalog(tmp_path, base="SDXL 1.0", kind=civitai_type)
    resolution = asyncio.run(catalog.resolve_source("civitai", "civitai/80", "9001"))

    assert resolution.asset_kind == kind
    assert resolution.capabilities == (capability,)
    found = add_and_load(tmp_path, catalog, resolution)["civitai/80@9001"]
    assert found.asset_kind == kind
    assert not found.is_lora and "image.text_to_image" not in found.capabilities


def test_a_checkpoint_of_a_known_family_still_runs_through_single_file(tmp_path: Path):
    catalog = civitai_catalog(tmp_path, base="SDXL 1.0", kind="Checkpoint")
    resolution = asyncio.run(catalog.resolve_source("civitai", "civitai/81", "9001"))

    assert resolution.runtime_adapter == "diffusers.sdxl-single-file"
    assert resolution.base_available is True and resolution.asset_kind == "checkpoint"


def test_search_accepts_every_kind(tmp_path: Path):
    from mediaforge.civitai import MODEL_TYPES

    assert set(MODEL_TYPES) == {"checkpoint", "lora", "vae", "embedding"}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["types"])
        return httpx.Response(200, json={"items": []})

    catalog = CustomModelCatalog(tmp_path / "c.json", transport=httpx.MockTransport(handler))
    for kind in MODEL_TYPES:
        asyncio.run(catalog.search_source("civitai", "x", model_type=kind))
    assert seen == ["Checkpoint", "LORA", "VAE", "TextualInversion"]


# ── LoRA の当て方 ───────────────────────────────────────────────────────────


class FakePipeline:
    def __init__(self):
        self.calls: list[tuple] = []

    def lora_state_dict(self, path, **_options):
        self.calls.append(("state", path))
        return {"transformer.x.lora_A.weight": 1}

    def load_lora_weights(self, state, adapter_name=None):
        self.calls.append(("load", adapter_name))

    def set_adapters(self, names, adapter_weights=None):
        self.calls.append(("set", tuple(names), tuple(adapter_weights)))

    def unload_lora_weights(self):
        self.calls.append(("unload",))


def z_image_adapter(tmp_path: Path, **options):
    from worker_packs.image.adapters.diffusers_sd import DiffusersStableDiffusionAdapter

    root = tmp_path / "z"
    root.mkdir(parents=True, exist_ok=True)
    (root / "model_index.json").write_text('{"_class_name": "ZImagePipeline"}', encoding="utf-8")
    adapter = DiffusersStableDiffusionAdapter(root, base_model="Z-Image", **options)
    adapter.pipeline = FakePipeline()
    return adapter


def klein_adapter(tmp_path: Path, base="Flux.2 Klein 4B", **options):
    from worker_packs.image.adapters.diffusers_flux2 import DiffusersFlux2KleinAdapter

    root = tmp_path / "k"
    root.mkdir(exist_ok=True)
    adapter = DiffusersFlux2KleinAdapter(root, base_model=base, **options)
    adapter.pipeline = FakePipeline()
    return adapter


def lora(id_: str, base: str, weight: float = 0.8) -> dict:
    return {"id": id_, "path": f"/tmp/{id_}.safetensors", "weight": weight, "base_model": base}


@pytest.mark.parametrize("make", ["z", "klein"])
def test_loras_are_laid_with_load_lora_weights_strength_and_two_at_most(tmp_path: Path, make):
    adapter = z_image_adapter(tmp_path) if make == "z" else klein_adapter(tmp_path)
    base = "ZImageTurbo" if make == "z" else "Flux.2 Klein 4B"

    adapter.apply_loras([lora("a", base, 0.5), lora("b", base, 1.25)])

    calls = adapter.pipeline.calls
    assert [c for c in calls if c[0] == "load"] == [("load", "lora0"), ("load", "lora1")]
    assert ("set", ("lora0", "lora1"), (0.5, 1.25)) in calls
    # 同じ組なら載せ直さない。違う組なら先に外す。
    adapter.pipeline.calls.clear()
    adapter.apply_loras([lora("a", base, 0.5), lora("b", base, 1.25)])
    assert adapter.pipeline.calls == []
    adapter.apply_loras([lora("a", base, 0.3)])
    assert adapter.pipeline.calls[0] == ("unload",)
    with pytest.raises(ValueError, match="2 本まで"):
        adapter.apply_loras([lora("a", base), lora("b", base), lora("c", base)])
    adapter.apply_loras([])
    assert adapter.pipeline.calls[-1] == ("unload",)


@pytest.mark.parametrize("make", ["z", "klein"])
def test_a_lora_of_another_family_is_refused_with_the_reason(tmp_path: Path, make):
    adapter = z_image_adapter(tmp_path) if make == "z" else klein_adapter(tmp_path)

    with pytest.raises(ValueError, match="には載せられません"):
        adapter.apply_loras([lora("x", "SDXL 1.0")])
    assert adapter.pipeline.calls == []  # 何も当てていない


def test_klein_4b_and_9b_are_different_families(tmp_path: Path):
    adapter = klein_adapter(tmp_path, base="Flux.2 Klein 4B")
    with pytest.raises(ValueError, match="には載せられません"):
        adapter.apply_loras([lora("x", "Flux.2 Klein 9B")])
    unknown = klein_adapter(tmp_path, base="")
    with pytest.raises(ValueError, match="系統が分からない"):
        unknown.apply_loras([lora("x", "Flux.2 Klein 4B")])
    undeclared = z_image_adapter(tmp_path)
    with pytest.raises(ValueError, match="系統が分からない"):
        undeclared.apply_loras([lora("x", "")])


def test_a_quantized_klein_transformer_does_not_take_a_lora(tmp_path: Path):
    adapter = klein_adapter(tmp_path, transformer_quantization="int8")
    with pytest.raises(ValueError, match="量子化"):
        adapter.apply_loras([lora("x", "Flux.2 Klein 4B")])


def test_a_pipeline_without_a_lora_door_is_refused_not_pretended(tmp_path: Path):
    adapter = z_image_adapter(tmp_path)
    adapter.pipeline = object()
    with pytest.raises(ValueError, match="LoRA を読み込めません"):
        adapter.apply_loras([lora("x", "Z-Image")])


def test_the_worker_requires_a_quantization_free_klein_only_when_a_lora_is_requested():
    from worker_packs.image.adapters.diffusers_flux2 import DiffusersFlux2KleinAdapter

    assert DiffusersFlux2KleinAdapter.LORA_NEEDS_UNQUANTIZED_TRANSFORMER is True


def test_core_names_the_families_that_take_only_two_loras():
    from mediaforge.jobs import TWO_LORA_FAMILIES

    assert TWO_LORA_FAMILIES == frozenset({"zimage", "flux2klein4b", "flux2klein9b"})


# ── Z-Image の既定 ──────────────────────────────────────────────────────────


def test_z_image_runs_in_bf16_without_cfg_by_default(tmp_path: Path):
    adapter = z_image_adapter(tmp_path)
    assert adapter.is_zimage
    assert adapter.resolved_dtype == "bf16"
    assert adapter.resolved_guidance == 0.0


def test_sdxl_keeps_fp16_and_guidance_seven(tmp_path: Path):
    from worker_packs.image.adapters.diffusers_sd import DiffusersStableDiffusionAdapter

    root = tmp_path / "sdxl"
    root.mkdir()
    (root / "model_index.json").write_text('{"_class_name": "StableDiffusionXLPipeline"}', encoding="utf-8")
    adapter = DiffusersStableDiffusionAdapter(root)
    assert (adapter.resolved_dtype, adapter.resolved_guidance) == ("fp16", 7.0)
    assert adapter.MAX_LORAS == 4


def test_declared_values_override_and_fp32_is_never_offered(tmp_path: Path):
    adapter = z_image_adapter(tmp_path, dtype="fp16", guidance_scale=1.5)
    assert (adapter.resolved_dtype, adapter.resolved_guidance) == ("fp16", 1.5)
    with pytest.raises(ValueError):
        z_image_adapter(tmp_path / "again", dtype="fp32")


def test_installed_z_image_gets_bf16_guidance_zero_and_nine_steps(tmp_path: Path):
    from mediaforge.models.registry import ModelRegistry

    root = tmp_path / "snap"
    root.mkdir()
    (root / "model_index.json").write_text('{"_class_name": "ZImagePipeline"}', encoding="utf-8")
    (root / "transformer").mkdir()
    (root / "transformer" / "config.json").write_text("{}", encoding="utf-8")
    (root / "vae").mkdir()
    (root / "vae" / "config.json").write_text(
        json.dumps({"sample_size": 1024, "block_out_channels": [1, 2, 3, 4]}), encoding="utf-8")
    descriptor = next(
        item for item in ModelRegistry.load(
            Path(__file__).parents[1] / "worker_packs/image/models.json",
            catalog_manifest=Path(__file__).parents[1] / "worker_packs/image/catalog.json",
            hf_home=tmp_path / "hf", model_store_root=tmp_path / "m",
        ).all()
    )
    from dataclasses import replace
    descriptor = replace(descriptor, runtime_adapter="diffusers.sdxl", base_model="",
                         default_steps=None, guidance_scale=None, dtype=None, supports_lora=False)

    observed = ModelRegistry._observed_defaults(descriptor, root)

    assert observed["dtype"] == "bf16"
    assert observed["guidance_scale"] == 0.0
    assert observed["default_steps"] == 9
    assert observed["base_model"] == "Z-Image"
    assert observed["supports_lora"] is True


def test_dtype_option_is_validated_by_the_registry():
    from mediaforge.models.registry import ModelRegistryError, _descriptor

    root = Path(__file__).parents[1]
    entry = json.loads((root / "worker_packs/image/models.json").read_text(encoding="utf-8"))["models"][0]
    entry["runtime_options"] = {**entry["runtime_options"], "dtype": "bf16"}
    assert _descriptor(entry).dtype == "bf16"
    entry["runtime_options"] = {**entry["runtime_options"], "dtype": "fp32"}
    with pytest.raises(ModelRegistryError):
        _descriptor(entry)


# ── worker の受け口 ─────────────────────────────────────────────────────────


def worker_payload(model: Path, output_dir: Path, options: dict, loras: list[dict] | None = None) -> dict:
    return {
        "model": {
            "id": "owner/model", "path": str(model), "version": "1",
            "weights_hash": "sha256:" + "a" * 64, "license": "Apache-2.0",
            "runtime_adapter": "diffusers.flux2-klein", "runtime_options": options,
        },
        "request": {
            "operation": "image.generate", "intent": "a robot",
            "constraints": {"width": 256, "height": 256, "steps": 4, "seed": 7},
            "output": {"format": "png", "count": 1},
        },
        "worker_output_dir": str(output_dir),
        "worker_inputs": {"loras": loras or []},
    }


def test_worker_reloads_klein_without_quantization_only_for_a_lora_and_passes_the_family(
    monkeypatch, tmp_path: Path
):
    from worker_packs.image import worker as image_worker
    from worker_packs.image.adapters import ImageGenerationResult

    model_root, work_root, lora_root = tmp_path / "models", tmp_path / "work", tmp_path / "loras"
    model = model_root / "model"
    output_dir = work_root / "job" / "outputs"
    model.mkdir(parents=True)
    output_dir.parent.mkdir(parents=True)
    lora_root.mkdir()
    (lora_root / "a.safetensors").write_bytes(b"x")
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    monkeypatch.setenv("MEDIA_FORGE_LORA_ROOTS", str(lora_root))
    built: list[dict] = []
    applied: list[list[dict]] = []

    class Adapter:
        LORA_NEEDS_UNQUANTIZED_TRANSFORMER = True

        def __init__(self, _path, **options):
            built.append(options)
            self.load_sec = 0.1
            self.last_generation_sec = 0.1
            self.placement = {}
            self._applied_loras: list = []

        def load(self):
            pass

        def apply_loras(self, requested):
            applied.append(requested)
            self._applied_loras = [(item["id"], item["weight"]) for item in requested]

        def generate(self, request):
            request.output_path.write_bytes(b"png")
            return ImageGenerationResult(request.output_path, request.seed)

    monkeypatch.setattr(image_worker, "DiffusersFlux2KleinAdapter", Adapter)
    monkeypatch.setattr(image_worker.importlib.metadata, "version", lambda _name: "test-runtime")
    options = {"transformer_quantization": "int8", "base_model": "Flux.2 Klein 4B"}
    worker = image_worker.ImageWorker()

    worker.handle(worker_payload(model, output_dir, options))
    worker.handle(worker_payload(model, output_dir, options, [{
        "id": "civitai/1", "path": str(lora_root / "a.safetensors"), "weight": 0.7,
        "base_model": "Flux.2 Klein 4B"}]))

    assert built[0]["transformer_quantization"] == "int8"
    assert built[1]["transformer_quantization"] == "none"
    assert built[1]["base_model"] == "Flux.2 Klein 4B"
    assert applied[0][0]["base_model"] == "Flux.2 Klein 4B" and applied[0][0]["weight"] == 0.7


def test_worker_refuses_fp32(monkeypatch, tmp_path: Path):
    from worker_packs.image import worker as image_worker

    model_root, work_root = tmp_path / "models", tmp_path / "work"
    model = model_root / "model"
    model.mkdir(parents=True)
    (work_root / "job").mkdir(parents=True)
    monkeypatch.setenv("MEDIA_FORGE_MODEL_ROOT", str(model_root))
    monkeypatch.setenv("MEDIA_FORGE_WORK_ROOT", str(work_root))
    with pytest.raises(ValueError, match="runtime options"):
        image_worker.ImageWorker().handle(
            worker_payload(model, work_root / "job" / "outputs", {"dtype": "fp32"}))


def test_jobs_send_dtype_and_family_to_adapters_that_take_them():
    from mediaforge.models.adapters import BASE_MODEL_ADAPTERS

    assert BASE_MODEL_ADAPTERS == frozenset(
        {"diffusers.sdxl", "diffusers.sdxl-single-file", "diffusers.flux2-klein"})
