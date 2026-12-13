"""`./mf.sh models import`（取り込みの CLI）。Civitai は httpx.MockTransport で模す（実通信はしない）。

目的: dry-run が何も書かないこと・--accept-license で一覧登録と取得まで通ること・鍵の値が出力に
出ないこと・参照の形の解釈・1 件の失敗が残りを止めないこと。
根拠: 手順は画面の RPC（resolve → add_bundle → install）と同じ部品を通す。別実装を持たない。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from mediaforge.models_import_cli import RefError, main, parse_ref

WEIGHT = b"w" * 2048
DIGEST = hashlib.sha256(WEIGHT).hexdigest()
SECRET = "civitai-secret-value-0123456789"


def version(version_id: int, *, base: str = "SD 1.5") -> dict:
    return {
        "id": version_id, "name": "v1", "baseModel": base, "trainedWords": ["tok"],
        "files": [{
            "name": "m.safetensors", "type": "Model", "sizeKB": len(WEIGHT) / 1024,
            "metadata": {"format": "SafeTensor"}, "hashes": {"SHA256": DIGEST.upper()},
            "downloadUrl": f"https://civitai.com/api/download/models/{version_id}",
        }],
    }


class Site:
    """models: {model_id: (type, version_id, base)}"""

    def __init__(self, models: dict[int, tuple[str, int, str]]):
        self.models = models
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.startswith("/api/download/models/"):
            return httpx.Response(200, content=WEIGHT, request=request)
        if path == "/api/v1/models":
            return httpx.Response(200, json={"items": []})
        if path.startswith("/api/v1/model-versions/"):
            wanted = int(path.rsplit("/", 1)[1])
            for kind, vid, base in self.models.values():
                if vid == wanted:
                    return httpx.Response(200, json={**version(vid, base=base), "model": {"type": kind}})
            return httpx.Response(404, json={})
        if path.startswith("/api/v1/models/"):
            entry = self.models.get(int(path.rsplit("/", 1)[1]))
            if entry is None:
                return httpx.Response(404, json={})
            kind, vid, base = entry
            return httpx.Response(200, json={"type": kind, "modelVersions": [version(vid, base=base)]})
        return httpx.Response(404, json={})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key in ("MEDIA_FORGE_DATA_DIR", "MEDIA_FORGE_MODEL_STORE_ROOT", "CONTROL_DECK_CONFIG"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.setenv("CIVITAI_TOKEN", SECRET)
    return tmp_path / "data"


def run(capsys, site: Site, data: Path, *args: str) -> tuple[int, str]:
    code = main([*args, "--data-dir", str(data)], transport=site.transport, poll_sec=0.01)
    captured = capsys.readouterr()
    return code, captured.out + captured.err


@pytest.mark.parametrize("text,expected", [
    ("civitai/123", ("civitai", "civitai/123", "main")),
    ("civitai/123@456", ("civitai", "civitai/123", "456")),
    ("https://civitai.com/models/123?modelVersionId=456", ("civitai", "civitai/123", "456")),
    ("https://civitai.com/models/123/some-slug", ("civitai", "civitai/123", "main")),
    ("https://www.civitai.com/models/123/some-slug?modelVersionId=9&x=1", ("civitai", "civitai/123", "9")),
    ("owner/repo", ("huggingface", "owner/repo", "main")),
    ("owner/repo@abc123", ("huggingface", "owner/repo", "abc123")),
    ("https://huggingface.co/owner/repo", ("huggingface", "owner/repo", "main")),
])
def test_reference_shapes(text, expected):
    ref = parse_ref(text)
    assert (ref.source, ref.repo_id, ref.revision) == expected


@pytest.mark.parametrize("text", ["", "civitai/abc", "https://example.com/x/y", "https://civitai.com/user/x", "a b"])
def test_bad_references_are_refused(text):
    with pytest.raises(RefError):
        parse_ref(text)


def test_dry_run_shows_the_license_and_writes_nothing(env, capsys):
    site = Site({123: ("Checkpoint", 456, "SD 1.5")})
    code, out = run(capsys, site, env, "civitai/123")
    assert code == 0
    assert "配布元の表記に従う" in out and "--accept-license" in out
    assert not env.exists()  # data dir 自体を作らない
    assert not any("download" in request.url.path for request in site.requests)
    assert SECRET not in out
    # 鍵は Civitai 自身の API にだけ届いている（値は出力に出ない）。
    assert any(request.headers.get("authorization") == f"Bearer {SECRET}" for request in site.requests)


def test_accept_license_registers_and_downloads_then_skips_the_second_time(env, capsys):
    site = Site({123: ("Checkpoint", 456, "SD 1.5")})
    code, out = run(capsys, site, env, "civitai/123@456", "--accept-license", "--json")
    assert code == 0
    document = json.loads(out)
    assert document["succeeded"] == 1 and document["failed"] == 0
    assert document["results"][0]["status"] == "imported"
    entries = json.loads((env / "custom-models.json").read_text())["entries"]
    assert entries[0]["registry"]["license"] == "配布元の表記に従う"
    assert entries[0]["registry"]["model_id"] == "civitai/123@456"
    stored = list((env / "models" / "hub").rglob("*"))
    assert any(path.is_file() and path.stat().st_size == len(WEIGHT) for path in stored)
    assert SECRET not in out

    before = len(site.requests)
    code, out = run(capsys, site, env, "civitai/123@456", "--accept-license", "--json")
    assert code == 0
    assert json.loads(out)["results"][0]["status"] == "already_installed"
    assert not any("/api/download/" in request.url.path for request in site.requests[before:])


def test_one_failure_does_not_stop_the_rest(env, capsys):
    site = Site({123: ("Checkpoint", 456, "SD 1.5")})
    code, out = run(capsys, site, env, "civitai/999", "not a ref", "civitai/123", "--accept-license", "--json")
    document = json.loads(out)
    assert code == 1
    assert [item["status"] for item in document["results"]] == ["failed", "failed", "imported"]
    assert document["succeeded"] == 1 and document["failed"] == 2
    assert document["results"][0]["code"] == "custom_model_not_found"
    assert SECRET not in out


def test_text_output_ends_with_counts(env, capsys):
    site = Site({123: ("Checkpoint", 456, "SD 1.5")})
    code, out = run(capsys, site, env, "civitai/123", "civitai/999")
    assert code == 1
    assert "成功 1 / 飛ばし 0 / 失敗 1" in out


def test_a_lora_without_its_base_is_skipped_and_not_registered(env, capsys):
    site = Site({7: ("LORA", 70, "SD 1.5")})
    code, out = run(capsys, site, env, "civitai/7", "--accept-license", "--json")
    document = json.loads(out)
    assert code == 0
    assert document["results"][0]["status"] == "skipped"
    assert document["results"][0]["code"] == "lora_base_required"
    assert document["skipped"] == 1
    assert not (env / "custom-models.json").exists()
    assert not any("/api/download/" in request.url.path for request in site.requests)


def test_a_lora_whose_family_has_no_base_yet_is_saved(env, capsys):
    site = Site({8: ("LORA", 80, "Some Future Model")})
    code, out = run(capsys, site, env, "civitai/8", "--accept-license", "--json")
    document = json.loads(out)
    assert code == 0, out
    assert document["results"][0]["status"] == "imported"
    assert document["results"][0]["base_note"]


def test_two_versions_of_one_model_import_as_separate_entries(env, capsys):
    """目的: 同じ model の別の版を続けて入れられる。根拠: 版を含まない ID だと 2 つ目が
    already_installed で飛ばされた（model 2227157 の実例）。"""
    site = Site({100: ("Checkpoint", 11, "SD 1.5"), 101: ("Checkpoint", 12, "SD 1.5")})
    for ref in ("civitai/100@11", "civitai/100@12"):
        code, out = run(capsys, site, env, ref, "--accept-license", "--json")
        assert code == 0
        assert json.loads(out)["results"][0]["status"] == "imported"
    ids = [e["registry"]["model_id"] for e in json.loads((env / "custom-models.json").read_text())["entries"]]
    assert ids == ["civitai/100@11", "civitai/100@12"]


def test_a_legacy_unversioned_entry_stays_and_is_not_duplicated(env, capsys):
    """目的: 版なしの旧 entry を壊さず、同じ版を二重に入れない。"""
    site = Site({100: ("Checkpoint", 11, "SD 1.5")})
    code, out = run(capsys, site, env, "civitai/100@11", "--accept-license", "--json")
    assert code == 0
    path = env / "custom-models.json"
    document = json.loads(path.read_text())
    entry = document["entries"][0]
    for part in ("registry", "catalog"):
        entry[part]["model_id"] = "civitai/100"
    entry["catalog"]["source"]["repo_id"] = "civitai/100"
    path.write_text(json.dumps(document))
    hub = env / "models" / "hub"
    (hub / "models--civitai--100@11").rename(hub / "models--civitai--100")  # 旧 ID で入っていた状態
    code, out = run(capsys, site, env, "civitai/100@11", "--accept-license", "--json")
    assert json.loads(out)["results"][0]["status"] == "already_installed"
    ids = [e["registry"]["model_id"] for e in json.loads(path.read_text())["entries"]]
    assert ids == ["civitai/100"]
    # 別の版は別 entry として並ぶ。
    site.models[100] = ("Checkpoint", 12, "SD 1.5")
    code, out = run(capsys, site, env, "civitai/100@12", "--accept-license", "--json")
    ids = [e["registry"]["model_id"] for e in json.loads(path.read_text())["entries"]]
    assert ids == ["civitai/100", "civitai/100@12"]
