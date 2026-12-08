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

The transformer is 32.5 GB in bf16 and the Qwen3-VL-8B encoder 17.5 GB. On a 32 GB card the
default is `cpu_offload` (whole components move to VRAM one at a time), optionally with
int8 weights through optimum-quanto, the same switch the Klein adapter exposes.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PIL import Image

from .base import ImageEditRequest, ImageGenerationRequest, ImageGenerationResult

MAX_REFERENCES = 6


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
        self.pipeline: Any | None = None
        self.load_sec: float | None = None
        self.last_generation_sec: float | None = None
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
        if self.device_mode == "cpu_offload":
            pipeline.enable_model_cpu_offload()
        else:
            pipeline.to("cuda")
        pipeline.set_progress_bar_config(disable=True)
        torch.cuda.synchronize()
        self.placement = {
            "component_devices": {"text_encoder": "cpu_offload" if self.device_mode == "cpu_offload" else "cuda",
                                  "transformer": "cpu_offload" if self.device_mode == "cpu_offload" else "cuda",
                                  "vae": "cpu_offload" if self.device_mode == "cpu_offload" else "cuda"},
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
        import torch

        self.load()
        assert self.pipeline is not None
        images = [self._open(path, "reference") for path in paths]
        generator = torch.Generator(device="cpu").manual_seed(request.seed)
        started = time.perf_counter()
        try:
            result = self.pipeline(
                images=images, prompt=request.prompt, negative_prompt=self.negative_prompt or None,
                height=request.height, width=request.width, num_inference_steps=request.steps,
                guidance_scale=self.guidance_scale, generator=generator,
            )
            image = result.images[0].convert("RGBA")
        finally:
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
        self.last_generation_sec = time.perf_counter() - started
        request.output_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        image.save(request.output_path, format="PNG")
        return ImageGenerationResult(output_path=request.output_path, seed=request.seed)
