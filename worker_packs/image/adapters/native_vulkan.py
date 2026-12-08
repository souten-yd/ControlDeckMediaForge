"""Shared plumbing for models run by the pinned Vulkan stable-diffusion.cpp build.

Qwen-Image-2.1 and Anima use the same separately built ``sd-cli`` (see
``runtimes/stable-diffusion-vulkan/README.md``). The binary verification, the
Host-lease/device check and the PDEATHSIG child launch must stay identical for
both, so they live here once instead of being copied per model.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

# ``native_child.py`` is in the worker pack root, one level above ``adapters``.
_CHILD = Path(__file__).resolve().parents[1] / "native_child.py"


def verified_runtime(expected_commit: str) -> tuple[Path, dict[str, str]]:
    """Return ``(sd-cli, environment)`` only if the build, device and lease agree."""
    configured = os.environ.get("MEDIA_FORGE_NATIVE_VULKAN_RUNTIME_ROOT")
    if not configured:
        raise ValueError("the native Vulkan runtime is not configured")
    root = Path(configured).resolve(strict=True)
    executable = (root / "build/bin/sd-cli").resolve(strict=True)
    profile_path = (root / "runtime.json").resolve(strict=True)
    if not executable.is_relative_to(root) or not profile_path.is_relative_to(root):
        raise ValueError("the native Vulkan runtime escapes its root")
    profile = json.loads(profile_path.read_text())
    if profile.get("commit") != expected_commit or profile.get("backend") != "vulkan":
        raise ValueError("the native Vulkan runtime has the wrong version or backend")
    index = profile.get("vulkan_device_index")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < 32:
        raise ValueError("the native Vulkan runtime has no verified device mapping")
    broker_device = profile.get("broker_device_id")
    if not isinstance(broker_device, str) or not broker_device or os.environ.get("MEDIA_FORGE_GPU_DEVICE_ID") != broker_device:
        raise ValueError("the native Vulkan device does not match the granted GPU")
    if not os.access(executable, os.X_OK):
        raise ValueError("the native Vulkan runtime is not executable")
    with executable.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != profile.get("binary_sha256"):
        raise ValueError("the native Vulkan runtime checksum does not match")
    environment = os.environ.copy()
    environment["GGML_VK_VISIBLE_DEVICES"] = str(index)
    devices = subprocess.run(
        [str(executable), "--list-devices"], env=environment,
        capture_output=True, text=True, check=False, timeout=30,
    )
    expected = "Vulkan0\t" + str(profile.get("device_name", ""))
    if devices.returncode or expected not in devices.stdout.splitlines():
        raise ValueError("the configured Vulkan device is unavailable or changed")
    return executable, environment


def runtime_profile() -> dict:
    """The configured runtime's ``runtime.json``; call only after ``verified_runtime``."""
    root = Path(os.environ["MEDIA_FORGE_NATIVE_VULKAN_RUNTIME_ROOT"]).resolve(strict=True)
    return json.loads((root / "runtime.json").read_text())


def contained_file(model_path: Path, relative: str, *, label: str) -> Path:
    """Resolve a declared weight, refusing anything outside the model repository."""
    resolved = (Path(model_path) / relative).resolve(strict=True)
    boundary = Path(model_path).parent.parent.resolve(strict=True)
    if not resolved.is_relative_to(boundary) or not resolved.is_file():
        raise ValueError(f"{label} weight is outside its model repository")
    return resolved


def run_child(command: list[str], environment: dict[str, str]) -> subprocess.CompletedProcess:
    """Run ``sd-cli`` so that it cannot outlive its owning worker (Linux PDEATHSIG)."""
    return subprocess.run(
        [sys.executable, str(_CHILD), str(os.getpid()), *command],
        capture_output=True, env=environment, check=False,
    )
