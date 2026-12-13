"""2D ゲーム素材の CPU 道具（Node・SpriteKiln）を入れる口。
目的: 入っていない道具は 503 と「何を入れれば使えるか」を返し、入れる口（状態・入れる仕事）が
画面・HTTP・MCP の道具で同じ形であること。実際の取得（nodejs.org・PyPI）は試験では行わない。"""
from pathlib import Path

from test_host_execution import host_client

from mediaforge import sprite_model, sprite_runtime, vfx


def test_status_lists_both_tools_with_what_they_unlock(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sprite_runtime, "NODE_ROOT", tmp_path / "node")
    monkeypatch.setattr(sprite_runtime, "KILN_ROOT", tmp_path / "kiln")
    monkeypatch.setattr(sprite_runtime, "SAM3_ROOT", tmp_path / "sam3")
    monkeypatch.setattr(sprite_runtime, "JOYAI_ROOT", tmp_path / "joyai")
    found = {item["id"]: item for item in sprite_runtime.status()}
    assert set(found) == {"node", "spritekiln", "sam3", "joyai-diffusers"}
    assert found["sam3"]["state"] == "missing" and found["sam3"]["cli"] == "./mf.sh sam3 build"
    assert found["node"]["state"] == "missing" and found["node"]["tools"] == ["media.sprite.vfx"]
    assert found["spritekiln"]["tools"] == ["media.sprite.model"]
    assert all(item["cli"].startswith("./mf.sh ") and item["bytes"] > 0 for item in found.values())


def test_a_ready_stamp_is_reported_ready(monkeypatch, tmp_path: Path):
    node = tmp_path / "node"
    (node / "install" / "bin").mkdir(parents=True)
    (node / "install" / "bin" / "node").write_text("#!/bin/sh\n")
    (node / ".runtime.json").write_text('{"version": "%s"}' % sprite_runtime.NODE_VERSION)
    monkeypatch.setattr(sprite_runtime, "NODE_ROOT", node)
    assert {i["id"]: i["state"] for i in sprite_runtime.status()}["node"] == "ready"


def test_missing_tools_answer_503_with_the_install_hint(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(vfx, "NODE_EXECUTABLE", tmp_path / "none" / "node")
    monkeypatch.setattr(sprite_model, "PYTHON", tmp_path / "none" / "python")
    # schema() reads the installed data directory directly, without starting Python.
    monkeypatch.setattr(sprite_model, "RUNTIME_ROOT", tmp_path / "none")
    client, headers, _ = host_client(tmp_path)
    with client:
        vfx_reply = client.post("/addon/v1/agent/sprite/vfx", json={"input": {"preset": "explosion-small"}}, headers=headers)
        assert vfx_reply.status_code == 503
        detail = vfx_reply.json()["detail"]
        assert detail["code"] == "vfx_runtime_missing" and detail["install"]["id"] == "node"
        kiln_reply = client.post("/addon/v1/agent/sprite/model", json={"input": {"op": "schema"}}, headers=headers)
        assert kiln_reply.status_code == 503
        assert kiln_reply.json()["detail"]["install"]["id"] == "spritekiln"


def test_install_routes_validate_the_tool_and_report_state(monkeypatch, tmp_path: Path):
    started = []
    monkeypatch.setattr(sprite_runtime, "install", lambda tool: started.append(tool) or sprite_runtime.status())
    client, _, _ = host_client(tmp_path)
    with client:
        assert client.get("/api/v1/sprite/runtime").json()["tools"]
        assert client.post("/api/v1/sprite/runtime/evil").status_code == 404
        assert client.post("/api/v1/sprite/runtime/node").status_code == 200
        reply = client.post("/workspace-api/sprites/runtime_install", json={"tool": "spritekiln"})
        assert reply.status_code == 200 and started == ["node", "spritekiln"]
        assert client.post("/workspace-api/sprites/runtime_install", json={"tool": "x"}).status_code == 422
        assert {t["id"] for t in client.post("/workspace-api/sprites/options", json={}).json()["tools"]} == {"node", "spritekiln", "sam3", "joyai-diffusers"}


def test_spritekiln_requirements_are_hash_pinned_and_installed_with_require_hashes() -> None:
    """目的: SpriteKiln の pip 依存を版と sha256 で固定し、差し替え・改ざんを入れない（根拠: 出力の画素が版で変わる・供給網）。
    全行が `==` で固定され `--hash=sha256:` を持つこと、pip 呼び出しに --require-hashes が付くことを確かめる。"""
    import re
    import inspect

    text = sprite_runtime.KILN_REQUIREMENTS.read_text(encoding="utf-8")
    logical = [ln for ln in re.sub(r"\\\n", " ", text).splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert len(logical) >= 6
    for line in logical:
        assert re.match(r"^[A-Za-z0-9_.-]+==[0-9][^ ]* ", line), line
        assert re.search(r"--hash=sha256:[0-9a-f]{64}", line), line
    assert "--require-hashes" in inspect.getsource(sprite_runtime._install_venv)
