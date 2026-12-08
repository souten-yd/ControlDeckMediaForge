"""2D スプライト・アニメの要求の型（契約: docs/design-game-asset-authoring.md §8.3）。

MCP の入力 JSON Schema（schemas/sprite-*.json）と同じ形。追加のみ・破壊的変更は version を上げる。
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

OutputKind = Literal["png", "sheet", "gif", "apng", "rgb565"]
ASSET_ID = re.compile(r"asset_[0-9a-f]{32}")
NAME = r"^[A-Za-z0-9 _.-]+$"


class SpriteSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    size: int = Field(default=32, ge=8, le=256, strict=True)
    canvas_height: int | None = Field(default=None, ge=8, le=256, strict=True)
    margin: int = Field(default=1, ge=0, le=16, strict=True)
    grid_pitch: float | None = Field(default=None, ge=0, le=48, allow_inf_nan=False)
    palette: str | list[str] | None = None
    colors: int = Field(default=16, ge=2, le=255, strict=True)
    dither: Literal["none", "floyd", "bayer"] = "none"
    outline: str | None = Field(default=None, max_length=7)
    anchor: Literal["foot", "center"] = "foot"
    resample: Literal["box", "nearest"] = "box"
    remove_background: bool = True


class AnimationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag: str = Field(default="anim", min_length=1, max_length=40, pattern=NAME)
    fps: int = Field(default=8, ge=1, le=60, strict=True)
    loop: bool = True
    columns: int | None = Field(default=None, ge=1, le=32, strict=True)
    align: Literal["foot", "none"] = "foot"
    direction: Literal["forward", "reverse", "pingpong"] = "forward"


class SpritePostprocessRequest(BaseModel):
    """Make existing image Assets into game-ready pixel art (one image = a still sprite, several = animation frames)."""

    model_config = ConfigDict(extra="forbid")

    asset_ids: list[str] = Field(min_length=1, max_length=256)
    name: str = Field(default="sprite", min_length=1, max_length=60, pattern=NAME)
    sprite: SpriteSettings = Field(default_factory=SpriteSettings)
    animation: AnimationSettings = Field(default_factory=AnimationSettings)
    outputs: list[OutputKind] | None = Field(default=None, max_length=5)

    @model_validator(mode="after")
    def valid_assets(self) -> "SpritePostprocessRequest":
        if any(not ASSET_ID.fullmatch(a) for a in self.asset_ids):
            raise ValueError("asset_ids must be Media Forge asset ids")
        return self

    def effective_outputs(self) -> list[str]:
        if self.outputs:
            return list(dict.fromkeys(self.outputs))
        return ["png"] if len(self.asset_ids) == 1 else ["sheet", "gif"]


class SpriteVfxRequest(BaseModel):
    """Render a procedural effect (explosion, fire, magic...) as pixel-art frames. CPU only, no model, same input = same pixels."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    list_only: bool = Field(default=False, alias="list")
    find: str | None = Field(default=None, min_length=1, max_length=64)
    preset: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    source: dict | None = None
    size: list[int] | None = Field(default=None, min_length=2, max_length=2)
    frames: int | None = Field(default=None, ge=1, le=128, strict=True)
    name: str = Field(default="vfx", min_length=1, max_length=60, pattern=NAME)
    sprite: SpriteSettings | None = None
    animation: AnimationSettings = Field(default_factory=AnimationSettings)
    outputs: list[OutputKind] | None = Field(default=None, max_length=5)

    @model_validator(mode="after")
    def one_source(self) -> "SpriteVfxRequest":
        if self.list_only:
            return self
        if (self.preset is None) == (self.source is None):
            raise ValueError("give exactly one of preset or source (or list=true)")
        if self.size is not None and not all(1 <= v <= 256 for v in self.size):
            raise ValueError("size must be [width, height] within 1..256")
        return self

    def effective_outputs(self, frame_count: int) -> list[str]:
        if self.outputs:
            return list(dict.fromkeys(self.outputs))
        return ["png"] if frame_count == 1 else ["sheet", "gif"]
