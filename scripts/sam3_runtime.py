#!/usr/bin/env python3
"""文でのマスク作り（SAM 3）用の sam3.cpp を、固定した commit で build し、固定の SHA-256 の重みを置く。

CPU だけで動く（GPU は使わない）。取得は github.com の固定 commit（git が SHA で内容を保証する）と、
huggingface.co の固定 revision の重み 1 つ（サイズ・SHA-256 を照合）だけ。重みは bundle に入れない。
Meta の SAM License（再配布には同ライセンスの写しを添える）は config/licenses から runtime へ写す。
手順は scripts/node_runtime.py と同じ作法: manifest 検証 → 取得 → 検査 → 一時の場所で作って最後に置き換える。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.request

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPOSITORY_ROOT / "config" / "sam3-runtime.json"
LICENSE_DIR = REPOSITORY_ROOT / "config" / "licenses"
DEFAULT_RUNTIME_ROOT = REPOSITORY_ROOT / "runtimes" / "sam3"
SERVER_NAME = "sam3-server"
_SHA1 = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class Sam3RuntimeError(RuntimeError):
    pass


def validate_spec(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"schema_version", "source", "ggml", "weights"} or value["schema_version"] != 1:
        raise Sam3RuntimeError("SAM 3 runtime manifest fields differ")
    for key, host in (("source", "https://github.com/"), ("ggml", "https://github.com/")):
        part = value[key]
        if (not isinstance(part, dict) or set(part) != {"repo_url", "commit", "license"}
                or not str(part["repo_url"]).startswith(host) or not _SHA1.fullmatch(str(part["commit"]))
                or part["license"] != "MIT"):
            raise Sam3RuntimeError(f"SAM 3 runtime manifest violates the pinned boundary ({key})")
    weights = value["weights"]
    if (not isinstance(weights, dict) or set(weights) != {"name", "url", "size_bytes", "sha256", "license"}
            or not re.fullmatch(r"[A-Za-z0-9_.-]+\.ggml", str(weights["name"]))
            or not str(weights["url"]).startswith("https://huggingface.co/")
            or f"/resolve/" not in str(weights["url"]) or "/main/" in str(weights["url"])
            or not isinstance(weights["size_bytes"], int) or isinstance(weights["size_bytes"], bool) or weights["size_bytes"] <= 0
            or not _SHA256.fullmatch(str(weights["sha256"]))):
        raise Sam3RuntimeError("SAM 3 runtime manifest violates the pinned boundary (weights)")
    return value


def load_spec(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Sam3RuntimeError("SAM 3 runtime manifest is unreadable") from exc
    return validate_spec(value)


def stamp_of(spec: dict) -> dict:
    return {"schema_version": 1, "source": spec["source"]["commit"], "ggml": spec["ggml"]["commit"],
            "weights_sha256": spec["weights"]["sha256"]}


def server_path(runtime_root: Path) -> Path:
    return runtime_root / "bin" / SERVER_NAME


def weights_path(runtime_root: Path, spec: dict) -> Path:
    return runtime_root / "weights" / spec["weights"]["name"]


def runtime_status(runtime_root: Path, spec: dict) -> dict[str, object]:
    """軽い確認: stamp が固定の版と一致し、実行ファイルと重み（サイズ）がある。重みの SHA-256 は build 時に確かめ済み。"""
    stamp_path = runtime_root / ".runtime.json"
    if not stamp_path.is_file() or stamp_path.is_symlink():
        return {"state": "missing"}
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {"state": "invalid", "reason": "runtime stamp is unreadable"}
    if stamp != stamp_of(spec):
        return {"state": "invalid", "reason": "runtime stamp differs"}
    server, weights = server_path(runtime_root), weights_path(runtime_root, spec)
    if not server.is_file() or server.is_symlink() or not os.access(server, os.X_OK):
        return {"state": "invalid", "reason": "sam3-server is missing"}
    if not weights.is_file() or weights.stat().st_size != spec["weights"]["size_bytes"]:
        return {"state": "invalid", "reason": "weights are missing or have the wrong size"}
    return {"state": "ready", "server": str(server), "weights": str(weights)}


def _run(command: list[str], *, cwd: Path | None = None, timeout: int = 3600) -> str:
    environment = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(cwd or Path.cwd()), "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    try:
        done = subprocess.run(command, cwd=cwd, env=environment, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Sam3RuntimeError(f"{command[0]} could not run: {exc}") from exc
    if done.returncode != 0:
        raise Sam3RuntimeError(f"{' '.join(command[:3])} failed: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout.strip()


def _fetch_commit(repo_url: str, commit: str, destination: Path) -> None:
    """固定 commit だけを浅く取り、HEAD が一致することを確かめる（submodule は使わない）。"""
    destination.mkdir(parents=True, exist_ok=True)
    _run(["git", "init", "-q"], cwd=destination)
    _run(["git", "fetch", "-q", "--depth", "1", repo_url, commit], cwd=destination)
    _run(["git", "checkout", "-q", "FETCH_HEAD"], cwd=destination)
    if _run(["git", "rev-parse", "HEAD"], cwd=destination) != commit:
        raise Sam3RuntimeError("fetched commit differs from the pinned commit")


def _download_weights(spec: dict, target: Path) -> None:
    weights = spec["weights"]
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(urllib.request.Request(weights["url"], headers={"User-Agent": "mediaforge-sam3-runtime"}),
                                    timeout=120) as response, partial.open("wb") as out:  # noqa: S310 - 固定の https
            while chunk := response.read(1 << 20):
                size += len(chunk)
                if size > weights["size_bytes"]:
                    raise Sam3RuntimeError("weights are larger than the pinned size")
                digest.update(chunk)
                out.write(chunk)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise Sam3RuntimeError(f"weights download failed: {exc}") from exc
    if size != weights["size_bytes"] or digest.hexdigest() != weights["sha256"]:
        partial.unlink(missing_ok=True)
        raise Sam3RuntimeError("weights size or SHA-256 differs from the pinned value")
    partial.replace(target)


def build_runtime(runtime_root: Path, spec: dict, *, jobs: int | None = None) -> dict[str, object]:
    runtime_root.mkdir(parents=True, exist_ok=True)
    current = runtime_status(runtime_root, spec)
    if current.get("state") == "ready":
        return {**current, "reused": True}
    for tool in ("git", "cmake", "g++", "make"):
        if shutil.which(tool) is None:
            raise Sam3RuntimeError(f"{tool} is required to build sam3.cpp and was not found")
    threads = str(jobs or min(4, os.cpu_count() or 1))
    staging = Path(tempfile.mkdtemp(prefix=".build-", dir=runtime_root))
    try:
        source = staging / "src"
        _fetch_commit(spec["source"]["repo_url"], spec["source"]["commit"], source)
        shutil.rmtree(source / "ggml", ignore_errors=True)  # submodule の場所へ固定 commit の ggml を置く
        _fetch_commit(spec["ggml"]["repo_url"], spec["ggml"]["commit"], source / "ggml")
        build = staging / "build"
        _run(["cmake", "-S", str(source), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF"], cwd=staging)
        _run(["nice", "-n", "10", "cmake", "--build", str(build), "--target", SERVER_NAME, "-j", threads], cwd=staging, timeout=3600)
        built = next(build.rglob(SERVER_NAME), None)
        if built is None or not built.is_file():
            raise Sam3RuntimeError("sam3-server was not produced")
        bin_dir = runtime_root / "bin"
        bin_dir.mkdir(exist_ok=True)
        shutil.copy2(built, bin_dir / (SERVER_NAME + ".new"))
        (bin_dir / (SERVER_NAME + ".new")).replace(bin_dir / SERVER_NAME)
        target = weights_path(runtime_root, spec)
        if not target.is_file() or target.stat().st_size != spec["weights"]["size_bytes"]:
            _download_weights(spec, target)
        licenses = runtime_root / "licenses"
        licenses.mkdir(exist_ok=True)
        for name in ("SAM-LICENSE.txt", "sam3cpp-MIT.txt"):
            shutil.copy2(LICENSE_DIR / name, licenses / name)
        shutil.copy2(source / "ggml" / "LICENSE", licenses / "ggml-MIT.txt")
        temporary = runtime_root / ".runtime.json.tmp"
        temporary.write_text(json.dumps(stamp_of(spec), indent=2) + "\n", encoding="utf-8")
        temporary.replace(runtime_root / ".runtime.json")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return runtime_status(runtime_root, spec)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("build", "status"))
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--runtime-root", type=Path, default=DEFAULT_RUNTIME_ROOT)
    args = parser.parse_args()
    spec = load_spec(args.manifest.resolve())
    runtime_root = args.runtime_root.resolve()
    allowed_root = (REPOSITORY_ROOT / "runtimes").resolve()
    if runtime_root == allowed_root or not (runtime_root.is_relative_to(allowed_root) or os.environ.get("MEDIA_FORGE_SPRITE_RUNTIME_ROOT")):
        print(json.dumps({"state": "error", "reason": "runtime root escapes runtimes"}))
        return 1
    try:
        result = build_runtime(runtime_root, spec) if args.action == "build" else runtime_status(runtime_root, spec)
    except Sam3RuntimeError as exc:
        print(json.dumps({"state": "error", "reason": str(exc)}))
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("state") == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
