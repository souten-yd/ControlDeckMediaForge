"""画面の「モデルを探す」が使う backend の口（追加分）。

目的: 検索のカードに要る項目（生成画像の商用利用・成人向けの印・作例・土台の絞り込み）が
配布元の応答から正しく読めること、貼られた URL・番号が取り込みの入口になること、
単体表示（HTTP）でも探す・確かめる・一覧・外すができること。
根拠: ネットへは出ない（httpx の模擬）。実際の配布元・実モデルでは試験していない。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import fake_settings
from mediaforge.app import create_app
from mediaforge.civitai import CivitaiSource, commercial_use_of
from mediaforge.custom_models import CustomModelCatalog, CustomModelError, license_commercial_use
from test_civitai_source import version_document


def model_document(**overrides) -> dict:
    document = {
        "id": 4384, "name": "DreamShaper", "type": "Checkpoint", "nsfw": False,
        "allowCommercialUse": ["Image", "RentCivit"],
        "creator": {"username": "Lykon"}, "stats": {"downloadCount": 10, "thumbsUpCount": 2},
        "tags": ["anime"],
        "modelVersions": [version_document(images=[
            {"url": "https://image.civitai.com/a/1.jpeg", "nsfwLevel": 1, "type": "image"},
            {"url": "https://image.civitai.com/a/2.jpeg", "nsfwLevel": 4, "type": "image"},
            {"url": "https://image.civitai.com/a/3.mp4", "nsfwLevel": 1, "type": "video"},
            {"url": "https://elsewhere.example/a/4.jpeg", "nsfwLevel": 1, "type": "image"},
            {"url": "http://image.civitai.com/a/5.jpeg", "nsfwLevel": 1, "type": "image"},
        ])],
    }
    document.update(overrides)
    return document


@pytest.mark.parametrize("value,expected", [
    (["Image", "Sell"], "allowed"), ("Image", "allowed"), (["Sell", "Rent"], "not_allowed"),
    ("None", "not_allowed"), ([], "not_allowed"), (None, "check"), (7, "check"),
])
def test_commercial_use_is_about_generated_images_only(value, expected):
    assert commercial_use_of(value) == expected


@pytest.mark.parametrize("name,expected", [
    ("apache-2.0", "allowed"), ("openrail++", "allowed"), ("cc-by-nc-4.0", "not_allowed"),
    ("flux-1-dev-non-commercial-license", "not_allowed"), ("other", "check"), ("unknown", "check"),
    ("", "check"),
])
def test_hugging_face_license_names_are_not_guessed(name, expected):
    assert license_commercial_use(name) == expected


def test_search_rows_carry_what_the_card_shows_and_the_filters_reach_the_site():
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"items": [
            model_document(),
            model_document(id=5, name="Mature", nsfw=True, allowCommercialUse="None"),
            model_document(id=6, name="Silent", allowCommercialUse=None),
        ]})

    source = CivitaiSource(transport=httpx.MockTransport(handler))
    rows = asyncio.run(source.search("x", model_type="lora", base_model="Pony", include_mature=True))

    assert seen["nsfw"] == "true" and seen["baseModels"] == "Pony" and seen["types"] == "LORA"
    first, mature, silent = rows
    assert first["commercial_use"] == "allowed" and first["nsfw"] is False
    # 作例は全年齢の印の静止画で、Civitai の https だけ。
    assert first["preview_images"] == ["https://image.civitai.com/a/1.jpeg"]
    assert first["page_url"] == "https://civitai.com/models/4384"
    assert mature["nsfw"] is True and mature["commercial_use"] == "not_allowed"
    assert silent["commercial_use"] == "check"
    # 既定では成人向けを配布元に返させない。
    asyncio.run(source.search("x"))
    assert seen["nsfw"] == "false"


def locate_catalog(tmp_path: Path, calls: list[str]) -> CustomModelCatalog:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v1/models/123":
            return httpx.Response(200, json=model_document(id=123))
        if request.url.path == "/api/v1/model-versions/456":
            return httpx.Response(200, json=version_document(id=456, modelId=123))
        return httpx.Response(404, json={})

    return CustomModelCatalog(tmp_path / "c.json", transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("text,expected,network", [
    ("https://civitai.com/models/123/dream-shaper?modelVersionId=456",
     ("civitai", "civitai/123@456", "456"), False),
    ("civitai.com/models/123", ("civitai", "civitai/123", "main"), False),
    ("https://civitai.com/api/download/models/456", ("civitai", "civitai/123@456", "456"), True),
    ("https://civitai.com/model-versions/456", ("civitai", "civitai/123@456", "456"), True),
    ("123", ("civitai", "civitai/123", "main"), True),
    ("456", ("civitai", "civitai/123@456", "456"), True),
    ("civitai/123", ("civitai", "civitai/123", "main"), False),
    ("civitai/123@456", ("civitai", "civitai/123@456", "456"), False),
    ("  https://huggingface.co/stabilityai/sdxl-turbo  ",
     ("huggingface", "stabilityai/sdxl-turbo", "main"), False),
    ("https://huggingface.co/stabilityai/sdxl-turbo/tree/fp16",
     ("huggingface", "stabilityai/sdxl-turbo", "fp16"), False),
    ("stabilityai/sdxl-turbo", ("huggingface", "stabilityai/sdxl-turbo", "main"), False),
])
def test_a_pasted_url_or_number_becomes_an_import_target(tmp_path: Path, text, expected, network):
    calls: list[str] = []
    found = asyncio.run(locate_catalog(tmp_path, calls).locate(text))
    assert (found["source"], found["repo_id"], found["revision"]) == expected
    assert bool(calls) is network


@pytest.mark.parametrize("text,code", [
    ("", "custom_model_locator_invalid"), ("hello world", "custom_model_locator_invalid"),
    ("https://example.com/models/123", "custom_model_locator_unsupported"),
    ("https://civitai.com/user/someone", "custom_model_locator_invalid"),
    ("ftp://civitai.com/models/123", "custom_model_locator_invalid"),
    ("https://huggingface.co/onlyone", "custom_model_locator_invalid"),
    ("999", "custom_model_not_found"),
])
def test_what_cannot_be_read_is_refused_with_a_reason(tmp_path: Path, text, code):
    with pytest.raises(CustomModelError) as caught:
        asyncio.run(locate_catalog(tmp_path, []).locate(text))
    assert caught.value.code == code


def test_a_resolution_says_its_name_commercial_use_family_and_trigger_words(tmp_path: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=model_document(
            type="LORA", allowCommercialUse=["Sell"],
            modelVersions=[version_document(baseModel="Pony", trainedWords=["trig, second"])],
        ))

    catalog = CustomModelCatalog(tmp_path / "c.json", transport=httpx.MockTransport(handler))
    document = asyncio.run(catalog.resolve_source("civitai", "civitai/4384", "main")).document()

    assert document["display_name"] == "DreamShaper" and document["source"] == "civitai"
    assert document["commercial_use"] == "not_allowed" and document["asset_kind"] == "lora"
    assert document["base_model"] == "Pony" and document["trigger_words"] == ["trig", "second"]


def test_standalone_http_can_locate_list_and_refuses_unknown_actions(tmp_path: Path, monkeypatch):
    """単体表示（ControlDeck を通さない）でも同じ口が使える。配布元へは出ない入力だけを通す。"""
    app = create_app(fake_settings(tmp_path, worker_timeout_sec=3))
    with TestClient(app) as client:
        located = client.post("/workspace-api/models/custom/locate",
                              json={"text": "https://civitai.com/models/77?modelVersionId=88"})
        refused = client.post("/workspace-api/models/custom/locate", json={"text": "not a model"})
        path = client.post("/workspace-api/models/custom/resolve", json={"repo_id": "/etc/passwd"})
        unknown = client.post("/workspace-api/models/custom/explode", json={})
        missing = client.post("/workspace-api/models/custom/remove", json={"model_id": "civitai/1"})
        listed = client.get("/workspace-api/models/custom")

    assert located.json() == {"source": "civitai", "repo_id": "civitai/77@88", "revision": "88"}
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "custom_model_locator_invalid"
    assert path.status_code == 422 and path.json()["detail"]["code"] == "unscoped_host_path"
    assert unknown.status_code == 422 and unknown.json()["detail"]["code"] == "invalid_model_action"
    assert missing.status_code == 422 and missing.json()["detail"]["code"] == "custom_model_not_added"
    assert listed.status_code == 200 and listed.json()["items"] == []


def test_the_library_lists_what_was_added_with_its_kind_and_state(tmp_path: Path):
    """取り込んだ LoRA は、落とす前は not_installed。種類・系統・起動語・強さの既定が出る。"""
    settings = fake_settings(tmp_path, worker_timeout_sec=3)
    app = create_app(settings)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=version_document(
            id=9001, baseModel="Pony", model={"type": "LORA", "name": "Inky"}, trainedWords=["inky"],
        ))

    catalog = CustomModelCatalog(settings.data_dir / "custom-models.json", transport=httpx.MockTransport(handler))
    resolution = asyncio.run(catalog.resolve_source("civitai", "civitai/55", "9001"))
    catalog.add(resolution, display_name="Inky", license_acceptance=resolution.license)
    with TestClient(app) as client:
        items = client.get("/workspace-api/models/custom").json()["items"]
        removed = client.post("/workspace-api/models/custom/remove", json={"model_id": "civitai/55@9001"})
        after = client.get("/workspace-api/models/custom").json()["items"]

    assert len(items) == 1
    item = items[0]
    assert item["model_id"] == "civitai/55@9001" and item["kind"] == "lora" and item["display_name"] == "Inky"
    assert item["base_model"] == "Pony" and item["trigger_words"] == ["inky"]
    assert item["usable"] == "not_installed" and item["installed"] is False
    assert item["default_weight"] == 1.0 and item["fits"] == [] and item["source"] == "civitai"
    assert removed.json() == {"removed": True} and after == []


@pytest.mark.parametrize("gated", [True, False])
def test_accepting_a_gated_repository_starts_its_download(tmp_path: Path, gated: bool):
    """配布元が gated と言う repository でも、条件を承諾して取り込めば取得が始まる。

    以前は、承諾を確かめた直後の install が承諾の符号なしで呼ばれ、model_gated で止まっていた
    （entry だけが残り、鍵を入れても始まらなかった）。gated でないものは従来どおり始まる。
    """
    from test_host_execution import host_client
    from test_workspace_transport import call

    payload = {
        "sha": "9" * 40,
        "gated": "manual" if gated else False,
        "library_name": "diffusers",
        "pipeline_tag": "text-to-image",
        "cardData": {"license": "openrail++"},
        "siblings": [
            {"rfilename": "model_index.json", "size": 100},
            {
                "rfilename": "unet/diffusion_pytorch_model.safetensors",
                "size": 1_000,
                "lfs": {"sha256": "e" * 64, "size": 1_000},
            },
        ],
    }
    root = Path(__file__).parents[1]
    client, headers, _state = host_client(
        tmp_path,
        token="valid-user",
        model_download_transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        model_catalog_manifest=root / "worker_packs/image/catalog.json",
        model_store_root=tmp_path / "model-store",
    )
    with client, client.websocket_connect("/ws", headers=headers) as socket:
        resolved = call(socket, "models.custom.resolve", {"repo_id": "owner/gated", "revision": "main"})
        refused = call(socket, "models.custom.add", {
            "repo_id": "owner/gated", "revision": "main", "display_name": "G", "license_acceptance": "mit",
        })
        added = call(socket, "models.custom.add", {
            "repo_id": "owner/gated", "revision": "main", "display_name": "G", "license_acceptance": "openrail++",
        })
        listed = call(socket, "models.custom.list")

    assert resolved["ok"] is True and resolved["result"]["gated"] is gated
    # 承諾していないものは、gated かどうかに関わらず始まらない。
    assert refused["ok"] is False and refused["error"]["code"] == "custom_model_license_not_accepted"
    assert added["ok"] is True, added
    operations = added["result"]["operations"]
    assert [item["action"] for item in operations] == ["install"] and operations[0]["model_id"] == "owner/gated"
    item = listed["result"]["items"][0]
    # 取り込み直し（鍵を入れたあとの再開）に要る符号が一覧に出る。gated でなければ要らない。
    assert (item["license_acceptance_id"] is not None) is gated
