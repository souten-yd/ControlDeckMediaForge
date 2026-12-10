"""2D ゲーム素材の CPU 道具（Node.js = Pixelbolt、SpriteKiln の venv）を、利用者が入れる口。

入れる先は 1 つの root。ソースの checkout では `runtimes/`、本番の bundle では ControlDeck が渡す
feature data の `runtimes/`（bundle-launcher.sh が MEDIA_FORGE_SPRITE_RUNTIME_ROOT で教える）。
入れ方は画面（sprites.runtime_install）・HTTP（POST /api/v1/sprite/runtime/<名前>）・`./mf.sh` の
どれからでも同じ結果になる（Node は scripts/node_runtime.py をそのまま呼び、venv は mf.sh と同じ
requirements を使う）。取得は固定の版・SHA-256 だけ。取得できないとき・失敗したときは理由を残す。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

from .config import REPOSITORY_ROOT

NODE_VERSION = "22.23.3"
TOOLS = ("node", "spritekiln", "sam3", "joyai-diffusers")
_override = os.environ.get("MEDIA_FORGE_SPRITE_RUNTIME_ROOT")
RUNTIMES_ROOT = Path(_override) if _override else REPOSITORY_ROOT / "runtimes"
NODE_ROOT = RUNTIMES_ROOT / f"node-{NODE_VERSION}"
NODE_MANIFEST = REPOSITORY_ROOT / "config" / "node-runtime.json"
KILN_ROOT = RUNTIMES_ROOT / "spritekiln"
KILN_REQUIREMENTS = REPOSITORY_ROOT / "runtimes" / "spritekiln" / "requirements.txt"
# JoyAI-Image-Edit-Plus 16B の専用 venv（Diffusers 0.43.0）。rocm-torch は diffusers==0.40.0 固定で、
# 0.43 とは huggingface-hub の固定が衝突するので、別の venv に分ける。GPU を使う（CPU だけの道具ではない）。
JOYAI_ROOT = RUNTIMES_ROOT / "joyai-diffusers"
JOYAI_REQUIREMENTS = REPOSITORY_ROOT / "runtimes" / "joyai-diffusers" / "requirements.txt"
JOYAI_ESTIMATE_BYTES = 4_500_000_000
# 重みを使う model_id → 入れる道具（要求の受付が 503 と install を返すのに使う）。
MODEL_RUNTIMES = {"jdopensource/JoyAI-Image-Edit-Plus-Diffusers": "joyai-diffusers"}
SAM3_ROOT = RUNTIMES_ROOT / "sam3"
SAM3_MANIFEST = REPOSITORY_ROOT / "config" / "sam3-runtime.json"
SAM3_ESTIMATE_BYTES = 760_000_000  # 重み 706,606,590 B + 実行ファイル
KILN_ESTIMATE_BYTES = 150_000_000
NODE_ESTIMATE_BYTES = 31_001_304

# 何を入れれば使えるか（503 の本文と画面の案内が同じ文を使う）
INSTALL = {
    "node": {"id": "node", "tools": ["media.sprite.vfx"], "screen": "game2d.runtime", "cli": "./mf.sh node build",
             "label": "Node.js 22（手続き型 VFX 用）", "bytes": NODE_ESTIMATE_BYTES},
    "spritekiln": {"id": "spritekiln", "tools": ["media.sprite.model"], "screen": "game2d.runtime",
                   "cli": "./mf.sh env build spritekiln", "label": "SpriteKiln（3D モデル → ドット絵用）", "bytes": KILN_ESTIMATE_BYTES},
    "sam3": {"id": "sam3", "tools": ["media.sprite.generate(kind=variant)"], "screen": "game2d.runtime", "cli": "./mf.sh sam3 build",
             "label": "SAM 3（文で指した部分だけ描き直す。CPU・Meta SAM License）", "bytes": SAM3_ESTIMATE_BYTES},
    "joyai-diffusers": {"id": "joyai-diffusers", "tools": ["image.multi_reference_edit(JoyAI-Image-Edit-Plus)"],
                        "screen": "game2d.runtime", "cli": "./mf.sh env build joyai-diffusers",
                        "label": "JoyAI-Image-Edit-Plus 用の環境（Diffusers 0.43・ROCm PyTorch。GPU を使う）",
                        "bytes": JOYAI_ESTIMATE_BYTES},
}


def install_hint(tool: str) -> dict[str, Any]:
    return dict(INSTALL[tool])


_lock = threading.Lock()
_running: dict[str, dict[str, Any]] = {}
_failed: dict[str, dict[str, Any]] = {}


def node_executable() -> Path:
    return NODE_ROOT / "install" / "bin" / "node"


def kiln_python() -> Path:
    return KILN_ROOT / ".venv" / "bin" / "python"


def joyai_python() -> Path:
    return JOYAI_ROOT / ".venv" / "bin" / "python"



def status_of(tool: str) -> str:
    """道具 1 つの状態（ready / installing / failed / missing）。"""
    for item in status():
        if item["id"] == tool:
            return str(item["state"])
    return "missing"


def runtime_for_model(model_id: str | None) -> str | None:
    """この model を走らせるのに別の runtime が要るなら、その道具の名前。"""
    return MODEL_RUNTIMES.get(model_id or "")


def sam3_server() -> Path:
    return SAM3_ROOT / "bin" / "sam3-server"


def sam3_weights() -> Path:
    return SAM3_ROOT / "weights" / "sam3-q4_0.ggml"


def _script_module(name: str) -> Any:
    root = str(REPOSITORY_ROOT)
    if root not in sys.path:
        sys.path.append(root)
    return __import__(f"scripts.{name}", fromlist=[name])  # bundle では _MEIPASS/scripts に同梱


def _requirements_digest(path: Path | None = None) -> str:
    return hashlib.sha256((path or KILN_REQUIREMENTS).read_bytes()).hexdigest()


def _ready(tool: str) -> bool:
    """軽い確認だけ（options が何度も呼ぶ）。入れ終わりの確認は install の中で厳密にやる。"""
    if tool == "node":
        stamp = NODE_ROOT / ".runtime.json"
        try:
            return node_executable().is_file() and json.loads(stamp.read_text(encoding="utf-8")).get("version") == NODE_VERSION
        except (OSError, ValueError):
            return False
    if tool == "sam3":
        try:
            module = _script_module("sam3_runtime")
            return module.runtime_status(SAM3_ROOT, module.load_spec(SAM3_MANIFEST)).get("state") == "ready"
        except Exception:  # noqa: BLE001 - 軽い確認。読めなければ入っていない
            return False
    if tool == "joyai-diffusers":
        stamp = JOYAI_ROOT / ".venv" / ".req-stamp"
        try:
            return joyai_python().is_file() and stamp.read_text(encoding="ascii").strip() == _requirements_digest(JOYAI_REQUIREMENTS)
        except OSError:
            return False
    stamp = KILN_ROOT / ".venv" / ".req-stamp"
    try:
        return kiln_python().is_file() and stamp.read_text(encoding="ascii").strip() == _requirements_digest()
    except OSError:
        return False


def status() -> list[dict[str, Any]]:
    """道具ごとの状態: ready / installing / failed / missing。"""
    items = []
    with _lock:
        for tool in TOOLS:
            info = {**install_hint(tool)}
            if tool in _running:
                info.update(state="installing", started_at=_running[tool]["started_at"], phase=_running[tool]["phase"])
            elif _ready(tool):
                info["state"] = "ready"
            elif tool in _failed:
                info.update(state="failed", **_failed[tool])
            else:
                info["state"] = "missing"
            items.append(info)
    return items


class RuntimeInstallError(RuntimeError):
    code = "runtime_install_failed"


def _node_module() -> Any:
    root = str(REPOSITORY_ROOT)
    if root not in sys.path:
        sys.path.append(root)
    from scripts import node_runtime  # noqa: PLC0415 - bundle では _MEIPASS/scripts に同梱

    return node_runtime


def _install_sam3(phase) -> None:
    module = _script_module("sam3_runtime")
    phase("building")
    try:
        module.build_runtime(SAM3_ROOT, module.load_spec(SAM3_MANIFEST))
    except module.Sam3RuntimeError as exc:
        raise RuntimeInstallError(str(exc)[:300]) from exc


def _install_node(phase) -> None:
    module = _node_module()
    spec = module.load_spec(NODE_MANIFEST)
    phase("downloading")
    try:
        module.build_runtime(NODE_ROOT, spec)
    except module.NodeRuntimeError as exc:
        raise RuntimeInstallError(str(exc)[:300]) from exc


def _system_python(exact: tuple[int, int] | None = None) -> str:
    # bundle では sys.executable が実行ファイル自身なので、システムの python3 を使う
    candidate = shutil.which("python3") if getattr(sys, "frozen", False) else sys.executable
    if not candidate:
        raise RuntimeInstallError("python3 was not found")
    ok = subprocess.run([candidate, "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
                        timeout=15, check=False)
    if ok.returncode != 0:
        raise RuntimeInstallError("Python 3.11 or newer is required")
    if exact is not None:
        same = subprocess.run([candidate, "-c", f"import sys; raise SystemExit(0 if sys.version_info[:2] == {exact} else 1)"],
                              timeout=15, check=False)
        if same.returncode != 0:
            raise RuntimeInstallError(f"Python {exact[0]}.{exact[1]} is required (the pinned wheels are for that version)")
    return candidate


def _install_venv(tool: str, root: Path, requirements: Path, import_check: str, label: str, phase,
                  exact_python: tuple[int, int] | None = None) -> None:
    """hash 固定の requirements で専用の venv を作る（mf.sh の ensure_env と同じ結果にする）。"""
    if not requirements.is_file():
        raise RuntimeInstallError(f"{label} requirements are missing from this build")
    root.mkdir(parents=True, exist_ok=True)
    venv = root / ".venv"
    if not _ready(tool):
        if venv.exists():
            shutil.rmtree(venv)
        phase("creating")
        subprocess.run([_system_python(exact_python), "-m", "venv", str(venv)], timeout=300, check=True, capture_output=True)
        phase("installing")
        done = subprocess.run([str(venv / "bin" / "pip"), "install", "--quiet", "--require-hashes", "-r", str(requirements)],
                              timeout=7200, check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if done.returncode != 0:
            shutil.rmtree(venv, ignore_errors=True)
            raise RuntimeInstallError((done.stderr or "pip failed").strip()[-300:])
        (venv / ".req-stamp").write_text(_requirements_digest(requirements) + "\n", encoding="ascii")
    check = subprocess.run([str(venv / "bin" / "python"), "-I", "-c", import_check], timeout=300,
                           check=False, capture_output=True)
    if check.returncode != 0:
        shutil.rmtree(venv, ignore_errors=True)
        raise RuntimeInstallError(f"the installed {label} environment failed its import check")


def _install_spritekiln(phase) -> None:
    _install_venv("spritekiln", KILN_ROOT, KILN_REQUIREMENTS, "import spritekiln, numba, yaml", "SpriteKiln", phase)


def _install_joyai(phase) -> None:
    # Diffusers が JoyImageEditPlusPipeline を持ち、torch が ROCm 版であることまで確かめる（CUDA 版への置換を入れない）。
    _install_venv("joyai-diffusers", JOYAI_ROOT, JOYAI_REQUIREMENTS,
                  "import torch, diffusers, optimum.quanto; "
                  "assert torch.version.hip, 'torch is not a ROCm build'; "
                  "assert diffusers.__version__ == '0.43.0'; diffusers.JoyImageEditPlusPipeline",
                  "JoyAI", phase, exact_python=(3, 12))


def _worker(tool: str) -> None:
    def phase(value: str) -> None:
        with _lock:
            if tool in _running:
                _running[tool]["phase"] = value

    try:
        {"node": _install_node, "spritekiln": _install_spritekiln, "sam3": _install_sam3,
         "joyai-diffusers": _install_joyai}[tool](phase)
        error: dict[str, Any] | None = None
    except RuntimeInstallError as exc:
        error = {"code": exc.code, "message": str(exc)}
    except (OSError, subprocess.SubprocessError) as exc:
        error = {"code": "runtime_install_failed", "message": f"{type(exc).__name__}: {str(exc)[:200]}"}
    with _lock:
        _running.pop(tool, None)
        if error:
            _failed[tool] = error
        else:
            _failed.pop(tool, None)


def install(tool: str) -> list[dict[str, Any]]:
    """入れる仕事を 1 つ始める（同じ道具がすでに入っている・入れている最中なら何もしない）。状態の一覧を返す。"""
    if tool not in TOOLS:
        raise RuntimeInstallError("unknown tool")
    with _lock:
        start = tool not in _running and not _ready(tool)
        if start:
            _running[tool] = {"started_at": time.time(), "phase": "starting"}
            _failed.pop(tool, None)
    if start:
        threading.Thread(target=_worker, args=(tool,), name=f"mf-install-{tool}", daemon=True).start()
    return status()


def wait(tool: str, timeout: float = 3600.0) -> None:
    """（試験・CLI 用）仕事が終わるまで待つ。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with _lock:
            if tool not in _running:
                return
        time.sleep(0.2)


