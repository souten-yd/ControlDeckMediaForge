"""流れを呼ばれたときに 1 歩ずつ進める（asset_pipeline_runner と同じ作り）。

この module は「1 歩」だけを持つ。status が呼ばれるたびに、終わった段は次へ進め、始められる段は 1 つ始める。
Host の身元のある start の流れは、autorun.py の task が同じ action("status") を一定の間隔で呼ぶだけで進める
（歩の進め方・段ごとの lock は共有。再起動で task は消えるので、起動時に「再開できない」にする。二重の持ち主は作らない）。

実行は既存の job（image.edit・video.generate）をそのまま使う。GPU は job が broker から lease を取る。
core の中の段（proxy・pick の正規化・frames・sheet）は CPU・決定論で、スレッドで走らせる。

asset_pipeline_runner を再利用しなかった理由: あちらは段の名前（image/model/rig/export）と入力（scene の revision）が
型に埋まっていて、段の中身が違うこの流れには載せられない。進め方（poll で 1 歩・失敗で止まる・retry は失敗した段だけ・
段ごとの lock）は同じ形にしてある。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from weakref import WeakValueDictionary

from ..domain import AssetInput, JobRequest, OutputOptions
from ..store import Store
from . import designs, stages
from .common import FPS, FRAME_COUNT, H, W
from .model import MechFlow, MechFlowRequest, MechFlowStage, new_stages

logger = logging.getLogger("mediaforge.mech_flow")

TERMINAL = {"succeeded", "failed", "canceled"}


@dataclass(frozen=True)
class FlowDeps:
    """既存の経路を渡してもらう。ここでは job の作り方を決めない。"""

    store: Store
    submit: Callable[[JobRequest], Awaitable[str]]       # job を出して job id を返す
    now: Callable[[], str]
    # (画像ランタイムの Python, 形を推定する重み)。None なら推定は使わずクロマキーだけ。
    matting: Callable[[], tuple[Path | None, Path | None]] | None = None
    # 走っている段の job を取り消す。None なら取り消さない（試験・CLI のみの経路）。
    cancel_job: Callable[[str], Awaitable[None]] | None = None


class FlowStalled(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _finish(stage: MechFlowStage, state: str, deps: FlowDeps, code: str | None = None, message: str | None = None) -> None:
    stage.state = state  # type: ignore[assignment]
    stage.error_code = code
    if message:
        stage.data["error_message"] = message[:300]
    stage.finished_at = deps.now()


def new_flow(flow_id: str, owner: str, value: MechFlowRequest, now: str) -> MechFlow:
    return MechFlow(id=flow_id, owner=owner, name=value.name, mode=value.mode, request=value.model_dump(mode="json"),
                    stages=new_stages(), created_at=now, updated_at=now)


# ── 段を始める ─────────────────────────────────────────────────────────
def _design_request(value: MechFlowRequest, rest_asset: str, index: int, flow_id: str) -> JobRequest:
    """肉付けの 1 候補（画像編集）。候補ごとに seed を変える。"""
    model_id = designs.catalog().get("model_id")     # 目録が null なら、モデルは routing に任せる（auto）
    return JobRequest(
        operation="image.edit",
        intent=designs.build_prompt(value.system, value.mech_type, value.extra_prompt),
        inputs=[AssetInput(asset_id=rest_asset)],
        model_policy="manual" if model_id else "auto", model_id=model_id or None,
        constraints={"edit_mode": "reference", "width": W, "height": H, "seed": value.seed + 100 * index,
                     "mech_flow": flow_id, "mech_flow_stage": "design", "candidate": index},
        output=OutputOptions(format="png", count=1),
    )


def _animate_request(value: MechFlowRequest, picked: str, drive: str, flow_id: str) -> JobRequest:
    """動画: 入力は [選んだ絵（参照）, 手本の動画]。画像 1 + 動画 1 で video.character_animate になる契約。"""
    return JobRequest(
        operation="video.generate",
        intent=designs.animate_intent(value.system, value.mech_type, value.action),
        inputs=[AssetInput(asset_id=picked), AssetInput(asset_id=drive)],
        constraints={"width": W, "height": H, "frames": FRAME_COUNT, "fps": FPS, "seed": value.seed + 7,
                     "mech_flow": flow_id, "mech_flow_stage": "animate"},
        output=OutputOptions(format="mp4", count=1),
    )


async def _start(flow: MechFlow, stage: MechFlowStage, value: MechFlowRequest, deps: FlowDeps) -> None:
    stage.started_at = deps.now()
    stage.state = "running"
    name = stage.name
    try:
        if name == "design":
            rest = flow.outputs.get("rest")
            if rest is None:
                return _finish(stage, "failed", deps, "design_stage_has_no_rest_image")
            # 1 件ずつ記録する。途中で出し損ねても、出した job は stage に残る（retry は走っている間は断る）。
            for k in range(value.candidates):
                stage.job_ids.append(await deps.submit(_design_request(value, rest, k, flow.id)))
            return
        if name == "animate":
            picked, drive = flow.outputs.get("picked"), flow.outputs.get("drive")
            if picked is None or drive is None:
                return _finish(stage, "failed", deps, "animate_stage_has_no_input")
            stage.job_ids.append(await deps.submit(_animate_request(value, picked, drive, flow.id)))
            return
        # core の中の段（CPU）。スレッドで走らせて event loop を止めない。
        handler = {"proxy": stages.run_proxy, "pick": stages.run_pick, "frames": stages.run_frames,
                   "sheet": stages.run_sheet}[name]
        extra = (deps.matting() if deps.matting else (None, None),) if name == "frames" else ()
        await asyncio.to_thread(handler, flow, stage, value, deps.store, *extra)
        if stage.state == "running":
            _finish(stage, "succeeded", deps)
    except stages.StageFailed as exc:
        _finish(stage, "failed", deps, exc.code, str(exc))
    except Exception as exc:  # noqa: BLE001 - 失敗は段に残す。握り潰さない
        logger.exception("mech flow %s stage %s failed", flow.id, name)
        detail = getattr(exc, "detail", None)   # HTTPException（job の受付の拒否）は detail に code がある
        code = getattr(exc, "code", None) or (detail.get("code") if isinstance(detail, dict) else None) or "mech_flow_stage_failed"
        _finish(stage, "failed", deps, str(code)[:64], f"{type(exc).__name__}: {exc}")


async def _poll_jobs(flow: MechFlow, stage: MechFlowStage, deps: FlowDeps) -> bool:
    """job の段が終わったか。終わっていれば成果を記録して True。"""
    jobs = [await asyncio.to_thread(deps.store.get_job, job_id) for job_id in stage.job_ids]
    if any(job.status.value not in TERMINAL for job in jobs):
        return False
    for job in jobs:
        if job.status.value != "succeeded":
            code = job.error.code if job.error else f"stage_{job.status.value}"
            _finish(stage, "failed", deps, str(code)[:64], job.error.message if job.error else None)
            return False
        if not job.asset_ids:
            _finish(stage, "failed", deps, f"{stage.name}_stage_produced_no_asset")
            return False
    stage.asset_ids = [job.asset_ids[0] for job in jobs]
    if stage.name == "design":
        try:
            await asyncio.to_thread(stages.score_design, flow, stage, deps.store)
        except Exception as exc:  # noqa: BLE001
            logger.exception("mech flow %s scoring failed", flow.id)
            _finish(stage, "failed", deps, "design_scoring_failed", f"{type(exc).__name__}: {exc}")
            return False
    else:
        flow.outputs["video"] = stage.asset_ids[0]
    _finish(stage, "succeeded", deps)
    return True


async def advance(flow: MechFlow, deps: FlowDeps) -> MechFlow:
    """進められるところまで進めて返す。走っている job の完了は待たない。"""
    if flow.state in TERMINAL:
        return flow
    value = MechFlowRequest.model_validate(flow.request)
    for _ in range(len(flow.stages) + 1):
        stage = flow.current()
        if stage is None:
            break
        if stage.state == "running":
            if not await _poll_jobs(flow, stage, deps):
                break
            continue
        if stage.state == "awaiting_pick":
            break
        if stage.name == "pick" and "choice" not in stage.data:
            if flow.mode == "confirm":
                stage.state = "awaiting_pick"
                break
            design = flow.stage("design")
            stage.data["choice"] = design.data.get("best", 0)
            stage.data["chosen_by"] = "score"
        await _start(flow, stage, value, deps)
        if stage.state in {"failed", "running"}:
            break
    flow.state = _state_of(flow)
    flow.updated_at = deps.now()
    return flow


def _state_of(flow: MechFlow) -> str:
    if any(stage.state == "failed" for stage in flow.stages):
        return "failed"
    remaining = flow.current()
    if remaining is None:
        return "succeeded"
    return "awaiting_pick" if remaining.state == "awaiting_pick" else "running"


def pick(flow: MechFlow, deps: FlowDeps, *, candidate: int | None, candidate_asset_id: str | None) -> MechFlow:
    """待っている候補選びに答える。次の status で pick の段が走る。"""
    stage = flow.current()
    if flow.state in TERMINAL:
        raise FlowStalled("flow_already_finished")
    if stage is None or stage.name != "pick" or stage.state != "awaiting_pick":
        raise FlowStalled("flow_is_not_awaiting_pick")
    candidates = flow.stage("design").asset_ids
    if candidate_asset_id is not None:
        if candidate_asset_id not in candidates:
            raise FlowStalled("candidate_not_in_this_flow")
        candidate = candidates.index(candidate_asset_id)
    if candidate is None or not 0 <= candidate < len(candidates):
        raise FlowStalled("candidate_out_of_range")
    stage.data["choice"] = candidate
    stage.data["chosen_by"] = "user"
    stage.state = "pending"
    flow.state = "running"
    flow.updated_at = deps.now()
    return flow


def cancel(flow: MechFlow, deps: FlowDeps) -> MechFlow:
    if flow.state in TERMINAL:
        raise FlowStalled("flow_already_finished")
    for stage in flow.stages:
        if stage.state in {"pending", "awaiting_pick"}:
            _finish(stage, "skipped", deps)
    flow.state = "canceled"
    flow.updated_at = deps.now()
    return flow


async def _cancel_jobs(job_ids: list[str], deps: FlowDeps) -> None:
    """走っている段の job を取り消す。1 つ失敗しても残りを続ける（流れ自体は止まっている）。"""
    if deps.cancel_job is None:
        return
    for job_id in job_ids:
        try:
            await deps.cancel_job(job_id)
        except Exception:  # noqa: BLE001
            logger.exception("mech flow could not cancel job %s", job_id)


def retry(flow: MechFlow, expected_stage: str, deps: FlowDeps) -> MechFlow:
    """失敗した段だけをやり直す。それ以前の成果は動かさない。"""
    failed = [stage for stage in flow.stages if stage.state == "failed"]
    if flow.state != "failed" or len(failed) != 1:
        raise FlowStalled("flow_is_not_failed")
    stage = failed[0]
    if stage.name != expected_stage:
        raise FlowStalled("flow_retry_stage_changed")
    if stage.attempts >= 8:
        raise FlowStalled("flow_retry_limit")
    if stage.name in {"design", "animate"} and _jobs_unsettled(stage, deps):
        raise FlowStalled("flow_retry_needs_reconciliation")
    keep_choice = stage.data.get("choice") if stage.name == "pick" else None
    stage.attempts += 1
    stage.state = "pending"
    stage.job_ids, stage.asset_ids = [], []
    stage.data = {"choice": keep_choice} if keep_choice is not None else {}
    stage.error_code = None
    stage.started_at = stage.finished_at = None
    flow.state = "running"
    flow.updated_at = deps.now()
    return flow


def _jobs_unsettled(stage: MechFlowStage, deps: FlowDeps) -> bool:
    """失敗した段の job がまだ動いていれば、重ねて出さない。"""
    return any(deps.store.get_job(job_id).status.value not in TERMINAL for job_id in stage.job_ids)


class FlowCoordinator:
    """1 つの流れの読み・進め・書きを core の 1 process の中で直列にする。"""

    def __init__(self, load: Callable[[str, str], MechFlow], save: Callable[[MechFlow], None]) -> None:
        self.load, self.save = load, save
        self.locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def start(self, flow: MechFlow, deps: FlowDeps) -> MechFlow:
        # 保存してから進める。進める途中で落ちても、作った流れは残る（段は pending のまま次の status で進む）。
        await asyncio.to_thread(self.save, flow)
        lock = self.locks.setdefault(flow.id, asyncio.Lock())
        async with lock:
            result = await advance(flow, deps)
            await asyncio.to_thread(self.save, result)
            return result

    async def abort(self, flow_id: str, owner: str, code: str, message: str, deps: FlowDeps) -> MechFlow:
        """続けられなくなった（身元が切れた等）流れを、いまの段の失敗として止める。終わっていれば何もしない。"""
        lock = self.locks.setdefault(flow_id, asyncio.Lock())
        async with lock:
            flow = await asyncio.to_thread(self.load, flow_id, owner)
            if flow.state in TERMINAL:
                return flow
            stage = flow.current()
            if stage is not None:
                stage.started_at = stage.started_at or deps.now()
                _finish(stage, "failed", deps, code, message)
            flow.state = "failed"
            flow.updated_at = deps.now()
            await asyncio.to_thread(self.save, flow)
            return flow

    async def action(self, flow_id: str, owner: str, action: str, deps: FlowDeps, *, candidate: int | None = None,
                     candidate_asset_id: str | None = None, expected_stage: str | None = None) -> MechFlow:
        lock = self.locks.setdefault(flow_id, asyncio.Lock())
        async with lock:
            flow = await asyncio.to_thread(self.load, flow_id, owner)
            if action == "pick":
                pick(flow, deps, candidate=candidate, candidate_asset_id=candidate_asset_id)
            elif action == "cancel":
                running = [job_id for stage in flow.stages if stage.state == "running" for job_id in stage.job_ids]
                cancel(flow, deps)
                await _cancel_jobs(running, deps)
            elif action == "retry":
                retry(flow, str(expected_stage), deps)
            elif action != "status":
                raise FlowStalled("invalid_flow_action")
            result = await advance(flow, deps)
            await asyncio.to_thread(self.save, result)
            return result

    async def abort(self, flow_id: str, owner: str, code: str, message: str, deps: FlowDeps) -> MechFlow:
        """続けられなくなった（身元が切れた等）流れを、いまの段の失敗として止める。終わっていれば何もしない。"""
        lock = self.locks.setdefault(flow_id, asyncio.Lock())
        async with lock:
            flow = await asyncio.to_thread(self.load, flow_id, owner)
            if flow.state in TERMINAL:
                return flow
            stage = flow.current()
            if stage is not None:
                stage.started_at = stage.started_at or deps.now()
                _finish(stage, "failed", deps, code, message)
            flow.state = "failed"
            flow.updated_at = deps.now()
            await asyncio.to_thread(self.save, flow)
            return flow
