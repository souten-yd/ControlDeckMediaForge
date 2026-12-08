"""Anima (CircleStone Labs, 2B) through the pinned Vulkan stable-diffusion.cpp build.

Anima is a Cosmos-Predict2 style DiT with a Qwen3-0.6B text encoder and the Qwen-Image
VAE. stable-diffusion.cpp has supported it since long before the pinned commit
(`docs/models/anima.md`), so this adapter adds no new native code: it reuses the build
that already runs Qwen-Image-2.1 (`runtimes/stable-diffusion-vulkan/README.md`).

One repository holds both checkpoints. The step count selects the variant, because the
two are not interchangeable at any other setting:

* Turbo v1.1 (distilled): CFG 1, 8 to 12 steps (upstream `docs/models/anima.md`).
* Base v1.0: CFG about 4, 28 steps. Base is the checkpoint LoRAs are trained on.

The license is non-commercial (CircleStone Labs Non-Commercial License v1.2). Outputs may
be used commercially; the weights may not be used for a production service. The worker
therefore never publishes the weights, and the catalog marks the model as gated.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from PIL import Image

from .base import ImageEditRequest, ImageGenerationRequest, ImageGenerationResult
from .native_vulkan import contained_file, run_child, runtime_profile, verified_runtime


class NativeAnimaAdapter:
    # Same build as Qwen-Image-2.1: one runtime, not two.
    RUNTIME_COMMIT = "6dcb5bbd4278aa8f6d851f7515e87555f8e757b7"
    TURBO = "split_files/diffusion_models/anima-turbo-v1.1.safetensors"
    BASE = "split_files/diffusion_models/anima-base-v1.0.safetensors"
    TEXT_ENCODER = "split_files/text_encoders/qwen_3_06b_base.safetensors"
    VAE = "split_files/vae/qwen_image_vae.safetensors"
    # The largest step count that still means "distilled". Above it, Base is used.
    TURBO_MAX_STEPS = 12
    TURBO_CFG = 1.0
    # Admission floor measured on the R9700 (Vulkan, 1024x1024, flash attention):
    # peak VRAM 15972 MiB for Turbo 8/4 steps and Base 28 steps alike (weights
    # 5.2 GiB; the rest is compute buffers). 16 GiB.
    MIN_VRAM_BYTES = 16 * 1024**3
    MAX_LORAS = 4
    # Pose control (xihye/Anima-Control-Pose) needs the patched sd-cli. The adapter file
    # sits in the model folder; the runtime must declare exactly this patch.
    POSE_ADAPTER = "control/anima_pose_preview2.safetensors"
    POSE_PATCH = "anima-control-6dcb5bb.patch"
    POSE_PATCH_SHA256 = "f0abdcd16b0281dd96c8cc9d30a6f65d02e7e888b8e252e33fc10eb563d50f1b"

    def __init__(
        self, model_path: Path, *, device_mode: str = "full_device",
        disable_mmap: bool = False, guidance_scale: float = 4.0,
        negative_prompt: str = "", **_options: object,
    ) -> None:
        if device_mode == "cpu":
            raise ValueError("Anima native generation requires a Vulkan GPU lease")
        self.model_path = Path(model_path)
        self.disable_mmap = disable_mmap
        self.guidance_scale = guidance_scale
        self.negative_prompt = negative_prompt
        self.load_sec = 0.0
        self.last_generation_sec: float | None = None
        self._applied_loras: list[tuple[str, float]] = []
        self._lora_paths: list[tuple[Path, float]] = []
        self.quantization_metrics = {
            "text_encoder_quantization": "none.bf16",
            "transformer_quantization": "none.bf16",
        }
        self.placement: dict[str, object] = {
            "component_devices": {"text_encoder": "Vulkan0", "diffusion": "Vulkan0", "vae": "Vulkan0"},
            "device_maps": {}, "offload_hooks": [],
            "non_gpu_devices": {}, "non_gpu_map_targets": [],
        }

    @property
    def runtime_version(self) -> str:
        return self.RUNTIME_COMMIT

    def load(self) -> None:
        """Nothing is held in this process; every sd-cli exits after its image."""

    def apply_loras(self, requested: list[dict]) -> list[str]:
        """Remember the LoRAs; sd-cli applies them from the prompt tag at run time."""
        if len(requested) > self.MAX_LORAS:
            raise ValueError("too many LoRAs for native Anima")
        self._lora_paths = [(Path(item["path"]), float(item["weight"])) for item in requested]
        self._applied_loras = [(str(path), weight) for path, weight in self._lora_paths]
        return [f"lora{index}" for index in range(len(self._lora_paths))]

    @staticmethod
    def variant_for(steps: int) -> str:
        return "turbo" if steps <= NativeAnimaAdapter.TURBO_MAX_STEPS else "base"

    def _model_file(self, relative: str) -> Path:
        return contained_file(self.model_path, relative, label="native Anima")

    def _lora_directory(self, work: Path, pose_adapter: Path | None = None) -> tuple[Path | None, str]:
        """Expose the chosen LoRAs to sd-cli under fixed names inside the job's work folder.

        The pose adapter also carries a rank-16 LoRA half, applied as ``pose``."""
        if not self._lora_paths and pose_adapter is None:
            return None, ""
        directory = work / "loras"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        tags = []
        if pose_adapter is not None:
            link = directory / "pose.safetensors"
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(pose_adapter.resolve(strict=True))
            tags.append("<lora:pose:1>")
        for index, (path, weight) in enumerate(self._lora_paths):
            link = directory / f"lora{index}.safetensors"
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(path.resolve(strict=True))
            tags.append(f"<lora:lora{index}:{weight:g}>")
        return directory, " " + " ".join(tags)

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        if len(request.reference_paths) > 1:
            raise ValueError("native Anima accepts one pose skeleton image")
        if (not 512 <= request.width <= 1536 or not 512 <= request.height <= 1536
                or request.width % 16 or request.height % 16):
            raise ValueError("native Anima dimensions must be multiples of 16 within 512..1536")
        budget = int(os.environ.get("MEDIA_FORGE_VRAM_BUDGET_BYTES", "0"))
        if budget < self.MIN_VRAM_BYTES:
            raise ValueError("native Anima generation requires an admitted VRAM budget")
        turbo = self.variant_for(request.steps) == "turbo"
        executable, environment = self._runtime()
        pose_adapter: Path | None = None
        if request.reference_paths:
            pose_adapter = self._pose_control(request, environment)
        command = [
            str(executable), "-M", "img_gen",
            "--diffusion-model", str(self._model_file(self.TURBO if turbo else self.BASE)),
            "--llm", str(self._model_file(self.TEXT_ENCODER)),
            "--vae", str(self._model_file(self.VAE)),
        ]
        request.output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lora_dir, lora_tags = self._lora_directory(request.output_path.parent, pose_adapter)
        command.extend((
            "--backend", "Vulkan0", "--max-vram", str((budget - 512 * 1024**2) / 1024**3),
            "--diffusion-fa", "--cfg-scale", str(self.TURBO_CFG if turbo else self.guidance_scale),
            "--sampling-method", "euler", "--steps", str(request.steps),
            "-W", str(request.width), "-H", str(request.height), "--seed", str(request.seed),
            "-t", "4", "--prompt", request.prompt + lora_tags, "--output", str(request.output_path),
        ))
        if lora_dir is not None:
            command.extend(("--lora-model-dir", str(lora_dir)))
        if pose_adapter is not None:
            command.extend(("--control-image", str(request.reference_paths[0]), "--control-strength", "1.0"))
        if self.negative_prompt and not turbo:
            # CFG 1 ignores the negative prompt; passing it only costs a second pass.
            command.extend(("--negative-prompt", self.negative_prompt))
        if not self.disable_mmap:
            command.append("--mmap")
        started = time.perf_counter()
        completed = run_child(command, environment)
        self.last_generation_sec = time.perf_counter() - started
        if completed.returncode != 0 or not request.output_path.is_file():
            raise ValueError(f"native Anima generation failed (exit {completed.returncode})")
        with Image.open(request.output_path) as opened:
            opened.load()
            if opened.format != "PNG" or opened.mode not in {"RGB", "RGBA"} or opened.size != (request.width, request.height):
                raise ValueError("native Anima returned an invalid image")
        return ImageGenerationResult(request.output_path, request.seed)

    def _pose_control(self, request: ImageGenerationRequest, environment: dict[str, str]) -> Path:
        """Admit a pose skeleton only on the patched runtime; never ignore it silently."""
        profile = runtime_profile()
        if (profile.get("patch") != self.POSE_PATCH
                or profile.get("patch_sha256") != self.POSE_PATCH_SHA256):
            raise ValueError("native Anima pose control needs the patched Anima runtime")
        try:
            adapter = self._model_file(self.POSE_ADAPTER)
        except FileNotFoundError as exc:
            raise ValueError("native Anima pose control needs the pose adapter file in the model folder") from exc
        skeleton = request.reference_paths[0]
        with Image.open(skeleton) as opened:
            if opened.size != (request.width, request.height):
                raise ValueError("the pose skeleton image must match the output size")
        environment["SD_ANIMA_CONTROL_EMBEDDER"] = str(adapter)
        return adapter

    def _runtime(self) -> tuple[Path, dict[str, str]]:
        return verified_runtime(self.RUNTIME_COMMIT)

    def edit(self, request: ImageEditRequest) -> ImageGenerationResult:
        # Editing already has two paths (FLUX.2 Klein, JoyAI). Anima does not add a third.
        raise ValueError("native Anima does not edit images")
