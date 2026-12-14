"""2D スプライト・アニメの要求の型（契約: docs/design-game-asset-authoring.md §8.3）。

MCP の入力 JSON Schema（schemas/sprite-*.json）と同じ形。追加のみ・破壊的変更は version を上げる。
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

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
    # 出力の色を輝度で段に割り当てて塗り替える（暗い→明るい）。世界のパレットへ 1 回で揃える。
    ramp: list[Annotated[str, Field(pattern=r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")]] | None = Field(
        default=None, min_length=2, max_length=16)

    @property
    def is_autotile(self) -> bool:
        return isinstance(self.source, dict) and self.source.get("format") == "pixelforge-autotile"

    @model_validator(mode="after")
    def one_source(self) -> "SpriteVfxRequest":
        if self.list_only:
            return self
        if (self.preset is None) == (self.source is None):
            raise ValueError("give exactly one of preset or source (or list=true)")
        if self.is_autotile and (self.ramp is not None or self.size is not None or self.frames is not None):
            raise ValueError("an autotile source takes no ramp, size or frames (colors and tile are in the source)")
        if self.size is not None and not all(1 <= v <= 256 for v in self.size):
            raise ValueError("size must be [width, height] within 1..256")
        return self

    def effective_outputs(self, frame_count: int) -> list[str]:
        if self.outputs:
            return list(dict.fromkeys(self.outputs))
        if self.is_autotile:
            return ["sheet"]  # タイル 47 種 x 変種を GIF で動かしても意味が無い
        return ["png"] if frame_count == 1 else ["sheet", "gif"]


class SpriteModelRequest(BaseModel):
    """SpriteKiln: draw a character or machine written as a YAML 3D model into 8-direction (or side-view) pixel art.
    CPU only, no model, same input = same pixels."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["validate", "render", "review", "schema", "examples", "compare"]
    yaml: str | None = Field(default=None, max_length=128 * 1024)
    directions: list[Literal["s", "se", "e", "ne", "n", "nw", "w", "sw"]] | None = Field(default=None, min_length=1, max_length=8)
    animations: list[str] | None = Field(default=None, min_length=1, max_length=24)
    size: int | None = Field(default=None, ge=8, le=256, strict=True)
    draft: bool = False
    name: str | None = Field(default=None, min_length=1, max_length=60, pattern=NAME)
    topic: str | None = Field(default=None, max_length=40)
    example: str | None = Field(default=None, max_length=60)
    outputs: list[OutputKind] | None = Field(default=None, max_length=5)
    # op=compare: 参照画像（asset）とモデルの描画を並べる。比率の補正（人型の正面図向け）は既定で入る。
    reference_asset_id: str | None = Field(default=None, pattern=r"^asset_[0-9a-f]{32}$")
    direction: Literal["s", "se", "e", "ne", "n", "nw", "w", "sw"] = "e"
    frame: int | None = Field(default=None, ge=0, le=999, strict=True)
    pitch_correction: bool = True

    @model_validator(mode="after")
    def needs(self) -> "SpriteModelRequest":
        if self.op in ("validate", "render", "review", "compare") and not (self.yaml and self.yaml.strip()):
            raise ValueError(f"{self.op} needs yaml")
        if self.op == "compare" and not self.reference_asset_id:
            raise ValueError("compare needs reference_asset_id")
        if self.op == "compare" and self.animations and len(self.animations) != 1:
            raise ValueError("compare takes at most one animation")
        if self.animations and any(not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", a) for a in self.animations):
            raise ValueError("animation names must be plain names")
        return self

    def effective_outputs(self) -> list[str]:
        if self.outputs:
            return list(dict.fromkeys(self.outputs))
        return ["sheet", "gif"]


ANIMATE_ACTIONS = ("idle", "walk", "run", "attack", "hit", "die", "explode", "custom",
                   "bob", "bounce", "breathe", "shake", "flash")


class SpriteGenerateRequest(BaseModel):
    """Draw one pixel-art sprite from text, or the same character facing 4 or 8 directions."""

    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    kind: Literal["sprite", "turnaround", "variant"] = "sprite"
    # 何を描くか。既定 character は従来の「人物 1 体・全身」。物・効果は object / effect（AI-017）。
    subject: Literal["character", "object", "effect", "ship"] = "character"
    # kind=variant（差分の版）: base_asset_id の「region_prompt で指した部分だけ」を prompt の指示で描き直す。
    # 部分は SAM 3（文で検出・CPU）でマスクにし、描き直しがマスクの外へ漏れても元の画素へ戻す。
    region_prompt: str | None = Field(default=None, min_length=1, max_length=200)
    mask_grow: int = Field(default=2, ge=0, le=32, strict=True)
    region_threshold: float = Field(default=0.3, ge=0.05, le=0.95)
    directions: Literal[4, 8] = 4
    mirror_left: bool = True
    seed: int = Field(default=42, ge=0, le=2**31 - 1, strict=True)
    base_asset_id: str | None = Field(default=None, pattern=r"^asset_[0-9a-f]{32}$")
    enhance_prompt: bool = False
    generation_size: int = Field(default=1024, ge=256, le=1024, strict=True, multiple_of=16)
    name: str = Field(default="sprite", min_length=1, max_length=60, pattern=NAME)
    sprite: SpriteSettings = Field(default_factory=SpriteSettings)
    outputs: list[OutputKind] | None = Field(default=None, max_length=5)

    @model_validator(mode="after")
    def variant_needs_base_and_region(self) -> "SpriteGenerateRequest":
        if self.kind == "variant" and (not self.base_asset_id or not self.region_prompt):
            raise ValueError("kind=variant needs base_asset_id and region_prompt")
        if self.kind != "variant" and self.region_prompt is not None:
            raise ValueError("region_prompt is only for kind=variant")
        if self.kind == "turnaround" and self.subject != "character":
            raise ValueError("kind=turnaround draws a character; subject must be character")
        return self


class SpriteAnimateRequest(BaseModel):
    """Make the frames of an action (walk, attack, idle...) from one base sprite and assemble the sheet."""

    model_config = ConfigDict(extra="forbid")

    base_asset_id: str = Field(pattern=r"^asset_[0-9a-f]{32}$")
    # 基準の絵が何か（media.sprite.generate の subject と同じ）。物・効果なら合わせる。
    subject: Literal["character", "object", "effect", "ship"] = "character"
    action: Literal["idle", "walk", "run", "attack", "hit", "die", "explode", "custom",
                    "bob", "bounce", "breathe", "shake", "flash"] = "idle"
    description: str = Field(default="", max_length=500)
    frames: int | None = Field(default=None, ge=2, le=16, strict=True)
    # action=custom のコマごとの姿勢（1 コマ 1 文）。コマ数は個数で決まる。
    poses: list[Annotated[str, Field(min_length=1, max_length=500)]] | None = Field(default=None, min_length=2, max_length=16)
    seed: int = Field(default=42, ge=0, le=2**31 - 1, strict=True)
    generation_size: int = Field(default=1024, ge=256, le=1024, strict=True, multiple_of=16)
    name: str = Field(default="anim", min_length=1, max_length=60, pattern=NAME)
    sprite: SpriteSettings = Field(default_factory=SpriteSettings)
    animation: AnimationSettings = Field(default_factory=AnimationSettings)
    outputs: list[OutputKind] | None = Field(default=None, max_length=5)
    # 被弾・ダメージ版のように、基準へ重ねて差し替える絵のとき true。基準と同じ縮尺で整え、
    # 外接矩形の中心を整数画素で合わせ、1px 以内でなければ検査が不合格にする。
    align_to_base: bool = False

    @model_validator(mode="after")
    def custom_needs_description(self) -> "SpriteAnimateRequest":
        if self.poses is not None and self.action != "custom":
            raise ValueError("poses is only for action=custom (other actions have their own poses)")
        if self.action == "custom":
            if self.poses is None:
                if self.frames is not None:
                    raise ValueError("action=custom with frames needs the pose of every frame: "
                                     "custom はコマごとの姿勢を poses で渡す（frames だけでは 1 コマしか作れない）")
                if not self.description.strip():
                    raise ValueError("action=custom needs a description of the pose")
            else:
                if any(not pose.strip() for pose in self.poses):
                    raise ValueError("poses must not contain blank entries")
                if self.frames is not None and self.frames != len(self.poses):
                    raise ValueError("frames must equal the number of poses (or be left out)")
        return self
