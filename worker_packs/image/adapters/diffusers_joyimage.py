"""JoyAI-Image-Edit-Plus (16B MMDiT, Apache-2.0) through Diffusers on ROCm.

Why Diffusers and not stable-diffusion.cpp/Vulkan: JoyImageEditPlusPipeline is in the
released Diffusers (0.43, PR #14032). stable-diffusion.cpp has no JoyImage architecture
and no open PR, so a Vulkan path would be a new 40-layer double-stream MMDiT, its Qwen3-VL
multi-image conditioner and a numerics check against this very pipeline; the ComfyUI
INT8-convrot files fall back to CPU on Vulkan (`docs/guides/int8_convrot.md`). The design
note records the comparison (`docs/design-sprite-forge-diffusion.md`).

Scope: multi-reference editing only (one to six reference images). Mask-protected edits,
outpainting and erasing already have FLUX.2 Klein paths; this adapter refuses them instead
of approximating, so there is no second route for the same job.

The transformer is 32.5 GB in bf16 and the Qwen3-VL-8B encoder 17.5 GB. `cpu_offload` has two
shapes (measured on the R9700, 1024x1024, 2026-12-10, `docs/implementation-status.md`):

- default, bf16 + sequential offload (layers stream to VRAM): VRAM 9.4 GiB, RAM 49 GB, 4 steps 53 s.
- int8 weights (optimum-quanto) + model offload (whole components move): VRAM 28.8 GiB, RAM 64 GB,
  the same speed and the same pictures. Chosen by `transformer_quantization="int8"`.

Two failures were measured and are guarded here, both silent without the guard:

1. The Wan VAE conv3d hangs 7-9 minutes in MIOpen on the first picture. cuDNN/MIOpen is switched off
   only around VAE encode/decode and restored afterwards (switching it off everywhere makes the
   transformer step more than 10x slower).
2. Some output sizes give noise with no exception and no NaN (736 half broken, 768 pure noise;
   512/640/704/1024 are fine). Output sizes are snapped to a verified bucket, anything else is refused,
   and a denoising run whose latent std does not fall is failed instead of saved.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from PIL import Image

from .base import ImageEditRequest, ImageGenerationRequest, ImageGenerationResult

MAX_REFERENCES = 6

# Output sides that were run end to end and gave a picture (square only; other aspect ratios are not
# measured). 736 is half broken and 768 is noise, so they are not in the set. A side within
# SNAP_TOLERANCE of a verified size is moved to it; anything else is refused.
VERIFIED_SIZES = (512, 640, 704, 1024)
SNAP_TOLERANCE = 32

# Per-step latent std: a healthy run falls from about 0.85 to 0.64-0.77; a broken size stays at
# 0.83-0.86. At the last step a std at or above this value means the denoising did not progress.
# Fewer steps than MIN_STEPS_FOR_STAGNATION do not move far enough to tell the two apart.
STAGNATION_STD = 0.83
MIN_STEPS_FOR_STAGNATION = 4


class JoyAIOutputSizeError(ValueError):
    """The requested output size is not one of the verified buckets."""


class JoyAIStagnationError(RuntimeError):
    """The denoising latents did not settle: the picture would be noise."""


def snap_output_size(width: int, height: int) -> tuple[int, int]:
    """Move a requested size to a verified bucket, or refuse it."""

    def snap(value: int) -> int | None:
        nearest = min(VERIFIED_SIZES, key=lambda size: abs(size - value))
        return nearest if abs(nearest - value) <= SNAP_TOLERANCE else None

    snapped = (snap(width), snap(height))
    if None in snapped or snapped[0] != snapped[1]:
        raise JoyAIOutputSizeError(
            f"JoyAI output {width}x{height} is not a verified size; use a square of "
            + ", ".join(str(size) for size in VERIFIED_SIZES)
        )
    return snapped[0], snapped[1]  # type: ignore[return-value]


def check_denoising(stds: list[float], steps: int) -> None:
    """Fail a run whose per-step latent std never came down (see STAGNATION_STD)."""
    if steps < MIN_STEPS_FOR_STAGNATION or not stds:
        return
    if stds[-1] >= STAGNATION_STD:
        raise JoyAIStagnationError(
            f"JoyAI latents did not settle (std {stds[-1]:.3f} >= {STAGNATION_STD} at the last step); "
            "the output would be noise, so it was discarded"
        )


@contextmanager
def cudnn_disabled(cudnn: Any):
    """Switch cuDNN/MIOpen off for the block and restore the previous value, also on an exception."""
    previous = cudnn.enabled
    cudnn.enabled = False
    try:
        yield
    finally:
        cudnn.enabled = previous


def guard_vae(vae: Any, cudnn: Any) -> None:
    """Wrap VAE encode/decode in `cudnn_disabled` (Wan VAE conv3d hangs in MIOpen for 7-9 minutes)."""
    for name in ("encode", "decode"):
        original = getattr(vae, name)

        def guarded(*args: Any, __original: Any = original, **kwargs: Any) -> Any:
            with cudnn_disabled(cudnn):
                return __original(*args, **kwargs)

        setattr(vae, name, guarded)


class DiffusersJoyImageEditPlusAdapter:
    def __init__(
        self,
        model_path: Path,
        *,
        device_mode: str = "cpu_offload",
        disable_mmap: bool = False,
        text_encoder_quantization: str = "none",
        transformer_quantization: str = "none",
        guidance_scale: float = 4.0,
        negative_prompt: str = "",
        **_options: object,
    ) -> None:
        if device_mode not in {"full_device", "cpu_offload"}:
            raise ValueError("JoyAI supports full_device or cpu_offload only")
        if text_encoder_quantization not in {"none", "int8"} or transformer_quantization not in {"none", "int8"}:
            raise ValueError("unsupported JoyAI quantization")
        self.model_path = Path(model_path).resolve(strict=True)
        self.device_mode = device_mode
        self.disable_mmap = disable_mmap
        self.text_encoder_quantization = text_encoder_quantization
        self.transformer_quantization = transformer_quantization
        self.guidance_scale = guidance_scale
        self.negative_prompt = negative_prompt
        # bf16 streams layers (9.4 GiB VRAM); int8 weights cannot, so they move whole components.
        quantized = "int8" in (text_encoder_quantization, transformer_quantization)
        self.offload_shape = "model" if quantized else "sequential"
        self.pipeline: Any | None = None
        self.load_sec: float | None = None
        self.last_generation_sec: float | None = None
        self.last_latent_std: float | None = None
        self.placement: dict[str, Any] = {}

    @property
    def torch_device(self) -> str:
        return "cuda"

    @staticmethod
    def _quantize(module: Any) -> None:
        from optimum.quanto import freeze, qint8, quantize

        quantize(module, weights=qint8)
        freeze(module)

    def load(self) -> None:
        if self.pipeline is not None:
            return
        import torch
        from diffusers import JoyImageEditPlusPipeline

        started = time.perf_counter()
        pipeline = JoyImageEditPlusPipeline.from_pretrained(
            self.model_path, torch_dtype=torch.bfloat16, local_files_only=True,
            disable_mmap=self.disable_mmap,
        )
        if self.transformer_quantization == "int8":
            self._quantize(pipeline.transformer)
        if self.text_encoder_quantization == "int8":
            self._quantize(pipeline.text_encoder)
        guard_vae(pipeline.vae, torch.backends.cudnn)
        if self.device_mode == "cpu_offload":
            if self.offload_shape == "sequential":
                pipeline.enable_sequential_cpu_offload()
            else:
                pipeline.enable_model_cpu_offload()
        else:
            pipeline.to("cuda")
        pipeline.set_progress_bar_config(disable=True)
        torch.cuda.synchronize()
        self.placement = {
            "component_devices": {"text_encoder": "cpu_offload" if self.device_mode == "cpu_offload" else "cuda",
                                  "transformer": "cpu_offload" if self.device_mode == "cpu_offload" else "cuda",
                                  "vae": "cpu_offload" if self.device_mode == "cpu_offload" else "cuda"},
            "offload_shape": self.offload_shape if self.device_mode == "cpu_offload" else "none",
            "device_maps": {}, "offload_hooks": [], "non_gpu_devices": {}, "non_gpu_map_targets": [],
        }
        self.pipeline = pipeline
        self.load_sec = time.perf_counter() - started

    @staticmethod
    def _open(path: Path, label: str) -> Image.Image:
        try:
            with Image.open(path) as opened:
                opened.load()
                return opened.convert("RGB")
        except (OSError, SyntaxError) as exc:
            raise ValueError(f"{label} image is not decodable") from exc

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        # An edit model has no text-to-image mode worth routing to; Anima and Klein do that.
        raise ValueError("JoyAI-Image-Edit-Plus only edits reference images")

    def edit(self, request: ImageEditRequest) -> ImageGenerationResult:
        if request.strict_edit or request.mask_path is not None or request.edit_mode not in {"reference", "multi_reference"}:
            raise ValueError("JoyAI supports reference editing only")
        paths = [request.source_path, *request.reference_paths]
        if not 1 <= len(paths) <= MAX_REFERENCES:
            raise ValueError("JoyAI requires one to six reference images")
        if request.width % 16 or request.height % 16:
            raise ValueError("JoyAI output dimensions must be multiples of 16")
        width, height = snap_output_size(request.width, request.height)
        import torch

        self.load()
        assert self.pipeline is not None
        images = [self._open(path, "reference") for path in paths]
        generator = torch.Generator(device="cpu").manual_seed(request.seed)
        stds: list[float] = []

        def observe(_pipeline: Any, _step: int, _timestep: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
            stds.append(float(kwargs["latents"].float().std()))
            return kwargs

        started = time.perf_counter()
        try:
            result = self.pipeline(
                images=images, prompt=request.prompt, negative_prompt=self.negative_prompt or None,
                height=height, width=width, num_inference_steps=request.steps,
                guidance_scale=self.guidance_scale, generator=generator,
                callback_on_step_end=observe, callback_on_step_end_tensor_inputs=["latents"],
            )
            check_denoising(stds, request.steps)
            image = result.images[0].convert("RGBA")
        finally:
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
        self.last_generation_sec = time.perf_counter() - started
        self.last_latent_std = stds[-1] if stds else None
        request.output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        image.save(request.output_path, format="PNG")
        return ImageGenerationResult(output_path=request.output_path, seed=request.seed, width=width, height=height)
