"""メカの動きの流れの要求と状態。

段の並びは固定: proxy → design → pick → animate → frames → sheet。
- proxy / frames / sheet は core の中の決定論の処理（GPU なし）。
- design（image.edit × 候補数）と animate（video.generate × 1）は既存の job を出す。
- pick は auto なら採点で最良を選び、confirm なら利用者が選ぶまで待つ。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .common import ACTIONS, SYSTEMS, TYPES

STAGES: tuple[str, ...] = ("proxy", "design", "pick", "animate", "frames", "sheet")
StageName = Literal["proxy", "design", "pick", "animate", "frames", "sheet"]
StageState = Literal["pending", "awaiting_pick", "running", "succeeded", "failed", "skipped"]
FlowState = Literal["running", "awaiting_pick", "succeeded", "failed", "canceled"]
System = Literal["far_future", "clockwork", "ancient"]
MechType = Literal["biped", "quad", "reverse"]
Action = Literal["idle", "walk", "attack", "walkAttack"]

assert set(SYSTEMS) == set(System.__args__) and set(TYPES) == set(MechType.__args__) and set(ACTIONS) == set(Action.__args__)  # type: ignore[attr-defined]


class MechFlowRequest(BaseModel):
    """メカ 1 機の「休み姿勢の絵 → 動きの動画 → スプライトシート・透過動画」を一続きで作る。

    系統（system）と型（mech_type）で機体の形と意匠が決まる。簡易図形の休み姿勢を画像編集で肉付けし
    （候補を作って 1 枚選ぶ）、選んだ絵を参照に、簡易図形の動きを手本にして動画を作り、背景を抜いてシートにする。

    mode="confirm" は、候補が揃ったところで止まり、`pick` で利用者が 1 枚選ぶまで待つ。
    mode="auto" は、簡易図形の輪郭との一致などの採点で最良の 1 枚を選んで進む。
    Host の身元のある start（エージェントの道具）は、サーバーの中の task が一定の間隔で最後（または pick の待ち）まで進める。
    それ以外の口（CLI・画面の API）は status を呼んだときに 1 歩進む。
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["media-forge.mech-flow@1"] = "media-forge.mech-flow@1"
    name: str = Field(min_length=1, max_length=120)
    system: System
    mech_type: MechType
    action: Action = "walk"
    mode: Literal["auto", "confirm"] = "confirm"
    candidates: int = Field(default=4, ge=1, le=4, strict=True)
    seed: int = Field(default=20261214, ge=0, le=2**31 - 100, strict=True)
    extra_prompt: str = Field(default="", max_length=500)


class MechFlowStage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StageName
    state: StageState = "pending"
    job_ids: list[str] = Field(default_factory=list, max_length=8)
    asset_ids: list[str] = Field(default_factory=list, max_length=8)
    # 段ごとの記録（採点・選んだ候補・コマ数など）。短い JSON だけ。
    data: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = Field(default=None, min_length=1, max_length=64)
    started_at: str | None = None
    finished_at: str | None = None
    attempts: int = Field(default=1, ge=1, le=8)


class MechFlow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["media-forge.mech-flow-state@1"] = "media-forge.mech-flow-state@1"
    id: str = Field(pattern=r"^mechflow_[0-9a-f]{32}$")
    owner: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=120)
    mode: Literal["auto", "confirm"]
    request: dict[str, Any]
    stages: list[MechFlowStage] = Field(min_length=len(STAGES), max_length=len(STAGES))
    # 名前 → asset id（rest・drive・labels・picked・video・frames・sheet・webm・apng・bundle）。
    outputs: dict[str, str] = Field(default_factory=dict)
    state: FlowState = "running"
    # Host の身元のある start（エージェントの道具）で始めた流れは、サーバーの中の task が裏で進める。
    # 再起動で task は消えるので、起動時に autorun かつ running の流れを「再開できない」にする（追加のみの項目）。
    autorun: bool = False
    host_job_id: str | None = Field(default=None, max_length=128)
    created_at: str
    updated_at: str

    @model_validator(mode="after")
    def stages_follow_the_fixed_order(self) -> "MechFlow":
        if [stage.name for stage in self.stages] != list(STAGES):
            raise ValueError("mech flow stages are out of order")
        return self

    def stage(self, name: str) -> MechFlowStage:
        return next(stage for stage in self.stages if stage.name == name)

    def current(self) -> MechFlowStage | None:
        for stage in self.stages:
            if stage.state in {"pending", "awaiting_pick", "running"}:
                return stage
        return None


def new_stages() -> list[MechFlowStage]:
    return [MechFlowStage(name=name) for name in STAGES]  # type: ignore[arg-type]


class MechFlowActionRequest(BaseModel):
    """流れを見る・候補を選ぶ・止める・失敗した段をやり直す。

    status は見るだけ（進められるなら 1 歩進む）。pick は confirm の流れが待っている候補を選ぶ
    （candidate は 0 始まり、または candidate_asset_id）。cancel は次の段を始めずに止め、走っている段の job も取り消す。
    retry は失敗した段だけやり直す（expected_stage に失敗した段の名前が要る）。
    """

    model_config = ConfigDict(extra="forbid")
    flow_id: str = Field(pattern=r"^mechflow_[0-9a-f]{32}$")
    action: Literal["status", "pick", "cancel", "retry"] = "status"
    candidate: int | None = Field(default=None, ge=0, le=3, strict=True)
    candidate_asset_id: str | None = Field(default=None, pattern=r"^asset_[0-9a-f]{32}$")
    expected_stage: StageName | None = None

    @model_validator(mode="after")
    def arguments_match_action(self) -> "MechFlowActionRequest":
        picks = (self.candidate is not None) + (self.candidate_asset_id is not None)
        if self.action == "pick" and picks != 1:
            raise ValueError("pick needs exactly one of candidate or candidate_asset_id")
        if self.action != "pick" and picks:
            raise ValueError("candidate is only for pick")
        if (self.action == "retry") != (self.expected_stage is not None):
            raise ValueError("only retry takes expected_stage")
        return self


class MechFlowPickRequest(BaseModel):
    """待っている候補選びに答える（エージェントの道具 `media.mech.flow.pick`）。

    candidate は 0 始まりの番号、candidate_asset_id は status が返した design の asset。どちらか 1 つ。
    """

    model_config = ConfigDict(extra="forbid")
    flow_id: str = Field(pattern=r"^mechflow_[0-9a-f]{32}$")
    candidate: int | None = Field(default=None, ge=0, le=3, strict=True)
    candidate_asset_id: str | None = Field(default=None, pattern=r"^asset_[0-9a-f]{32}$")

    @model_validator(mode="after")
    def exactly_one_candidate(self) -> "MechFlowPickRequest":
        if (self.candidate is None) == (self.candidate_asset_id is None):
            raise ValueError("give exactly one of candidate or candidate_asset_id")
        return self

    def as_action(self) -> MechFlowActionRequest:
        return MechFlowActionRequest(flow_id=self.flow_id, action="pick", candidate=self.candidate,
                                     candidate_asset_id=self.candidate_asset_id)
