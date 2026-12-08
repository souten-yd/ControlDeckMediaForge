"""SAM 3 の runtime（scripts/sam3_runtime.py と sam3_server.py）。
目的: 固定の版・SHA-256 以外は入れない／入っているかの判定／子プロセスは使い終わりに必ず止まる。
実際の取得・build（github・huggingface・cmake）は試験では行わない（実機で 1 回確認した記録は docs）。"""
import hashlib
import json
import os
import stat
import sys
import textwrap
import time
from pathlib import Path

import pytest

from scripts import sam3_runtime as rt
from mediaforge.sam3_server import Sam3Server, Sam3ServerError


def spec():
    return rt.load_spec(rt.DEFAULT_MANIFEST)


def test_manifest_is_pinned_and_mutations_are_refused():
    value = json.loads(rt.DEFAULT_MANIFEST.read_text())
    rt.validate_spec(value)
    for mutate in (
        lambda v: v["source"].update(commit="main"),
        lambda v: v["ggml"].update(repo_url="https://example.com/ggml"),
        lambda v: v["weights"].update(sha256="0" * 63),
        lambda v: v["weights"].update(url="https://huggingface.co/x/y/resolve/main/w.ggml"),
        lambda v: v["weights"].update(url="http://huggingface.co/x/y/resolve/abc/w.ggml"),
        lambda v: v.update(extra=1),
    ):
        copy = json.loads(json.dumps(value))
        mutate(copy)
        with pytest.raises(rt.Sam3RuntimeError):
            rt.validate_spec(copy)


def test_status_needs_stamp_server_and_weights_of_the_right_size(tmp_path: Path):
    s = spec()
    assert rt.runtime_status(tmp_path, s)["state"] == "missing"
    (tmp_path / ".runtime.json").write_text(json.dumps(rt.stamp_of(s)))
    assert rt.runtime_status(tmp_path, s)["state"] == "invalid"
    (tmp_path / "bin").mkdir()
    server = tmp_path / "bin" / "sam3-server"
    server.write_text("#!/bin/sh\n")
    server.chmod(0o755)
    (tmp_path / "weights").mkdir()
    (tmp_path / "weights" / s["weights"]["name"]).write_bytes(b"short")
    assert rt.runtime_status(tmp_path, s)["state"] == "invalid"
    with (tmp_path / "weights" / s["weights"]["name"]).open("r+b") as handle:
        handle.truncate(s["weights"]["size_bytes"])
    assert rt.runtime_status(tmp_path, s)["state"] == "ready"
    (tmp_path / ".runtime.json").write_text(json.dumps({**rt.stamp_of(s), "source": "0" * 40}))
    assert rt.runtime_status(tmp_path, s)["state"] == "invalid"


def _weights_spec(path: Path, data: bytes, sha: str | None = None):
    return {"weights": {"name": "w.ggml", "url": path.as_uri(), "size_bytes": len(data),
                        "sha256": sha or hashlib.sha256(data).hexdigest(), "license": "x"}}


def test_weights_are_kept_only_when_size_and_sha256_match(tmp_path: Path):
    data = b"abc" * 1000
    source = tmp_path / "src.bin"
    source.write_bytes(data)
    target = tmp_path / "out" / "w.ggml"
    rt._download_weights(_weights_spec(source, data), target)
    assert target.read_bytes() == data
    bad = tmp_path / "bad" / "w.ggml"
    with pytest.raises(rt.Sam3RuntimeError):
        rt._download_weights(_weights_spec(source, data, sha="0" * 64), bad)
    assert not bad.exists() and not bad.with_suffix(".part").exists()
    with pytest.raises(rt.Sam3RuntimeError):  # 固定のサイズより大きい
        rt._download_weights(_weights_spec(source, data[:10]), tmp_path / "big" / "w.ggml")


FAKE_SERVER = textwrap.dedent("""\
    #!{python}
    import sys, http.server
    port = int(sys.argv[sys.argv.index("--port") + 1])
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
""")


def _fake(tmp_path: Path, body: str = FAKE_SERVER) -> tuple[Path, Path]:
    server = tmp_path / "sam3-server"
    server.write_text(body.format(python=sys.executable))
    server.chmod(server.stat().st_mode | stat.S_IXUSR)
    weights = tmp_path / "w.ggml"
    weights.write_bytes(b"x")
    return server, weights


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"


def test_server_is_loopback_and_stops_after_use(tmp_path: Path):
    server, weights = _fake(tmp_path)
    with Sam3Server(server, weights, startup_timeout=20) as running:
        assert running.endpoint.startswith("http://127.0.0.1:")
        pid = running._process.pid
        assert _alive(pid)
    deadline = time.time() + 5
    while _alive(pid) and time.time() < deadline:
        time.sleep(0.1)
    assert not _alive(pid)


def test_server_is_stopped_even_when_the_body_raises_and_by_the_lifetime_limit(tmp_path: Path):
    server, weights = _fake(tmp_path)
    holder = Sam3Server(server, weights, startup_timeout=20)
    with pytest.raises(RuntimeError):
        with holder:
            pid = holder._process.pid
            raise RuntimeError("boom")
    assert holder._process is None
    limited = Sam3Server(server, weights, startup_timeout=20, lifetime=3.0)
    limited.start()
    pid = limited._process.pid
    deadline = time.time() + 10
    while _alive(pid) and time.time() < deadline:
        time.sleep(0.1)
    assert not _alive(pid)


def test_start_failures_are_named(tmp_path: Path):
    with pytest.raises(Sam3ServerError) as missing:
        Sam3Server(tmp_path / "none", tmp_path / "none").start()
    assert missing.value.code == "sam3_runtime_missing"
    server, weights = _fake(tmp_path, "#!{python}\nraise SystemExit(3)\n")
    with pytest.raises(Sam3ServerError) as died:
        Sam3Server(server, weights, startup_timeout=10).start()
    assert died.value.code == "sam3_start_failed"
    server, weights = _fake(tmp_path, "#!{python}\nimport time\ntime.sleep(60)\n")
    with pytest.raises(Sam3ServerError) as slow:
        Sam3Server(server, weights, startup_timeout=1.5).start()
    assert slow.value.code == "sam3_start_timeout"
