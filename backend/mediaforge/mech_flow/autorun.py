"""Host の身元のある start の流れを、サーバーの中の task が最後（または pick の待ち）まで進める。

進め方は runner の「1 歩」（`FlowCoordinator.action(..., "status")`）をそのまま一定の間隔で呼ぶだけで、段の lock も
そこにある。task は流れごとに高々 1 つ。止まるのは終わり（succeeded・failed・canceled）と awaiting_pick。pick を受けたら
同じ経路で task を起こし直す。

流れごとに ControlDeck の Host Job を 1 つ持つ。身元（最大 630 秒）は Host Job の credential で更新し、段の job を出す直前と
task の各周回で期限が近ければ更新する。更新できない（期限切れ・Host が拒否）なら、いまの段を失敗にして止める。
再起動では task が消える。起動時に `recover_lost` が、裏で進めていた流れを「再開できない」状態にする。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..host.client import ControlDeckHostClient, HostApiError, HostIdentity
from ..host.jobs import HOST_PROGRESS_INTERVAL_SEC, HostExecution, HostJobReporter
from ..store import Store
from .model import MechFlow
from .runner import TERMINAL, FlowCoordinator, FlowDeps

logger = logging.getLogger("mediaforge.mech_flow.autorun")

REFRESH_WITHIN_SEC = 120
# 段ごとの重み（合計 1）。走っている段は job の進捗で按分する。
WEIGHTS = {"proxy": 0.05, "design": 0.35, "pick": 0.02, "animate": 0.45, "frames": 0.08, "sheet": 0.05}
LOST_CODE = "mech_flow_not_resumable"


@dataclass
class FlowRun:
    flow_id: str
    owner: str
    execution: HostExecution
    reporter: HostJobReporter
    task: asyncio.Task[None] | None = field(default=None, repr=False)


def progress_of(flow: MechFlow, job_progress: Callable[[str], float]) -> float:
    done = 0.0
    for stage in flow.stages:
        weight = WEIGHTS[stage.name]
        if stage.state in {"succeeded", "skipped"}:
            done += weight
        elif stage.state == "running" and stage.job_ids:
            done += weight * sum(job_progress(job_id) for job_id in stage.job_ids) / len(stage.job_ids)
    return min(0.99, max(0.01, done))


class FlowAutorun:
    def __init__(self, coordinator: FlowCoordinator, host: ControlDeckHostClient, store: Store,
                 deps_for: Callable[[FlowRun], FlowDeps], interval_sec: float = 5.0) -> None:
        self.coordinator, self.host, self.store = coordinator, host, store
        self.deps_for, self.interval = deps_for, interval_sec
        self.runs: dict[str, FlowRun] = {}

    # ── Host Job と身元 ─────────────────────────────────────────────────
    async def attach(self, flow_id: str, owner: str, identity: HostIdentity, title: str) -> FlowRun:
        attached = await self.host.create_or_attach_job(identity, title=title)
        host_job = attached.get("job")
        if not isinstance(host_job, dict) or not isinstance(host_job.get("id"), str):
            raise HostApiError("invalid_host_response", "ControlDeck did not return a Host Job", status_code=502)
        execution = HostExecution(identity=identity, host_job_id=host_job["id"], workload_class="agent-interactive",
                                  owns_terminal=attached.get("created") is True)
        run = FlowRun(flow_id, owner, execution, HostJobReporter(self.host, execution))
        self.runs[flow_id] = run
        return run

    async def fresh_identity(self, run: FlowRun) -> HostIdentity:
        """期限が近ければ Host Job の credential で更新して、使える身元を返す。切れていれば HostApiError。"""
        execution = run.execution
        async with execution.identity_lock:
            remaining = execution.identity.expires_at - time.time()
            if remaining <= 0:
                raise HostApiError("host_context_lost", "Host execution credential expired", status_code=401)
            if remaining <= REFRESH_WITHIN_SEC:
                execution.identity = await self.host.refresh_job_identity(execution.identity, execution.host_job_id)
            return execution.identity

    async def adopt(self, flow: MechFlow, identity: HostIdentity) -> FlowRun:
        """pick・retry を受けた流れの run。無ければ（再起動後など）呼び出し元の身元で Host Job を作り直す。"""
        run = self.runs.get(flow.id)
        if run is None:
            run = await self.attach(flow.id, flow.owner, identity, f"Media Forge mech flow: {flow.name}")
        elif identity.expires_at > run.execution.identity.expires_at and identity.subject == run.execution.identity.subject:
            run.execution.identity = identity
        return run

    # ── 進める ─────────────────────────────────────────────────────────
    def launch(self, run: FlowRun) -> None:
        if run.task is None or run.task.done():
            run.task = asyncio.create_task(self._loop(run), name=f"mech-flow-{run.flow_id}")

    async def _loop(self, run: FlowRun) -> None:
        try:
            while True:
                try:
                    await self.fresh_identity(run)
                    flow = await self.coordinator.action(run.flow_id, run.owner, "status", self.deps_for(run))
                except HostApiError as exc:
                    if exc.code == "host_context_lost" or run.execution.identity.expires_at <= time.time():
                        await self._abort(run, exc.code, str(exc))
                        return
                    logger.warning("mech flow %s: Host call failed (%s), retrying", run.flow_id, exc.code)
                    await asyncio.sleep(self.interval)
                    continue
                await self.sync(flow)
                if flow.state in TERMINAL or flow.state == "awaiting_pick":
                    return
                await asyncio.sleep(self.interval)
        except asyncio.CancelledError:
            raise
        except KeyError:
            self.runs.pop(run.flow_id, None)
        except Exception:  # noqa: BLE001 - task の死は流れの失敗として残す
            logger.exception("mech flow %s autorun crashed", run.flow_id)
            await self._abort(run, "mech_flow_autorun_failed", "autorun crashed")

    async def _abort(self, run: FlowRun, code: str, message: str) -> None:
        try:
            flow = await self.coordinator.abort(run.flow_id, run.owner, code, message, self.deps_for(run))
        except Exception:  # noqa: BLE001
            logger.exception("mech flow %s could not be aborted", run.flow_id)
            return
        await self.sync(flow)

    # ── Host Job へ出す ─────────────────────────────────────────────────
    def _job_progress(self, job_id: str) -> float:
        try:
            return float(self.store.get_job(job_id).progress)
        except KeyError:
            return 0.0

    async def sync(self, flow: MechFlow) -> None:
        """進捗を出す。終わっていれば Host Job も終わらせ、task を止めて run を捨てる。"""
        run = self.runs.get(flow.id)
        if run is None:
            return
        reporter = run.reporter
        try:
            if flow.state == "running" or flow.state == "awaiting_pick":
                stage = flow.current()
                phase = "mech_flow_awaiting_pick" if flow.state == "awaiting_pick" else f"mech_flow_{stage.name if stage else 'done'}"
                value = await asyncio.to_thread(progress_of, flow, self._job_progress)
                await reporter.progress(phase, value)
                return
            await self._finish_host_job(run, flow)
        except (HostApiError, ValueError):
            logger.exception("mech flow %s: Host Job report failed", flow.id)
        finally:
            if flow.state in TERMINAL:
                self.runs.pop(flow.id, None)
                if run.task is not None and run.task is not asyncio.current_task() and not run.task.done():
                    run.task.cancel()

    async def _finish_host_job(self, run: FlowRun, flow: MechFlow) -> None:
        reporter = run.reporter
        wait = HOST_PROGRESS_INTERVAL_SEC - (time.monotonic() - reporter.gate.last_sent_at)
        if wait > 0:
            await asyncio.sleep(wait + 0.01)
        await self.fresh_identity(run)
        floor = reporter.gate.last_progress
        if flow.state == "succeeded":
            if run.execution.owns_terminal:
                await reporter.terminal("succeeded", phase="mech_flow_complete", progress=1.0,
                                        result={"flow_id": flow.id, "outputs": flow.outputs})
            else:
                await reporter.finish_attached(phase="mech_flow_complete", progress=1.0)
        elif run.execution.owns_terminal:
            failed = next((stage for stage in flow.stages if stage.state == "failed"), None)
            await reporter.terminal(
                "canceled" if flow.state == "canceled" else "failed",
                phase=f"mech_flow_{flow.state}", progress=floor,
                error=None if flow.state == "canceled" else f"{failed.name if failed else 'flow'}: {failed.error_code if failed else flow.state}")

    async def after_action(self, flow: MechFlow) -> None:
        """action の後に呼ぶ。続きがあれば task を起こし、終わっていれば Host Job を閉じる。"""
        await self.sync(flow)
        run = self.runs.get(flow.id)
        if run is not None and flow.state == "running":
            self.launch(run)

    # ── 再起動・停止 ───────────────────────────────────────────────────
    async def recover_lost(self, deps: FlowDeps) -> int:
        """起動時: 裏で進めていた流れ（task は消えた）を「再開できない」失敗にする。中途半端に running で残さない。"""
        flows = await asyncio.to_thread(self.store.list_resumable_lost_mech_flows)
        for flow in flows:
            await self.coordinator.abort(flow.id, flow.owner, LOST_CODE,
                                         "service restarted while the flow was running in the background", deps)
        return len(flows)

    async def stop(self) -> None:
        tasks = [run.task for run in self.runs.values() if run.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
