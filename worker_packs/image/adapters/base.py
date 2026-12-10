from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class ImageGenerationRequest:
    prompt: str
    width: int
    height: int
    steps: int
    seed: int
    output_path: Path
    reference_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class ImageGenerationResult:
    output_path: Path
    seed: int
    # 出力の大きさを要求から変えた adapter（JoyAI の bucket 寄せ）が、実際の大きさを返す。
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class ImageEditRequest:
    prompt: str
    source_path: Path
    mask_path: Path | None
    width: int
    height: int
    steps: int
    seed: int
    output_path: Path
    strict_edit: bool
    edit_mode: str = "reference"
    reference_paths: tuple[Path, ...] = ()
    fit_reference_to_output: bool = False


class ImageAdapter(Protocol):
    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult: ...

    def edit(self, request: ImageEditRequest) -> ImageGenerationResult: ...
