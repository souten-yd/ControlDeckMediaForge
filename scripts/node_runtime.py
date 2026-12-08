#!/usr/bin/env python3
"""手続き型 VFX（Pixelbolt）用の Node.js を、固定した版・SHA-256 で用意して確かめる。

Blender の runtime（scripts/blender_runtime.py）と同じ作法: manifest の URL・サイズ・SHA-256 が
一致する書庫だけを展開し、展開前に書庫の中身（パス・リンク・種類）を検査する。検査と取得は
Blender 側の関数を呼ぶだけで、写さない。Node は公式配布（nodejs.org）の linux-x64 を使い、
システムの node には依存しない。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid

try:  # python scripts/node_runtime.py（スクリプト実行）と import の両方で動かす
    from scripts import blender_runtime as _base
except ImportError:  # pragma: no cover - スクリプト実行のとき
    import blender_runtime as _base  # type: ignore[no-redef]


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPOSITORY_ROOT / "config" / "node-runtime.json"
DEFAULT_RUNTIME_ROOT = REPOSITORY_ROOT / "runtimes" / "node-22.23.3"
PIXELBOLT_CLI = REPOSITORY_ROOT / "vendor" / "pixelbolt" / "bin" / "pixelbolt.js"

NodeRuntimeError = _base.BlenderRuntimeError
RuntimeSpec = _base.RuntimeSpec


def validate_spec(value: object) -> RuntimeSpec:
    if not isinstance(value, dict) or set(value) != set(RuntimeSpec.__dataclass_fields__):
        raise NodeRuntimeError("Node runtime manifest fields differ")
    spec = RuntimeSpec(**value)
    if (
        spec.schema_version != 1
        or not re.fullmatch(r"22\.[0-9]+\.[0-9]+", spec.version)
        or spec.archive_name != f"node-v{spec.version}-linux-x64.tar.xz"
        or spec.archive_url != f"https://nodejs.org/dist/v{spec.version}/{spec.archive_name}"
        or spec.top_level_directory != spec.archive_name.removesuffix(".tar.xz")
        or spec.executable != "bin/node"
        or spec.license != "MIT"
        or spec.source_url != "https://github.com/nodejs/node"
        or not isinstance(spec.archive_size_bytes, int)
        or isinstance(spec.archive_size_bytes, bool)
        or spec.archive_size_bytes <= 0
        or len(spec.archive_sha256) != 64
        or any(character not in "0123456789abcdef" for character in spec.archive_sha256)
    ):
        raise NodeRuntimeError("Node runtime manifest violates the pinned boundary")
    return spec


def load_spec(path: Path) -> RuntimeSpec:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NodeRuntimeError("Node runtime manifest is unreadable") from exc
    return validate_spec(value)


def preflight(executable: Path, spec: RuntimeSpec, cli: Path = PIXELBOLT_CLI) -> dict[str, object]:
    """node が固定の版で動き、同梱の Pixelbolt が版を答えることだけを見る（ネットワーク・書き込みなし）。"""
    if not executable.is_file() or executable.is_symlink() or not os.access(executable, os.X_OK):
        raise NodeRuntimeError("Node executable is missing or unsafe")
    with tempfile.TemporaryDirectory(prefix="mediaforge-node-preflight-") as sandbox:
        environment = {"PATH": "/usr/bin:/bin", "HOME": sandbox, "NODE_OPTIONS": ""}
        def run(command: list[str]) -> str:
            try:
                completed = subprocess.run(
                    command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    timeout=60, check=False, env=environment,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise NodeRuntimeError("Node preflight process failed to execute") from exc
            if completed.returncode != 0 or len(completed.stdout) > 64 * 1024:
                raise NodeRuntimeError(f"Node preflight failed: {(completed.stderr or completed.stdout).strip()[-500:]}")
            return completed.stdout.strip()
        reported = run([str(executable), "--version"])
        if reported != f"v{spec.version}":
            raise NodeRuntimeError("Node version differs from the pinned version")
        facts: dict[str, object] = {"node": reported}
        if cli.is_file():
            facts["pixelbolt"] = run([str(executable), str(cli), "version"])
    return facts


def runtime_status(runtime_root: Path, spec: RuntimeSpec) -> dict[str, object]:
    executable = runtime_root / "install" / spec.executable
    stamp_path = runtime_root / ".runtime.json"
    if not stamp_path.is_file() or stamp_path.is_symlink():
        return {"state": "missing", "version": spec.version, "executable": str(executable)}
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"state": "invalid", "version": spec.version, "reason": "runtime stamp is unreadable"}
    expected = {
        "schema_version": 1, "version": spec.version,
        "archive_sha256": spec.archive_sha256, "executable": spec.executable,
    }
    if stamp != expected:
        return {"state": "invalid", "version": spec.version, "reason": "runtime stamp differs"}
    try:
        facts = preflight(executable, spec)
    except NodeRuntimeError as exc:
        return {"state": "invalid", "version": spec.version, "reason": str(exc)}
    return {"state": "ready", "version": spec.version, "executable": str(executable), "preflight": facts}


def build_runtime(runtime_root: Path, spec: RuntimeSpec) -> dict[str, object]:
    runtime_root.mkdir(parents=True, exist_ok=True)
    current = runtime_status(runtime_root, spec)
    if current.get("state") == "ready":
        return {**current, "reused": True}
    archive_path = runtime_root / "downloads" / spec.archive_name
    if not archive_path.exists():
        _base._download(spec, archive_path)
    archive_facts = _base.validate_archive(archive_path, spec)
    staging = Path(tempfile.mkdtemp(prefix=".extract-", dir=runtime_root))
    candidate = staging / spec.top_level_directory
    try:
        with tarfile.open(archive_path, mode="r:xz") as archive:
            archive.extractall(staging, filter="data")
        if not candidate.is_dir() or candidate.is_symlink():
            raise NodeRuntimeError("Node archive did not produce the pinned root")
        facts = preflight(candidate / spec.executable, spec)
        install = runtime_root / "install"
        previous = runtime_root / f".previous-{uuid.uuid4().hex}"
        if install.exists() or install.is_symlink():
            install.replace(previous)
        try:
            candidate.replace(install)
        except Exception:
            if previous.exists() and not install.exists():
                previous.replace(install)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        stamp = {
            "schema_version": 1, "version": spec.version,
            "archive_sha256": spec.archive_sha256, "executable": spec.executable,
        }
        temporary = runtime_root / ".runtime.json.tmp"
        temporary.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
        temporary.replace(runtime_root / ".runtime.json")
        return {
            "state": "ready", "version": spec.version,
            "executable": str(install / spec.executable), "archive": archive_facts, "preflight": facts,
        }
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("build", "status"))
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--runtime-root", type=Path, default=DEFAULT_RUNTIME_ROOT)
    args = parser.parse_args()
    spec = load_spec(args.manifest.resolve())
    runtime_root = args.runtime_root.resolve()
    allowed_root = (REPOSITORY_ROOT / "runtimes").resolve()
    if runtime_root == allowed_root or not runtime_root.is_relative_to(allowed_root):
        print(json.dumps({"state": "error", "version": spec.version, "reason": "runtime root escapes runtimes"}))
        return 1
    try:
        result = build_runtime(runtime_root, spec) if args.action == "build" else runtime_status(runtime_root, spec)
    except NodeRuntimeError as exc:
        print(json.dumps({"state": "error", "version": spec.version, "reason": str(exc)}))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("state") == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
