"""Qwen-Image-2.1 through a separately pinned, local Vulkan sd.cpp build."""

from __future__ import annotations

import os
import time
from pathlib import Path

from PIL import Image

from .native_vulkan import contained_file, run_child, verified_runtime
from .base import ImageEditRequest, ImageGenerationRequest, ImageGenerationResult


class NativeQwenImage21Adapter:
    RUNTIME_COMMIT = "6dcb5bbd4278aa8f6d851f7515e87555f8e757b7"
    FILES = (
        ("--diffusion-model", "qwen_image_2.1-Q8_0.gguf"),
        ("--llm", "Qwen3VL-8B-Instruct-Q4_K_M.gguf"),
        ("--vae", "vae/qwen_image_2.1_vae_bf16.safetensors"),
    )

    def __init__(
        self, model_path: Path, *, device_mode: str = "full_device",
        disable_mmap: bool = False, guidance_scale: float = 1.0,
        **_options: object,
    ) -> None:
        if device_mode == "cpu":
            raise ValueError("Qwen native generation requires a Vulkan GPU lease")
        self.model_path = Path(model_path)
        self.disable_mmap = disable_mmap
        self.guidance_scale = guidance_scale
        self.load_sec = 0.0
        self.last_generation_sec: float | None = None
        self.quantization_metrics = {
            "text_encoder_quantization": "gguf.q4_k_m",
            "transformer_quantization": "gguf.q8_0",
        }
        self.placement: dict[str, object] = {
            "component_devices": {"text_encoder": "Vulkan0", "diffusion": "Vulkan0", "vae": "Vulkan0"},
            "device_maps": {}, "offload_hooks": [],
            "non_gpu_devices": {}, "non_gpu_map_targets": [],
        }

    @property
    def runtime_version(self) -> str:
        return self.RUNTIME_COMMIT

    def _model_file(self, relative: str) -> Path:
        return contained_file(self.model_path, relative, label="native Qwen")

    def _runtime(self) -> tuple[Path, dict[str, str]]:
        return verified_runtime(self.RUNTIME_COMMIT)

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        if request.reference_paths:
            raise ValueError("native Qwen reference generation has not been accepted")
        if (not 256 <= request.width <= 1024 or not 256 <= request.height <= 1024
                or request.width % 32 or request.height % 32):
            raise ValueError("native Qwen dimensions must be multiples of 32 within 256..1024")
        budget = int(os.environ.get("MEDIA_FORGE_VRAM_BUDGET_BYTES", "0"))
        if budget < 19297214464 + 1024**3:
            raise ValueError("native Qwen generation requires an admitted VRAM budget")
        executable, environment = self._runtime()
        command = [str(executable), "-M", "img_gen"]
        for flag, relative in self.FILES:
            command.extend((flag, str(self._model_file(relative))))
        command.extend((
            "--backend", "Vulkan0", "--max-vram", str((budget - 512 * 1024**2) / 1024**3),
            "--diffusion-fa", "--cfg-scale", str(self.guidance_scale),
            "--sampling-method", "euler", "--steps", str(request.steps),
            "-W", str(request.width), "-H", str(request.height), "--seed", str(request.seed),
            "-t", "4", "--prompt", request.prompt, "--output", str(request.output_path),
        ))
        if not self.disable_mmap:
            command.append("--mmap")
        request.output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        started = time.perf_counter()
        completed = run_child(command, environment)
        self.last_generation_sec = time.perf_counter() - started
        if completed.returncode != 0 or not request.output_path.is_file():
            raise ValueError(f"native Qwen generation failed (exit {completed.returncode})")
        with Image.open(request.output_path) as opened:
            opened.load()
            if opened.format != "PNG" or opened.mode != "RGBA" or opened.size != (request.width, request.height):
                raise ValueError("native Qwen returned an invalid RGBA image")
        return ImageGenerationResult(request.output_path, request.seed)

    def edit(self, request: ImageEditRequest) -> ImageGenerationResult:
        raise ValueError("native Qwen editing has not been accepted")
