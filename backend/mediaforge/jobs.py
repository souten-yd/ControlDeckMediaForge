from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import sys
import time
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from . import __version__
from .asset_import import MAX_IMPORT_PIXELS
from .canvas import conform_to_layout
from .config import REPOSITORY_ROOT
from .domain import (
    WHOLE_IMAGE_EDIT_MODES,
    Asset,
    ErrorDetail,
    Job,
    JobRequest,
    JobStatus,
    Provenance,
)
from .evaluator import CreativeEvaluationError, CreativeEvaluator
from .host.client import ControlDeckHostClient, HostApiError, HostIdentity
from .host.jobs import HostExecution, HostJobReporter
from .hosted_job_terminals import HostedJobTerminals, terminal_owner
from .host.resources import HOST_DEVICE, fake_image_request, image_model_request, wait_info
from .image_edit import StrictEditError, strict_edit_plan, validate_strict_edit
from .m5_companion import (
    M5CompanionError,
    build_pack as build_m5_pack,
    is_m5_profile,
    parse_pack_entries as parse_m5_pack_entries,
    validate_edit_mask as validate_m5_edit_mask,
    validate_image as validate_m5_image,
)
from .models import ModelDescriptor, ModelRegistry, ModelRegistryError
from .models.adapters import BASE_MODEL_ADAPTERS
from .models.generation_defaults import (
    LORA_BASE_FAMILIES,
    TWO_LORA_FAMILIES,
    normalize_base_model,
    snap_to_native,
)
from .outpaint import outpaint_plan, validate_outpaint
from .models.adapters import ANIMATE2_ADAPTER, ANIMATE2_ALLOCATOR_ENV, ANIMATE2_MIN_TIMEOUT_SEC, JOYAI_ADAPTER, JOYAI_MIN_TIMEOUT_SEC, NATIVE_VULKAN_ADAPTERS, VIDEO_ADAPTERS, runtime_installed, with_runtime_availability
from .paths import contained
from .profiles import profile_prompt
from .reference_set import (
    PROFILE as REFERENCE_SET_PROFILE, ReferenceSetError, ReferenceSetCanceled,
    build_reference_set, parse_spec as parse_reference_spec,
)
from .asset_brief import (
    AssetBrief,
    AssetBriefError,
    BriefDefect,
    ResolvedLayout,
    effective_alpha_intent,
    infer_brief_from_intent,
    inspect_against_brief,
    parse_brief,
)
from .cutout import (
    FLAT_BACKGROUND_DIRECTIVE,
    apply_matte,
    cut_out_background,
    flatten_onto_flat_background,
    without_background_clauses,
)
from .matting import MattingUnavailable, matte_mask, matting_weights
from .blender_compile import (
    BLENDER_VERSION,
    COMPILER_VERSION,
    BlenderCompileCanceled,
    BlenderCompileError,
    compile_project_package,
    parse_compile_options,
)
from .blender_runtime import BlenderRuntimeResolver
from .routing import ModelRoute, ModelRouteError, route
from .store import Store, UnreadableJobRecord, utc_now
from .validators import validate_png


# Media Forge is served by Uvicorn in both `mf.sh serve` and the installed
# Add-on. Reuse its configured application logger so bounded worker telemetry
# is visible without configuring a second handler or leaking worker stderr.
logger = logging.getLogger("uvicorn.error")

# 順番待ちの間、Host に一時的に届かなくても待ち続ける時間。Host の受理は LLM の退避を
# 含むと数十秒ブロックするので、1 回の timeout（既定 10 秒）で諦めない。
RESOURCE_POLL_GRACE_SEC = 90.0


def _transient_host_failure(exc: HostApiError) -> bool:
    """待ち直せば通る種類の失敗か。409（Host 側で終端済み）と 4xx は違う。"""
    return exc.code == "host_unreachable" or (
        exc.status_code >= 500 and exc.code == "host_request_rejected"
    )


class BriefDefectError(RuntimeError):
    """The produced asset is objectively wrong for what it was asked to be.

    Separate from WorkerFailure because the cause is the brief contract, and
    separate from evaluator findings because it is not a matter of taste.
    """

    def __init__(self, defects: list[BriefDefect]):
        super().__init__("; ".join(item.detail for item in defects)[:300])
        self.defects = defects
        self.code = defects[0].code if defects else "brief_defect"


MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
OOM_FLOOR_INCREMENT_BYTES = 512 * 1024 * 1024



# 枠が足りなかったときに落とす順。RAM のみは VRAM の空きに左右されない。
# 枠に負けたときに落とす先。cpu は入れない。CPU 実行は 28 倍遅く、待ち時間内に
# 終わらないまま資源だけ使う（実測: 4枚で 20 分かけて打ち切られた）。
# cpu_offload でも駄目なら、枠が足りていないということなので失敗させて broker へ返す。
# 重みを VRAM に置く載せ方。ここで走った worker は、次の要求まで VRAM を
# 抱えたままになる。cpu / cpu_offload は抱えないので数えない。
_RESIDENT_MODES = frozenset({"direct_device_map", "full_device"})

_LIGHTER_MODE = {
    "direct_device_map": "cpu_offload",
    "full_device": "cpu_offload",
}


def _full_residency_bytes(model: ModelDescriptor) -> int:
    """全部 VRAM に載せるのに要る量。要求で申告している値と同じ勘定にする。"""
    peak = max(
        int(model.resident_vram_bytes or 0),
        int(model.execution_peak_vram_bytes or 0),
        int(model.cold_load_peak_vram_bytes or 0),
    )
    return peak + int(model.headroom_vram_bytes or 0)


def _placement_summary(response: dict[str, Any]) -> dict[str, Any]:
    """worker が実際にどう載せたかを、来歴へ残せる形にする。

    宣言（カタログ）ではなく worker の報告を正とする。枠が足りずに軽い載せ方へ
    落ちることがあり、そのときカタログを写すと嘘になる。
    """
    metrics = response.get("runtime_metrics")
    if not isinstance(metrics, dict):
        return {}
    placement = {
        key: metrics[key]
        for key in ("device_mode", "text_encoder_quantization", "transformer_quantization")
        if isinstance(metrics.get(key), str) and metrics[key]
    }
    return {"runtime_placement": placement} if placement else {}


class WorkerFailure(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ProfileResolutionError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def requested_guidance(job: Job, selected: ModelDescriptor) -> float | None:
    """要求が指定したガイダンス。指定が無ければモデルの宣言。

    0 は「CFG を使わない」という指示で、蒸留版はそれを前提に作られている。
    未指定と区別する必要があるので、真偽値ではなく None で判定する。
    """
    value = job.request.constraints.get("guidance_scale")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return selected.guidance_scale
    return float(value)


# worker との1メッセージの上限。worker 側 MAX_MESSAGE_BYTES と揃える。
WORKER_MESSAGE_LIMIT_BYTES = 1024 * 1024


# 常駐している画像 worker が GPU に置いている量の目安。
#
# model によって違うが、頼む相手を決めるためだけの数なので一つにまとめる。
# 実測 2026-09-11: batch のあとに 19.4GB を抱えたまま残っていた。控えめに置くと
# 「頼んでも大して空かない」と見られて頼まれなくなるので、実測に寄せる。
WARM_MODEL_VRAM_ESTIMATE = 16 * 1024**3


class JobManager:
    """Durable queue with a single worker-local execution guard.

    Host-originated jobs use the ControlDeck broker contract even with the G0
    fake worker. Standalone jobs remain usable without a host connection.
    """

    def __init__(
        self,
        store: Store,
        *,
        worker_timeout_sec: float = 30.0,
        blender_timeout_sec: float = 180.0,
        host_client: ControlDeckHostClient | None = None,
        lease_renew_sec: float = 10.0,
        warm_linger_sec: float = 0.0,
        model_manifest: Path | None = None,
        model_catalog_manifest: Path | None = None,
        model_store_root: Path | None = None,
        hf_home: Path | None = None,
        image_runtime_python: Path | None = None,
        joyai_runtime_python: Path | None = None,
        video_runtime_python: Path | None = None,
        native_media_runtime_root: Path | None = None,
        native_vulkan_runtime_root: Path | None = None,
        wan_source_root: Path | None = None,
        creative_evaluator: CreativeEvaluator | None = None,
        creative_director: Any | None = None,
        creative_validate: Any | None = None,
        extra_manifests: Any | None = None,
        blender_runtime_resolver: BlenderRuntimeResolver | None = None,
    ):
        self.store = store
        self.worker_timeout_sec = worker_timeout_sec
        self.blender_timeout_sec = blender_timeout_sec
        self.host_client = host_client
        self.lease_renew_sec = lease_renew_sec
        self.warm_linger_sec = warm_linger_sec
        self.model_manifest = model_manifest
        self.model_catalog_manifest = model_catalog_manifest
        self.model_store_root = model_store_root
        self.hf_home = hf_home
        self.image_runtime_python = image_runtime_python
        # JoyAI は Diffusers 0.43 が要る。rocm-torch（0.40 固定）とは別の venv で走らせる。
        self.joyai_runtime_python = joyai_runtime_python
        self.video_runtime_python = video_runtime_python
        self.native_media_runtime_root = native_media_runtime_root
        self.native_vulkan_runtime_root = native_vulkan_runtime_root
        self.wan_source_root = wan_source_root
        self.creative_evaluator = creative_evaluator
        # 演出の立案と検証。従来は画面が順番に呼び、途中結果をページが持って
        # いた。タブを閉じると失われるので、job の phase として持たせる。
        self.creative_director = creative_director
        self.creative_validate = creative_validate
        # 自作モデルは shipped manifest に居ない。routing がそれを知らないと、
        # 利用者が選べる状態にしても「使えるモデルがありません」で落ちる。
        self.extra_manifests = extra_manifests
        self.blender_runtime_resolver = blender_runtime_resolver
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        # AI ターン終了の宣言結果。lease が取れなかったときに理由を添えるために持つ。
        self._runner: asyncio.Task[None] | None = None
        self._job_tasks: dict[str, asyncio.Task[None]] = {}
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        # model を載せたまま次の job を受ける worker。queue が空になったら畳む。
        self._warm_worker: tuple[asyncio.subprocess.Process, tuple[str, str, str, str]] | None = None
        # その worker がいま VRAM に抱えている model。broker への申告を
        # 「載せ直しぶん」か「上乗せぶん」かで変えるために要る。
        self._warm_model: str | None = None
        # 「まだ続きが来る」と分かっている間の保持。batch がこれを立てる。
        self._keep_warm = 0
        # 生成後に model を載せたまま待っている間の lease と、その見張り。
        # lease を持ったまま待つのは、抱えている VRAM を broker から見えるように
        # しておくためである。返して待つと「空いている」ことになり、その上へ
        # LLM が載って単一 GPU では入らない。
        self._linger_execution: HostExecution | None = None
        self._linger_task: asyncio.Task[None] | None = None
        # 続きが来ると分かっている間、件をまたいで持ち回る lease。
        #
        # 返してすぐ同じ量を求め直すと、その隙に broker が「置き場所が無い」と
        # 判じ、使っていない言語モデルを降ろす（resources/broker.py の
        # _ask_for_room → provider.step_aside）。実測では 4 枚のまとめ生成で
        # 3 枚目まで同居できて、そこで降りた。申告 8.8GiB は実測 6.15GiB の
        # 1.4 倍あるうえ、broker が見る VRAM は 2 秒ごとの標本で最大 4 秒古く、
        # 前の 1 枚の山がまだ見えている間に次の受付が走るためである。
        #
        # linger と違うのは引き金だけで、こちらは時計ではなく宣言で決まる。
        self._carried_lease: HostExecution | None = None
        # その lease を取ったときの model。_warm_model とは別の問いである——
        # あちらは「重みを VRAM に抱えているか」で、部分退避（cpu_offload）では
        # 常に None になる。こちらは「同じ worker が同じ model を次も走らせるか」。
        self._carried_model: str | None = None
        self._host_executions: dict[str, HostExecution] = {}
        self.host_terminals = (HostedJobTerminals(store, host_client, lambda identifier: identifier in self._host_executions)
                               if host_client is not None else None)
        self._host_failures: dict[str, HostApiError] = {}
        self._selected_models: dict[str, ModelDescriptor] = {}
        # 選択の根拠。provenance と UI に「なぜこのモデルか」を出すために持つ。
        self._routes: dict[str, ModelRoute] = {}
        self._admission_floor_bytes: dict[str, int] = {}
        # 枠が足りずに落とした job。1 段だけ落として走り直す。
        self._downgraded: dict[str, str] = {}
        self._execution_guard = asyncio.Semaphore(1)
        self._stopping = False

    async def start(self) -> None:
        if self._runner is not None:
            return
        if self.host_terminals is not None:
            self.host_terminals.accepting = True
        self._stopping = False
        for job_id in self.store.queued_job_ids():
            self._queue.put_nowait(job_id)
        self._runner = asyncio.create_task(self._run(), name="media-forge-job-runner")

    def model_in_use(self, model_id: str) -> bool:
        return any(model.model_id == model_id for model in self._selected_models.values())

    async def stop(self) -> None:
        if self.host_terminals is not None:
            await self.host_terminals.stop()
        if self._runner is None:
            return
        self._stopping = True
        active_job_ids = list(self._job_tasks)
        settled: list[asyncio.Task[None]] = []
        for job_id in active_job_ids:
            current = await asyncio.to_thread(self.store.get_job, job_id)
            if current.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
                await asyncio.to_thread(
                    self.store.update_job,
                    job_id,
                    status=JobStatus.FAILED,
                    error=ErrorDetail(code="service_stopped", message="Service stopped while the job was active"),
                    preserve_terminal=True,
                )
            elif job_id in self._job_tasks:
                settled.append(self._job_tasks[job_id])
        processes = list(self._processes.items())
        for job_id, process in processes:
            if process.returncode is None:
                process.terminate()
        self._runner.cancel()
        try:
            await self._runner
        except asyncio.CancelledError:
            pass
        tasks = list(self._job_tasks.values())
        if settled:
            # Local completion precedes its notification. Allow bounded delivery
            # on orderly shutdown; a stuck Host still leaves the durable outbox.
            await asyncio.wait(settled, timeout=2.0)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # job を畳んでから下ろす。先に下ろすと、走っている job が次を起こす。
        await self._end_linger(retire=True)
        await self._retire_warm_worker()
        for _, process in processes:
            if process.returncode is None:
                try:
                    await asyncio.wait_for(process.wait(), timeout=2)
                except TimeoutError:
                    process.kill()
                    await process.wait()
        self._runner = None

    @staticmethod
    def _require_resolved_inputs(request: JobRequest) -> None:
        """券のまま走らせない。

        `grant_id` は「この file を読んでよい」という Host の券であって、物では
        ない。取り込みは入口（agent 経路）で済ませ、ここから先は asset しか
        流れない。取りこぼしを黙って落とすと、参照が 1 枚足りないまま生成が
        成功してしまう。
        """
        if any(item.asset_id is None for item in request.inputs):
            raise ValueError("inputs still name a grant; import them before submitting")

    def submit(self, request: JobRequest) -> Job:
        self._require_resolved_inputs(request)
        job = self.store.create_job(request, profile_snapshot=self.resolve_profiles(request))
        self._queue.put_nowait(job.id)
        return job

    async def submit_hosted(
        self,
        request: JobRequest,
        execution: HostExecution,
        *,
        profile_snapshot: dict[str, Any] | None = None,
    ) -> Job:
        if self.host_client is None:
            raise RuntimeError("ControlDeck Host client is not configured")
        self._require_resolved_inputs(request)
        def persist() -> Job:
            return self.store.create_job(
                request, host_managed=True,
                profile_snapshot=profile_snapshot if profile_snapshot is not None else self.resolve_profiles(request),
                owned_host_binding=(execution.host_job_id, terminal_owner(execution.identity)) if execution.owns_terminal else None,
            )
        pending = asyncio.create_task(asyncio.to_thread(persist))
        canceled = False
        while True:
            try:
                job = await asyncio.shield(pending)
                break
            except asyncio.CancelledError:
                if pending.cancelled():
                    raise
                canceled = True
        # A disconnected caller must not orphan an already committed admission.
        self._host_executions[job.id] = execution
        self._queue.put_nowait(job.id)
        if canceled:
            raise asyncio.CancelledError
        return job

    async def cancel(self, job_id: str) -> Job:
        job = self.store.request_cancel(job_id)
        process = self._processes.get(job_id)
        if process is not None and process.returncode is None:
            # 落としたプロセスは使い回さない。忘れると次の job が死体へ書き込む。
            warm = self._warm_worker
            if warm is not None and warm[0] is process:
                self._warm_worker = None
            process.terminate()
        return self.store.get_job(job_id)

    async def _purge_if_idle(self, job_id: str | None = None) -> None:
        """続きが無いなら、その場で model を降ろす。

        「終わった」と言う前に降ろすのが順序である。抱えたまま完了を告げると、
        次に来た要求は空いていない GPU を待つ。実機では batch の後に画像 worker
        が 19.4GB を抱えたまま残り、音楽生成が 300 秒待って期限切れになった。

        `job_id` を渡すと、その job 自身は「続き」に数えない。自分の後始末から
        呼ぶときに要る。
        """
        if self._keep_warm or self._linger_task is not None:
            return
        if not self._queue.empty():
            return
        if any(pending != job_id for pending in self._job_tasks):
            return
        await self._retire_warm_worker()

    @asynccontextmanager
    async def keep_worker_warm(self) -> AsyncIterator[None]:
        """次の依頼が来ると分かっている間、model を降ろさない。

        後始末は既定で「続きが無ければ抱えない」である（`_execute` の最後）。
        続きがあるかどうかは処理待ちを見て判断するが、batch は 1 件ずつ投入して
        待つので、待っている間は処理待ちが空になる。並べて投入すれば空にならない
        が、job は投入した順に並行して走り出すので、1 つの worker プロセスへ
        同時に書き込むことになる。

        そこで「続きがある」を外から宣言できるようにする。

        抜けるときは自分で降ろす。最後の 1 件の後始末は、まだ宣言が立っている
        間に走るので素通りする——実機で batch の後に image worker が 19.4GB を
        抱えたまま残り、音楽生成が GPU 待ちのまま期限切れになった。宣言した側が
        最後に片づける。
        """
        self._keep_warm += 1
        try:
            yield
        finally:
            self._keep_warm = max(0, self._keep_warm - 1)
            # 降ろすのが先、返すのが後。返しただけでは VRAM は空かない。
            await self._purge_if_idle()
            await self._release_carried_lease()

    async def wait_cleanup(self, job_id: str, timeout: float = 5.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while job_id in self._job_tasks:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(f"job {job_id} cleanup did not finish")
            await asyncio.sleep(0.01)

    async def _run(self) -> None:
        while True:
            job_id = await self._queue.get()
            if job_id is None:
                return
            task = asyncio.create_task(self._run_one(job_id), name=f"media-forge-job-{job_id}")
            self._job_tasks[job_id] = task

    async def _run_one(self, job_id: str) -> None:
        # 待っていたなら、その lease を返してから始める。この job は自分の lease を
        # 取るので、同じ device に 2 つは要らない。model は載せたままにする——
        # 載せ直しを省くために待っていたのだから、ここで降ろしては意味が無い。
        await self._end_linger(retire=False)
        try:
            await self._execute(job_id)
        except asyncio.CancelledError:
            raise
        except WorkerFailure as exc:
            current = self.store.get_job(job_id)
            if current.status not in {JobStatus.CANCELED, JobStatus.SUCCEEDED, JobStatus.FAILED}:
                self.store.update_job(
                    job_id,
                    status=JobStatus.FAILED,
                    error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
                )
        except Exception as exc:  # final isolation boundary; runner must survive a job defect
            try:
                current = self.store.get_job(job_id)
                if current.status not in {JobStatus.CANCELED, JobStatus.SUCCEEDED, JobStatus.FAILED}:
                    self.store.update_job(
                        job_id,
                        status=JobStatus.FAILED,
                        error=ErrorDetail(code="internal_error", message=str(exc)[:300]),
                    )
            except KeyError:
                pass
        finally:
            job_root = contained(self.store.work_dir, self.store.work_dir / job_id)
            if job_root.exists():
                try:
                    shutil.rmtree(job_root)
                except OSError:
                    logger.exception("failed to remove bounded job work directory for %s", job_id)
            self._host_executions.pop(job_id, None)
            self._host_failures.pop(job_id, None)
            self._selected_models.pop(job_id, None)
            self._downgraded.pop(job_id, None)
            self._routes.pop(job_id, None)
            # 続けて処理する job が無いなら model を抱えたままにしない。
            # 差分生成のように続きがある間だけ載せたままにする。
            # queue は _run が即座に汲み出すので、待っている job は queue では
            # なく _job_tasks に居る。queue だけ見ると常に空に見えて、続きが
            # あっても毎回下ろしてしまう。
            #
            # 降ろすのは job を畳む前である。畳んだ時点で呼び出し側の待ちは
            # 明けるので、後に回すと「終わった」と言いながら VRAM を握った
            # 数瞬が残る。次に来る要求（音楽など）はそこで空きを見る。
            await self._purge_if_idle(job_id)
            self._job_tasks.pop(job_id, None)
            self._queue.task_done()

    async def _execute(self, job_id: str) -> None:
        try:
            job = self.store.executable_job(job_id)
        except UnreadableJobRecord:
            # 表示は degraded で続けられるが、実行は fail-closed にする。
            # 現在の契約で読めない指示を推測で実行しない。
            self.store.update_job(
                job_id,
                status=JobStatus.FAILED,
                error=ErrorDetail(
                    code="job_record_unreadable",
                    message="this job record cannot be read by the current contract",
                ),
            )
            return
        if job.status != JobStatus.QUEUED or self.store.cancel_requested(job_id):
            return
        if job.request.operation not in {"image.generate", "image.edit", "asset.pack", "video.generate"}:
            self.store.update_job(
                job_id,
                status=JobStatus.FAILED,
                error=ErrorDetail(
                    code="capability_unavailable",
                    message=f"{job.request.operation} has no measured local runtime",
                ),
            )
            return
        execution = self._host_executions.get(job_id)
        reporter = (
            HostJobReporter(self.host_client, execution)
            if execution is not None and self.host_client is not None
            else None
        )
        if job.request.operation == "asset.pack":
            control: asyncio.Task[None] | None = None
            try:
                if execution is not None:
                    control = asyncio.create_task(
                        self._maintain_host_control(job_id, execution),
                        name=f"media-forge-host-control-{job_id}",
                    )
                self._validate_input_assets(job)
                if job.request.profile == REFERENCE_SET_PROFILE:
                    await self._execute_reference_pack(job, reporter)
                elif job.request.profile == "3d.project.glb":
                    await self._execute_3d_pack(job, reporter)
                else:
                    await self._execute_m5_pack(job, reporter)
            except WorkerFailure as exc:
                await self._update(
                    job_id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="validate_request",
                    progress=1,
                    error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
                )
            finally:
                if control is not None:
                    control.cancel()
                    await asyncio.gather(control, return_exceptions=True)
            return
        maintenance: asyncio.Task[None] | None = None
        try:
            try:
                self._validate_input_assets(job)
            except WorkerFailure as exc:
                await self._update(
                    job_id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="validate_request",
                    error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
                )
                return
            try:
                job = await self._prepare_creative(job, reporter)
            except WorkerFailure as exc:
                await self._update(
                    job_id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="direct",
                    error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
                )
                return
            try:
                selected = self._select_real_model(job)
            except WorkerFailure as exc:
                await self._update(
                    job_id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="select_model",
                    error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
                )
                return
            if selected is not None:
                if execution is None:
                    self.store.update_job(
                        job_id,
                        status=JobStatus.FAILED,
                        error=ErrorDetail(
                            code="host_lease_required",
                            message="real GPU generation requires a ControlDeck-managed execution",
                        ),
                    )
                    return
                self._selected_models[job_id] = selected
            if execution is not None:
                # 生成の前に LLM を降ろさせない。broker は VRAM が空いていなければ
                # host（システムRAM）を割り当てるので、場所を空けてもらう必要が
                # 無くなった。降ろさせると、使っている最中の OpenCode や chat の
                # モデルを画像 1 枚のために落とすことになる。
                admitted = await self._adopt_carried_lease(execution, selected, job=job)
                if not admitted:
                    admitted = await self._acquire_host_lease(job, execution, reporter)
                if not admitted:
                    return
                maintenance = asyncio.create_task(
                    self._maintain_host_lease(job_id, execution),
                    name=f"media-forge-lease-{job_id}",
                )
            async with self._execution_guard:
                if self.store.cancel_requested(job_id):
                    await self._finish_canceled(job_id, reporter)
                    return
                await self._execute_worker(
                    job_id,
                    reporter,
                    execution=execution,
                    maintenance=maintenance,
                )
        finally:
            if maintenance is not None:
                maintenance.cancel()
                await asyncio.gather(maintenance, return_exceptions=True)
            if (execution is not None
                    and execution is not self._linger_execution
                    and execution is not self._carried_lease):
                # 待ちへ引き継いだ lease、次の件へ持ち回る lease はここで返さない。
                # 返してしまうと、抱えている VRAM が broker から見えなくなる。
                await self._release_host_resource(execution)

    def generates_with_real_models(self) -> bool:
        """導入済みの実のモデルで生成する構成か（偽の worker で回る試験・未導入の構成では False）。

        実のモデルが選ばれると、生成には ControlDeck の execution（GPU 貸し出し）が要る
        （execute の host_lease_required）。Host の身元の無い口が、始めてから落ちる要求を
        受けないよう、先に確かめるために使う。
        """
        if self.model_manifest is None or self.hf_home is None:
            return False
        try:
            extra_models, extra_catalog, measurements = (
                self.extra_manifests() if self.extra_manifests is not None else ([], [], {})
            )
            models = ModelRegistry.load(
                self.model_manifest,
                hf_home=self.hf_home,
                catalog_manifest=self.model_catalog_manifest,
                model_store_root=self.model_store_root,
                extra_models=extra_models,
                extra_catalog=extra_catalog,
                measurements=measurements,
            ).all()
        except ModelRegistryError:
            return False
        return any(
            item.installed and (item.state.value == "available" or item.usable_unevaluated)
            for item in models
        )

    def _select_real_model(self, job: Job) -> ModelDescriptor | None:
        if self.model_manifest is None or self.hf_home is None:
            return None
        try:
            extra_models, extra_catalog, measurements = (
                self.extra_manifests() if self.extra_manifests is not None else ([], [], {})
            )
            models = ModelRegistry.load(
                self.model_manifest,
                hf_home=self.hf_home,
                catalog_manifest=self.model_catalog_manifest,
                model_store_root=self.model_store_root,
                extra_models=extra_models,
                extra_catalog=extra_catalog,
                measurements=measurements,
            ).all()
        except ModelRegistryError as exc:
            raise WorkerFailure("model_registry_invalid", str(exc)) from exc
        lora_family = self._required_lora_family(job, models)
        models = with_runtime_availability(models, vulkan_root=self.native_vulkan_runtime_root)
        if lora_family:
            # LoRA is the user's selection.  Its family becomes a hard routing
            # constraint; choosing a checkpoint first would expose an internal
            # dependency and can select a model whose tensor shapes do not fit.
            models = tuple(
                item for item in models
                if item.is_lora or normalize_base_model(item.base_model) == lora_family
            )
        capability = self._model_capability(job)
        available = any(
            item.state.value == "available" or item.usable_unevaluated
            for item in models
            if capability in item.capabilities
        )
        if not available and job.request.model_policy != "manual":
            if any(item.state.value == "available" or item.usable_unevaluated for item in models):
                raise WorkerFailure(
                    "capability_unavailable",
                    f"no installed model provides {capability}",
                )
            if job.request.operation == "video.generate":
                # 動画に fake worker は無い。落とすと「PNG しか出せない」と
                # 言われることになり、何が足りないのか分からなくなる。
                raise WorkerFailure(
                    "capability_unavailable",
                    "video.generate has no measured local runtime",
                )
            if lora_family:
                # LoRA は利用者が明示的に選んだものである。載せる先が無いことを
                # 黙って「本物のモデルが無い開発環境」の経路へ落とすと、model を
                # 持たない payload でワーカーが起動し、exit code 2 で落ちる。
                # 実機ではこれが理由の分からない worker_crash に見えていた。
                raise WorkerFailure(
                    "lora_base_unavailable",
                    "選んだ LoRA に互換する土台（導入済みのモデル本体）がありません",
                )
            return None
        try:
            decision = route(
                models,
                capability=capability,
                policy=job.request.model_policy,
                model_id=job.request.model_id,
                hardware_backend=("rocm", "vulkan"),
                # ControlDeck performs live admission against current free VRAM.
                free_vram_bytes=2**63 - 1,
                domain=self._job_domain(job),
            )
            self._validate_generation_limits(job, decision.model)
            self._routes[job.id] = decision
            return decision.model
        except ModelRouteError as exc:
            code = "lora_base_unavailable" if lora_family and exc.code in {
                "capability_unavailable", "model_unavailable"
            } else exc.code
            message = (
                "選んだ LoRA に互換する土台（導入済みのモデル本体）がありません"
                if code == "lora_base_unavailable" else str(exc)
            )
            raise WorkerFailure(code, message) from exc

    def _route_summary(self, job_id: str) -> dict[str, Any]:
        decision = self._routes[job_id]
        return {
            "policy": decision.policy,
            "capability": decision.capability,
            "domain": decision.domain,
            "domain_matched": decision.domain_matched,
            "candidate_count": decision.candidate_count,
            # 評価（実測）前のモデルを使った。見積もりは安全側の仮の値。
            **({"unevaluated": True} if decision.unevaluated else {}),
        }

    @staticmethod
    def _job_domain(job: Job) -> str:
        plan = job.request.constraints.get("creative_plan")
        if not isinstance(plan, dict):
            return "general"
        domain = plan.get("domain")
        if isinstance(domain, dict):
            return str(domain.get("id") or "general")
        return "general"


    def _video_worker_python(self, selected: ModelDescriptor) -> Path:
        """動画 worker を起動する Python。Animate-2 だけ joyai-diffusers（diffusers 0.43）。"""
        if self.video_runtime_python is None or not self.video_runtime_python.is_file():
            raise WorkerFailure("worker_not_installed", "video runtime is not installed")
        if selected.runtime_adapter != ANIMATE2_ADAPTER:
            return self.video_runtime_python
        if self.joyai_runtime_python is None or not self.joyai_runtime_python.is_file():
            raise WorkerFailure(
                "worker_not_installed",
                "JoyAI runtime is not installed (./mf.sh env build joyai-diffusers)",
            )
        return self.joyai_runtime_python

    @classmethod
    def _is_video_model(cls, selected: ModelDescriptor | None) -> bool:
        return selected is not None and selected.runtime_adapter in VIDEO_ADAPTERS

    # video.generate の入力として受ける画像。worker へは source<拡張子> で渡す。
    VIDEO_INPUT_IMAGE_SUFFIXES = {
        "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp",
    }

    VIDEO_INPUT_VIDEO_SUFFIXES = {"video/mp4": ".mp4", "video/webm": ".webm"}

    def _is_character_animate(self, job: Job) -> bool:
        """画像 1 枚 + 動画 1 本（順不同）か。素材の種類で決める。数だけでは決まらない。"""
        if job.request.operation != "video.generate" or len(job.request.inputs) != 2:
            return False
        kinds = []
        for item in job.request.inputs:
            try:
                mime = self.store.get_asset(item.resolved_asset_id).mime_type
            except (KeyError, ValueError):
                return False
            kinds.append(
                "image" if mime in self.VIDEO_INPUT_IMAGE_SUFFIXES
                else "video" if mime in self.VIDEO_INPUT_VIDEO_SUFFIXES else "other"
            )
        return sorted(kinds) == ["image", "video"]

    def _model_capability(self, job: Job) -> str:
        if job.request.operation == "video.generate":
            # 入力の数がそのまま経路を決める（docs/implementation/g7-video-runtime.md）。
            # 画像 1 枚は image-to-video（native.wan2.2 の TI2V-5B が持つ）。
            # 画像 1 枚 + 動画 1 本は character_animate（Animate-2）。
            # それ以外の 2 枚以上の multi-keyframe は持つ runtime がまだ無いので、名乗って
            # routing に capability_unavailable で断らせる。
            count = len(job.request.inputs)
            if count == 0:
                return "video.text_to_video"
            if self._is_character_animate(job):
                return "video.character_animate"
            return "video.image_to_video" if count == 1 else "video.multi_keyframe"
        if self.store.job_profile_snapshot(job.id).get("reference_asset_ids"):
            return "image.multi_reference_edit"
        if job.request.operation == "image.generate":
            return "image.text_to_image"
        if job.request.constraints.get("edit_mode") == "upscale":
            return "image.upscale"
        if job.request.constraints.get("edit_mode") == "deblur":
            return "image.deblur"
        if job.request.constraints.get("edit_mode") == "erase":
            return "image.erase"
        if job.request.constraints.get("edit_mode") == "masked_edit":
            return "image.masked_edit"
        if job.request.constraints.get("edit_mode") == "outpaint":
            return "image.outpaint"
        if job.request.constraints.get("edit_mode") == "multi_reference":
            return "image.multi_reference_edit"
        if job.request.constraints.get("edit_mode") == "variation":
            return "image.variation"
        return (
            "image.strict_edit"
            if job.request.constraints.get("strict_edit") is True
            else "image.single_reference_edit"
        )

    def host_identity(self, job_id: str) -> HostIdentity | None:
        """The Host identity this job runs under, when it has one.

        Direction and evaluation both need it to reach the AI gateway. A local
        job simply has none, and those steps degrade rather than fail.
        """
        execution = self._host_executions.get(job_id)
        return execution.identity if execution is not None else None

    def resolve_profiles(self, request: JobRequest) -> dict[str, Any]:
        requested = {
            "character": request.constraints.get("character_profile_id"),
            "style": request.constraints.get("style_profile_id"),
        }
        requested_role_values = request.constraints.get("creative_plan", {}).get("reference_roles", [])
        if all(value is None for value in requested.values()) and not requested_role_values:
            return {}
        profiles: dict[str, Any] = {}
        reference_asset_ids: list[str] = []
        prompt_parts: list[str] = []
        for expected_kind, profile_id in requested.items():
            if profile_id is None:
                continue
            if not isinstance(profile_id, str):
                raise ProfileResolutionError(
                    "invalid_profile_id", f"{expected_kind} profile ID must be a string"
                )
            try:
                profile = self.store.get_profile(profile_id)
            except KeyError as exc:
                raise ProfileResolutionError(
                    "profile_not_found", f"{expected_kind} profile was not found"
                ) from exc
            if profile.kind != expected_kind:
                raise ProfileResolutionError(
                    "profile_kind_mismatch", f"expected a {expected_kind} profile"
                )
            collection = None
            if profile.reference_collection_id is not None:
                try:
                    collection = self.store.get_reference_collection(profile.reference_collection_id)
                except KeyError as exc:
                    raise ProfileResolutionError(
                        "reference_collection_not_found", "profile reference collection was not found"
                    ) from exc
                for asset_id in collection.asset_ids:
                    try:
                        asset = self.store.get_asset(asset_id)
                    except KeyError as exc:
                        raise ProfileResolutionError(
                            "reference_asset_not_found", "profile reference asset was not found"
                        ) from exc
                    if asset.mime_type != "image/png":
                        raise ProfileResolutionError(
                            "unsupported_reference", "profile references must be PNG assets"
                        )
                    if asset_id not in reference_asset_ids:
                        reference_asset_ids.append(asset_id)
            profiles[expected_kind] = {
                "profile": profile.model_dump(mode="json"),
                "reference_collection": collection.model_dump(mode="json") if collection else None,
            }
            prompt_parts.append(profile_prompt(profile))
        combined_references = list(dict.fromkeys(
            [item.resolved_asset_id for item in request.inputs] + reference_asset_ids
        ))
        if len(combined_references) > 4:
            raise ProfileResolutionError(
                "profile_reference_limit",
                "combined job and profile references may contain at most four assets",
            )
        inferred_roles: dict[str, str] = {}
        for expected_kind, value in profiles.items():
            collection_value = value.get("reference_collection")
            if not isinstance(collection_value, dict):
                continue
            stored_roles = collection_value.get("roles", {})
            for asset_id in collection_value.get("asset_ids", []):
                inferred_roles[str(asset_id)] = str(stored_roles.get(asset_id, expected_kind))
        role_values = requested_role_values
        if not isinstance(role_values, list) or len(role_values) > 4:
            raise ProfileResolutionError("invalid_reference_roles", "reference roles are invalid")
        role_overrides: dict[str, dict[str, Any]] = {}
        allowed_roles = {
            "identity", "style", "pose", "composition", "clothing", "palette", "prop", "environment"
        }
        for value in role_values:
            if not isinstance(value, dict) or set(value) != {"asset_id", "role", "strength"}:
                raise ProfileResolutionError("invalid_reference_roles", "reference roles are invalid")
            asset_id = value.get("asset_id")
            role = value.get("role")
            strength = value.get("strength")
            if (
                asset_id not in combined_references
                or role not in allowed_roles
                or not isinstance(strength, (int, float))
                or isinstance(strength, bool)
                or not 0 <= float(strength) <= 1
                or asset_id in role_overrides
            ):
                raise ProfileResolutionError("invalid_reference_roles", "reference roles are invalid")
            role_overrides[str(asset_id)] = {
                "asset_id": str(asset_id), "role": str(role), "strength": float(strength)
            }
        role_asset_ids = list(dict.fromkeys([*reference_asset_ids, *role_overrides]))
        resolved_roles = [
            role_overrides.get(asset_id, {
                "asset_id": asset_id,
                "role": inferred_roles.get(asset_id, "identity"),
                "strength": 1.0,
            })
            for asset_id in role_asset_ids
        ]
        if resolved_roles:
            prompt_parts.append(
                "Reference image roles: " + ", ".join(item["role"] for item in resolved_roles)
            )
        return {
            "profiles": profiles,
            "reference_asset_ids": reference_asset_ids,
            "reference_roles": resolved_roles,
            "prompt": "\n".join(prompt_parts),
        }

    def _validate_input_assets(self, job: Job) -> None:
        if job.request.operation == "asset.pack":
            if job.request.profile == REFERENCE_SET_PROFILE:
                if (job.request.output.format != "zip" or job.request.output.count != 1
                        or job.request.model_policy != "auto" or job.request.qa.semantic
                        or job.request.qa.max_regeneration_attempts != 0):
                    raise WorkerFailure("unsupported_pack_profile", "reference sets require one deterministic ZIP")
                try:
                    spec = parse_reference_spec(job.request.constraints)
                except ReferenceSetError as exc:
                    raise WorkerFailure("invalid_reference_set", str(exc)) from exc
                requested = [item.resolved_asset_id for item in job.request.inputs]
                if sorted(requested) != spec.asset_ids():
                    raise WorkerFailure("invalid_reference_set", "reference inputs must match every declared Asset once")
                return
            if job.request.profile == "3d.project.glb":
                if (
                    job.request.output.format != "zip"
                    or job.request.output.count != 1
                    or job.request.model_policy != "auto"
                    or job.request.qa.semantic
                    or job.request.qa.max_regeneration_attempts != 0
                ):
                    raise WorkerFailure(
                        "unsupported_pack_profile",
                        "3d.project.glb requires one deterministic ZIP output with automatic routing",
                    )
                try:
                    parse_compile_options(job.request.constraints)
                except BlenderCompileError as exc:
                    raise WorkerFailure("invalid_compile_options", str(exc)) from exc
                if len(job.request.inputs) != 1:
                    raise WorkerFailure("invalid_pack", "3d.project.glb requires exactly one input asset")
                try:
                    source = self.store.get_asset(job.request.inputs[0].resolved_asset_id)
                except KeyError as exc:
                    raise WorkerFailure("asset_not_found", "3D source asset was not found") from exc
                if source.mime_type != "model/gltf-binary":
                    raise WorkerFailure("unsupported_reference", "3d.project.glb requires one GLB input")
                return
            if (
                job.request.profile != "m5.companion.pack"
                or job.request.output.format != "zip"
                or job.request.output.count != 1
                or job.request.model_policy != "auto"
                or job.request.qa.semantic
                or job.request.qa.max_regeneration_attempts != 0
            ):
                raise WorkerFailure(
                    "unsupported_pack_profile",
                    "asset.pack requires one deterministic m5.companion.pack ZIP output",
                )
            if set(job.request.constraints) != {"pack_name", "entries"}:
                raise WorkerFailure("invalid_pack", "M5 companion pack constraints are pack_name and entries only")
            try:
                entries = parse_m5_pack_entries(job.request.constraints.get("entries"))
            except M5CompanionError as exc:
                raise WorkerFailure("invalid_pack", str(exc)) from exc
            requested = [item.resolved_asset_id for item in job.request.inputs]
            mapped = [entry.asset_id for entry in entries]
            if len(set(requested)) != len(requested) or set(requested) != set(mapped):
                raise WorkerFailure("invalid_pack", "pack entries must map every input asset exactly once")
            try:
                assets = [self.store.get_asset(asset_id) for asset_id in requested]
            except KeyError as exc:
                raise WorkerFailure("asset_not_found", "pack input asset was not found") from exc
            if any(asset.mime_type != "image/png" for asset in assets):
                raise WorkerFailure("unsupported_reference", "M5 companion packs require PNG inputs")
            return
        if is_m5_profile(job.request.profile):
            if job.request.profile == "m5.companion.pack" or job.request.operation not in {
                "image.generate", "image.edit"
            }:
                raise WorkerFailure("unsupported_profile", "M5 companion profile does not match the operation")
            if (
                job.request.output.format != "png"
                or job.request.constraints.get("width") != 1280
                or job.request.constraints.get("height") != 960
            ):
                raise WorkerFailure(
                    "invalid_dimensions", "M5 companion image jobs require exact 1280x960 PNG output"
                )
        if job.request.operation == "video.generate":
            assets = []
            for item in job.request.inputs:
                try:
                    assets.append(self.store.get_asset(item.resolved_asset_id))
                except KeyError as exc:
                    raise WorkerFailure("asset_not_found", "video input asset was not found") from exc
            # 動画を入力に取れるのは、画像 1 枚 + 動画 1 本（character_animate）だけ。
            if len(assets) == 2 and self._is_character_animate(job):
                return
            if any(asset.mime_type not in self.VIDEO_INPUT_IMAGE_SUFFIXES for asset in assets):
                raise WorkerFailure(
                    "unsupported_reference",
                    "video.generate takes PNG, JPEG or WebP images as inputs; "
                    "a video input is accepted only as one image plus one mp4/webm driving video",
                )
            return
        if job.request.operation != "image.edit":
            return
        edit_mode = job.request.constraints.get("edit_mode", "reference")
        expected_multi = edit_mode == "multi_reference"
        if (expected_multi and not 2 <= len(job.request.inputs) <= 4) or (
            not expected_multi and len(job.request.inputs) != 1
        ):
            raise WorkerFailure(
                "invalid_reference_count",
                "multi-reference edit requires 2..4 inputs; other image.edit modes require exactly one",
            )
        try:
            source = self.store.get_asset(job.request.inputs[0].resolved_asset_id)
            source_path = self.store.asset_path(source.id)
        except KeyError as exc:
            raise WorkerFailure("asset_not_found", "source image asset was not found") from exc
        try:
            references = [self.store.get_asset(item.resolved_asset_id) for item in job.request.inputs[1:]]
        except KeyError as exc:
            raise WorkerFailure("asset_not_found", "reference image asset was not found") from exc
        if source.mime_type != "image/png" or any(item.mime_type != "image/png" for item in references):
            raise WorkerFailure("unsupported_reference", "image.edit currently requires PNG source assets")
        if is_m5_profile(job.request.profile):
            try:
                validate_m5_image(source_path, str(job.request.profile))
            except M5CompanionError as exc:
                raise WorkerFailure("m5_validation_failed", str(exc)) from exc
        strict = job.request.constraints.get("strict_edit", False)
        if not isinstance(strict, bool):
            raise WorkerFailure("invalid_constraint", "strict_edit must be a boolean")
        if edit_mode not in {
            "reference", "variation", "inpaint", "outpaint", "multi_reference",
            "upscale", "deblur", "erase", "masked_edit",
        }:
            raise WorkerFailure("invalid_constraint", "edit_mode is unsupported")
        if edit_mode == "masked_edit":
            # 塗った所は「指す場所」であって守る範囲ではない。守る保証を
            # 名乗らせない — 名乗ると、核が後段で守れたことを検証してしまう。
            if strict:
                raise WorkerFailure(
                    "invalid_constraint", "masked_edit does not keep the unpainted pixels",
                )
            mask_id = job.request.constraints.get("editable_mask_asset_id")
            if not isinstance(mask_id, str) or not mask_id.startswith("asset_"):
                raise WorkerFailure(
                    "invalid_edit_mask", "masked_edit requires editable_mask_asset_id",
                )
            try:
                mask = self.store.get_asset(mask_id)
            except KeyError as exc:
                raise WorkerFailure("invalid_edit_mask", "edit mask asset was not found") from exc
            if mask.mime_type != "image/png":
                raise WorkerFailure("invalid_edit_mask", "edit mask must be a PNG asset")
            if (mask.width, mask.height) != (source.width, source.height):
                raise WorkerFailure(
                    "invalid_edit_mask", "edit mask must match the source dimensions",
                )
            return
        if edit_mode == "erase":
            # 塗った所を周りから埋める。何を描くかの指示は取らないが、
            # どこを消すかは要る。寸法も倍率も動かない。
            if strict:
                raise WorkerFailure("invalid_constraint", "erasing does not take strict_edit")
            mask_id = job.request.constraints.get("editable_mask_asset_id")
            if not isinstance(mask_id, str) or not mask_id.startswith("asset_"):
                raise WorkerFailure("invalid_edit_mask", "erasing requires editable_mask_asset_id")
            try:
                mask = self.store.get_asset(mask_id)
            except KeyError as exc:
                raise WorkerFailure("invalid_edit_mask", "edit mask asset was not found") from exc
            if mask.mime_type != "image/png":
                raise WorkerFailure("invalid_edit_mask", "edit mask must be a PNG asset")
            if (mask.width, mask.height) != (source.width, source.height):
                raise WorkerFailure("invalid_edit_mask", "edit mask must match the source dimensions")
            for key in ("width", "height"):
                if key in job.request.constraints:
                    raise WorkerFailure(
                        "invalid_constraint", "erasing keeps the size it was given",
                    )
            return
        if edit_mode in {"upscale", "deblur"}:
            # 拡大もブレ補正も塗る所も広げる所も無い。マスクを受けると、守られるものが
            # あるように見える。出す寸法は倍率だけで決まるので指定も受けない。
            if strict:
                raise WorkerFailure("invalid_constraint", "upscale does not take strict_edit")
            if "editable_mask_asset_id" in job.request.constraints:
                raise WorkerFailure("invalid_constraint", "upscale does not take an edit mask")
            for key in ("width", "height"):
                if key in job.request.constraints:
                    raise WorkerFailure(
                        "invalid_constraint", "this repair derives its size from the model's scale",
                    )
            return
        if strict and edit_mode == "variation":
            raise WorkerFailure("invalid_constraint", "variation cannot request strict_edit")
        if edit_mode == "inpaint" and not strict:
            raise WorkerFailure("invalid_constraint", "inpaint requires strict_edit")
        if edit_mode == "outpaint":
            if not strict:
                raise WorkerFailure("invalid_constraint", "outpaint requires strict_edit")
            if "editable_mask_asset_id" in job.request.constraints:
                raise WorkerFailure("invalid_constraint", "outpaint derives its mask and does not accept one")
            width = job.request.constraints.get("width")
            height = job.request.constraints.get("height")
            if (
                not isinstance(width, int)
                or isinstance(width, bool)
                or not isinstance(height, int)
                or isinstance(height, bool)
                or width % 16
                or height % 16
            ):
                raise WorkerFailure("invalid_dimensions", "outpaint dimensions must be integer multiples of 16")
            try:
                outpaint_plan(source_path, width, height)
            except StrictEditError as exc:
                raise WorkerFailure("invalid_dimensions", str(exc)) from exc
            return
        if edit_mode == "multi_reference" and strict:
            raise WorkerFailure("invalid_constraint", "multi-reference edit cannot request strict_edit")
        if not strict and "editable_mask_asset_id" in job.request.constraints:
            raise WorkerFailure("invalid_constraint", "editable_mask_asset_id requires strict_edit")
        if not strict:
            return
        mask_id = job.request.constraints.get("editable_mask_asset_id")
        if not isinstance(mask_id, str) or not mask_id.startswith("asset_"):
            raise WorkerFailure("invalid_edit_mask", "strict edit requires editable_mask_asset_id")
        try:
            mask = self.store.get_asset(mask_id)
            mask_path = self.store.asset_path(mask.id)
        except KeyError as exc:
            raise WorkerFailure("invalid_edit_mask", "edit mask asset was not found") from exc
        if mask.mime_type != "image/png":
            raise WorkerFailure("invalid_edit_mask", "edit mask must be a PNG asset")
        for key, actual in (("width", source.width), ("height", source.height)):
            requested = job.request.constraints.get(key, actual)
            if requested != actual:
                raise WorkerFailure("invalid_dimensions", "strict edit dimensions must match the source image")
        try:
            strict_edit_plan(source_path, mask_path)
        except StrictEditError as exc:
            raise WorkerFailure("invalid_edit_mask", str(exc)) from exc
        if is_m5_profile(job.request.profile):
            try:
                validate_m5_edit_mask(mask_path, str(job.request.profile))
            except M5CompanionError as exc:
                raise WorkerFailure("invalid_edit_mask", str(exc)) from exc

    async def _execute_reference_pack(self, job: Job, reporter: HostJobReporter | None) -> None:
        await self._update(job.id, reporter, status=JobStatus.RUNNING, phase="validate", progress=0.1)
        root = contained(self.store.work_dir, self.store.work_dir / job.id)
        root.mkdir(mode=0o700)
        output = root / "reference-set.zip"
        spec = parse_reference_spec(job.request.constraints)
        stopped = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(
            build_reference_set, self.store, spec, output,
            canceled=lambda: stopped.is_set() or self.store.cancel_requested(job.id),
        ))
        try:
            manifest = await asyncio.shield(task)
        except asyncio.CancelledError:
            stopped.set()
            # Drain the bounded writer before _run_one removes its staging directory.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise
        except ReferenceSetCanceled:
            await self._finish_canceled(job.id, reporter)
            return
        except ReferenceSetError as exc:
            raise WorkerFailure("invalid_reference_set", str(exc)) from exc
        if self.store.cancel_requested(job.id):
            await self._finish_canceled(job.id, reporter)
            return
        now = utc_now()
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        asset = Asset(
            id=f"asset_{uuid.uuid4().hex}", job_id=job.id, parent_asset_ids=spec.asset_ids(),
            mime_type="application/zip", size_bytes=output.stat().st_size, sha256=digest,
            suggested_filename="reference-set.zip", provenance_id=f"prov_{uuid.uuid4().hex}", created_at=now,
        )
        provenance = Provenance(
            id=asset.provenance_id, asset_id=asset.id, parent_asset_ids=asset.parent_asset_ids,
            operation="asset.pack", intent=job.request.intent,
            model_id="media-forge/reference-set-packer", model_version="1.0.0",
            weights_hash="sha256:" + "0" * 64, license="derived-from-parent-assets",
            runtime_adapter="deterministic.reference-set", runtime_version="1.0.0",
            tool_versions={"media-forge": __version__, REFERENCE_SET_PROFILE: "1.0.0"}, seed=0,
            parameters={"profile": REFERENCE_SET_PROFILE, "manifest": manifest.model_dump(mode="json")},
            reference_asset_hashes={item.asset_id: item.source_sha256 for item in manifest.images},
            postprocessing=["reference_set.package", "zip.reproducible"],
            validation=[{"validator": "reference_set.package", "status": "passed"},
                        {"validator": "reference_set.visual_consistency", "status": "not_checked"}],
            warnings=["reference views require visual consistency review"], output_sha256=digest, created_at=now,
        )
        # No await between publication and local terminal commit. Terminal transport
        # below can be retried by the existing outbox without rerunning the packer.
        self.store.register_asset(asset, provenance, output)
        try:
            terminal = self.store.update_job(job.id, status=JobStatus.SUCCEEDED, phase=None,
                                            progress=1, asset_ids=[asset.id], preserve_terminal=True)
        except BaseException:
            self.store.delete_asset(asset.id)
            raise
        if terminal.status != JobStatus.SUCCEEDED:
            self.store.delete_asset(asset.id)
            return
        await self._update(job.id, reporter, status=JobStatus.SUCCEEDED,
                           phase="package", progress=1, asset_ids=[asset.id])

    async def _execute_m5_pack(self, job: Job, reporter: HostJobReporter | None) -> None:
        await self._update(job.id, reporter, status=JobStatus.RUNNING, phase="validate", progress=0.1)
        root = contained(self.store.work_dir, self.store.work_dir / job.id)
        root.mkdir(mode=0o700)
        output = contained(root, root / "companion-pack.zip")
        entries = parse_m5_pack_entries(job.request.constraints.get("entries"))
        assets = {entry.asset_id: self.store.get_asset(entry.asset_id) for entry in entries}
        paths = {asset_id: self.store.asset_path(asset_id) for asset_id in assets}
        hashes = {asset_id: asset.sha256 for asset_id, asset in assets.items()}
        try:
            manifest, validation = await asyncio.to_thread(
                build_m5_pack,
                output,
                pack_name=str(job.request.constraints.get("pack_name", "companion")),
                entries=entries,
                asset_paths=paths,
                asset_hashes=hashes,
            )
        except M5CompanionError as exc:
            raise WorkerFailure("m5_validation_failed", str(exc)) from exc
        if output.stat().st_size > MAX_ARTIFACT_BYTES:
            raise WorkerFailure("artifact_too_large", "M5 companion pack exceeded the 64 MiB artifact bound")
        await self._update(job.id, reporter, phase="register_asset", progress=0.9)
        digest = hashlib.sha256(output.read_bytes()).hexdigest()
        now = utc_now()
        asset_id = f"asset_{uuid.uuid4().hex}"
        provenance_id = f"prov_{uuid.uuid4().hex}"
        parent_ids = [entry.asset_id for entry in entries]
        pack_name = str(job.request.constraints.get("pack_name", "companion"))
        asset = Asset(
            id=asset_id,
            job_id=job.id,
            parent_asset_ids=parent_ids,
            mime_type="application/zip",
            width=None,
            height=None,
            size_bytes=output.stat().st_size,
            sha256=digest,
            suggested_filename=f"{pack_name}-m5-companion.zip",
            provenance_id=provenance_id,
            created_at=now,
        )
        provenance = Provenance(
            id=provenance_id,
            asset_id=asset_id,
            parent_asset_ids=parent_ids,
            operation="asset.pack",
            intent=job.request.intent,
            model_id="media-forge/m5-companion-packer",
            model_version="1.0.0",
            weights_hash="sha256:" + "0" * 64,
            license="derived-from-parent-assets",
            runtime_adapter="deterministic.m5-companion-pack",
            runtime_version="1.0.0",
            tool_versions={"media-forge": __version__, "m5.companion.pack": "1.0.0"},
            seed=0,
            parameters={
                "profile": job.request.profile,
                "pack_name": pack_name,
                "manifest": manifest,
            },
            reference_asset_hashes=hashes,
            postprocessing=["m5.validate", "m5.atlas", "zip.reproducible"],
            validation=validation,
            warnings=[],
            output_sha256=digest,
            created_at=now,
        )
        self.store.register_asset(asset, provenance, output)
        await self._update(
            job.id,
            reporter,
            status=JobStatus.SUCCEEDED,
            phase="package",
            progress=1,
            asset_ids=[asset.id],
        )

    async def _execute_3d_pack(self, job: Job, reporter: HostJobReporter | None) -> None:
        await self._update(job.id, reporter, status=JobStatus.RUNNING, phase="validate", progress=0.1)
        root = contained(self.store.work_dir, self.store.work_dir / job.id)
        root.mkdir(mode=0o700)
        source = self.store.get_asset(job.request.inputs[0].resolved_asset_id)
        try:
            options = parse_compile_options(job.request.constraints)
        except BlenderCompileError as exc:
            raise WorkerFailure("invalid_compile_options", str(exc)) from exc
        try:
            if self.blender_runtime_resolver is None:
                package, manifest, validation = await compile_project_package(
                    self.store.asset_path(source.id), root, options=options,
                    cancel_requested=lambda: self.store.cancel_requested(job.id),
                    process_timeout_sec=self.blender_timeout_sec,
                )
            else:
                with self.blender_runtime_resolver.g8_reference() as runtime:
                    package, manifest, validation = await compile_project_package(
                        self.store.asset_path(source.id), root, options=options,
                        cancel_requested=lambda: self.store.cancel_requested(job.id),
                        process_timeout_sec=self.blender_timeout_sec,
                        runtime=runtime,
                        resolved_runtime_required=True,
                    )
        except BlenderCompileCanceled:
            await self._finish_canceled(job.id, reporter)
            return
        except BlenderCompileError as exc:
            raise WorkerFailure("blender_compile_failed", str(exc)) from exc
        if package.stat().st_size > MAX_ARTIFACT_BYTES:
            raise WorkerFailure("artifact_too_large", "3D project package exceeded the 64 MiB artifact bound")
        await self._update(job.id, reporter, phase="register_asset", progress=0.9)
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        now = utc_now()
        asset_id = f"asset_{uuid.uuid4().hex}"
        provenance_id = f"prov_{uuid.uuid4().hex}"
        asset = Asset(
            id=asset_id,
            job_id=job.id,
            parent_asset_ids=[source.id],
            mime_type="application/zip",
            width=None,
            height=None,
            size_bytes=package.stat().st_size,
            sha256=digest,
            suggested_filename=f"media-forge-project-{job.id[4:12]}.zip",
            provenance_id=provenance_id,
            created_at=now,
        )
        provenance = Provenance(
            id=provenance_id,
            asset_id=asset_id,
            parent_asset_ids=[source.id],
            operation="asset.pack",
            intent=job.request.intent,
            model_id="media-forge/blender-project-compiler",
            model_version=COMPILER_VERSION,
            weights_hash="sha256:" + "0" * 64,
            license="derived-from-parent-assets",
            runtime_adapter="blender.project-compiler",
            runtime_version=BLENDER_VERSION,
            tool_versions={
                "media-forge": __version__,
                "blender": BLENDER_VERSION,
                "compiler.3d-project": COMPILER_VERSION,
                "validator.glb": str(manifest["asset"]["validation_version"]),
            },
            seed=0,
            parameters={"profile": job.request.profile, "manifest": manifest},
            reference_asset_hashes={source.id: source.sha256},
            postprocessing=[str(item["id"]) for item in manifest["operations"]],
            validation=validation,
            warnings=[str(item) for item in manifest["warnings"]],
            output_sha256=digest,
            created_at=now,
        )
        self.store.register_asset(asset, provenance, package)
        await self._update(
            job.id,
            reporter,
            status=JobStatus.SUCCEEDED,
            phase="package",
            progress=1,
            asset_ids=[asset.id],
        )

    def _all_models(self) -> list[ModelDescriptor]:
        """自作分を含む全一覧。LoRA もここに載っている。

        routing と同じ一覧を使う。別に読むと、片方だけが知っている entry が
        できて「選べるのに使えない」が再発する（実測: 自作モデルがそうなった）。
        """
        if self.model_manifest is None or self.hf_home is None:
            return []
        extra_models, extra_catalog, measurements = (
            self.extra_manifests() if self.extra_manifests is not None else ([], [], {})
        )
        try:
            return list(ModelRegistry.load(
                self.model_manifest,
                hf_home=self.hf_home,
                catalog_manifest=self.model_catalog_manifest,
                model_store_root=self.model_store_root,
                extra_models=extra_models,
                extra_catalog=extra_catalog,
                measurements=measurements,
            ).all())
        except ModelRegistryError as exc:
            raise WorkerFailure("model_registry_invalid", str(exc)) from exc

    MAX_LORAS = 4

    def _required_lora_family(
        self, job: Job, models: tuple[ModelDescriptor, ...]
    ) -> str:
        """Resolve the one base family implied by the user's LoRA choices."""
        requested = self._requested_loras(job)
        if not requested:
            return ""
        available = {item.model_id: item for item in models if item.is_lora}
        families: set[str] = set()
        for row in requested:
            lora = available.get(row["model_id"])
            if lora is None or not lora.installed or lora.local_path is None:
                raise WorkerFailure(
                    "lora_not_installed", f"{row['model_id']} が導入されていません"
                )
            family = normalize_base_model(lora.base_model)
            if not family:
                raise WorkerFailure(
                    "lora_family_unknown", f"{lora.display_name or lora.model_id} の系統が不明です"
                )
            if family not in LORA_BASE_FAMILIES:
                # 取り込んで保存はしてあるが、載せる土台がこの製品にまだ無い。
                raise WorkerFailure(
                    "lora_no_base_yet",
                    f"この LoRA を載せる土台がまだありません（{lora.base_model}）",
                )
            families.add(family)
        if len(families) != 1:
            raise WorkerFailure(
                "lora_incompatible", "異なる系統の LoRA は同時に使えません"
            )
        return next(iter(families))

    def _requested_loras(self, job: Job) -> list[dict[str, Any]]:
        value = job.request.constraints.get("loras") or []
        if not isinstance(value, list):
            raise WorkerFailure("invalid_loras", "LoRA の指定が正しくありません")
        if len(value) > self.MAX_LORAS:
            raise WorkerFailure(
                "invalid_loras", f"LoRA は {self.MAX_LORAS} 個までです"
            )
        rows: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict) or not isinstance(item.get("model_id"), str):
                raise WorkerFailure("invalid_loras", "LoRA の指定が正しくありません")
            weight = item.get("weight", 1.0)
            if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0 <= weight <= 2:
                raise WorkerFailure("invalid_loras", "LoRA の強さは 0〜2 で指定してください")
            rows.append({"model_id": item["model_id"], "weight": float(weight)})
        return rows

    def _resolved_loras(self, job: Job, selected: ModelDescriptor) -> list[dict[str, Any]]:
        """要求された LoRA を、載せられるものだけに絞って経路に変える。

        系統が合わない LoRA は次元が合わずに落ちるか、運が悪いと形だけ通って
        絵が崩れる。落ちる方がまだよいが、どちらも起きる前にここで断る。
        """
        requested = self._requested_loras(job)
        if not requested:
            return []
        available = {item.model_id: item for item in self._all_models() if item.is_lora}
        target = normalize_base_model(selected.base_model)
        if target in TWO_LORA_FAMILIES and len(requested) > 2:
            raise WorkerFailure(
                "invalid_loras", "この土台に載せられる LoRA は 2 本までです"
            )
        resolved: list[dict[str, Any]] = []
        for row in requested:
            lora = available.get(row["model_id"])
            if lora is None or not lora.installed or lora.local_path is None:
                raise WorkerFailure("lora_not_installed", f"{row['model_id']} が導入されていません")
            family = normalize_base_model(lora.base_model)
            if not target or family != target:
                raise WorkerFailure(
                    "lora_incompatible",
                    f"{lora.display_name or lora.model_id} は {lora.base_model} 用です。"
                    f"選んだモデルの系統（{selected.base_model or '不明'}）には載せられません",
                )
            path = lora.local_path if lora.local_path.is_file() else next(
                iter(sorted(lora.local_path.rglob("*.safetensors"))), None
            )
            if path is None:
                raise WorkerFailure("lora_not_installed", f"{row['model_id']} の本体が見つかりません")
            resolved.append({
                "id": lora.model_id, "path": str(path), "weight": row["weight"],
                "base_model": lora.base_model,
            })
        return resolved

    def _lora_trigger_words(self, job: Job, selected: ModelDescriptor) -> str:
        """載せる LoRA が要求する語をまとめる。

        既に prompt に入っている語は足さない。二重に入れても効きは強く
        ならないが、他の語の重みが薄まる。
        """
        try:
            rows = self._requested_loras(job)
        except WorkerFailure:
            return ""
        if not rows:
            return ""
        available = {item.model_id: item for item in self._all_models() if item.is_lora}
        existing = job.request.intent.lower()
        words: list[str] = []
        for row in rows:
            lora = available.get(row["model_id"])
            for word in (lora.trigger_words if lora else ()):
                if word.lower() not in existing and word not in words:
                    words.append(word)
        return ", ".join(words)

    # 動画の既定。frames と fps は catalog が持たないので、実測した長さから置く。
    # 33 フレーム / 16 fps は 2.06 秒で、512x320 30 steps を 144.6 秒で作れた設定である。
    DEFAULT_VIDEO_FRAMES = 33
    DEFAULT_VIDEO_FPS = 16

    def _resolved_video_request(self, job: Job, selected: ModelDescriptor) -> dict[str, Any]:
        """公開要求にモデルの寸法を持ち込ませない。埋めるのはここである。

        画面は `constraints: {}` を送る。どのモデルが選ばれるか知らないのだから
        それが正しい。worker 側で既定を持つと、モデルを増やすたびに worker の
        固定値が全部に掛かる。選んだモデルの実測既定から、ここで決める。
        指定された値は動かさない。
        """
        request = job.request.model_dump(mode="json")
        constraints = dict(request.get("constraints") or {})
        if constraints.get("width") is None:
            constraints["width"] = selected.native_width or 512
        if constraints.get("height") is None:
            constraints["height"] = selected.native_height or 320
        # 正規化が偶数しか受けない。奇数のまま渡すと生成の後で断られる。
        constraints["width"] = int(constraints["width"]) - int(constraints["width"]) % 2
        constraints["height"] = int(constraints["height"]) - int(constraints["height"]) % 2
        if constraints.get("steps") is None:
            constraints["steps"] = selected.default_steps or 30
        if constraints.get("frames") is None:
            # Animate-2 は 49 フレーム（1 区間）で実測した。
            constraints["frames"] = 49 if selected.runtime_adapter == ANIMATE2_ADAPTER else self.DEFAULT_VIDEO_FRAMES
        if constraints.get("fps") is None:
            constraints["fps"] = self.DEFAULT_VIDEO_FPS
        request["constraints"] = constraints
        return request

    def _resolved_request(self, job: Job, selected: ModelDescriptor) -> dict[str, Any]:
        """要求に、そのモデル本来の設定を埋めてから worker に渡す。

        worker は寸法も歩数も決めない。決めるのはここである。埋めないと
        worker 側の固定既定が全モデルに掛かり、蒸留済みでないモデルは必ず
        崩れる（SDXL を 4 歩で回した絵がそれだった）。

        利用者が指定した値は動かさない。指定が無かったところだけを埋める。
        寸法は、比を保ったままそのモデルが学習した面積に寄せる。総画素を
        増やすと、モデルが見たことのない広さになり同じ被写体が 2 つ並ぶ。
        """
        request = job.request.model_dump(mode="json")
        constraints = dict(request.get("constraints") or {})
        if constraints.get("steps") is None and selected.default_steps is not None:
            constraints["steps"] = selected.default_steps
        if constraints.get("edit_mode") in {"upscale", "deblur", "erase"}:
            # 倍率は重みが持っている。掛け算をここでやらないと、画面と worker の
            # 二か所に同じ計算が現れて、別の倍率の重みを足したとき片方だけ直る。
            return self._resolved_upscale_request(job, selected, request, constraints)
        native = selected.native_width, selected.native_height
        width, height = constraints.get("width"), constraints.get("height")
        strict = (
            job.request.operation == "image.edit"
            and constraints.get("strict_edit") is True
        )
        if all(isinstance(side, int) for side in native) and not strict:
            # 編集は元画像の画面をそのまま使う。寄せると元と重ならなくなる。
            if width is None or height is None:
                constraints["width"], constraints["height"] = native
            elif isinstance(width, int) and isinstance(height, int):
                native_qwen = selected.runtime_adapter == "native.stable-diffusion-cpp-qwen-image-21"
                if (native_qwen or isinstance(constraints.get("scene_texture"), dict)
                        or self._reference_edit_profile(job, selected)):
                    # Admission bounds each side at 1024. Area-based snapping
                    # expands a 1024x768 canvas beyond 1024 and exceeds that
                    # measured envelope. Keep the admitted canvas, aligned to
                    # the runtime's pixel grid; output conformance retains
                    # the caller's requested dimensions.
                    multiple = 32 if native_qwen else 16
                    constraints["width"], constraints["height"] = (
                        max(256, width // multiple * multiple), max(256, height // multiple * multiple),
                    )
                else:
                    constraints["width"], constraints["height"] = snap_to_native(
                        width, height, int(native[0])
                    )
        request["constraints"] = constraints
        return request

    def _worker_intent(self, job: Job, intent: str, selected: ModelDescriptor | None) -> str:
        """worker へ渡す文言を、一箇所で順に組む。

        以前はここが三つの独立した代入で、後のものが前のものを
        `job.request.intent` から作り直していた。profile を付けた job では、
        直前に足した LoRA の起動語がそれで消えていた（起動語の無い LoRA は
        何も起こさないので、静かに効かない）。足す順に一本化する。

        背景の指示は最後に置く。brief が決めた背景は、呼び出し側の文言にも
        profile の作風にも LoRA の起動語にも譲らない。
        """
        trigger = self._lora_trigger_words(job, selected) if selected is not None else ""
        if trigger:
            intent = f"{intent}, {trigger}"
        snapshot = self.store.job_profile_snapshot(job.id)
        if snapshot.get("prompt"):
            intent = f"{intent}\n{snapshot['prompt']}"
        return self._directed_intent(job, intent)

    @staticmethod
    def _redraws_whole_image(job: Job) -> bool:
        """この job は画を丸ごと描き直すか。

        生成と、守る画素を持たない編集がこれにあたる。守る側（strict_edit /
        inpaint / outpaint）と、倍率で寸法が決まる直し（upscale / deblur /
        erase）は自前の不変量を持っているので、生成と同じ後処理は掛けない。
        """
        if job.request.operation == "image.generate":
            return True
        if job.request.operation != "image.edit":
            return False
        if job.request.constraints.get("strict_edit") is True:
            return False
        return job.request.constraints.get("edit_mode", "reference") in WHOLE_IMAGE_EDIT_MODES

    def _alpha_required(self, job: Job) -> bool:
        """用途が透過を求めているか。

        編集では用途を推し量らない。生成は文言から用途を拾うが（呼び出し側は
        散文でしか書かない）、編集で同じことをすると「歩いている sprite」と
        書いただけの写真の手直しが、頼まれてもいない背景抜きを受けてしまう。
        編集で抜くのは、呼び出し側が asset_brief で名指ししたときだけにする。
        """
        if not self._redraws_whole_image(job):
            return False
        if job.request.operation == "image.edit":
            try:
                brief = parse_brief(job.request.constraints.get("asset_brief"))
            except AssetBriefError:
                logger.warning("job %s carries an unreadable asset_brief", job.id)
                return False
            return effective_alpha_intent(brief) == "required"
        brief, _resolved = self._brief_context(job)
        return effective_alpha_intent(brief) == "required"

    def _directed_intent(self, job: Job, intent: str) -> str:
        """透過を求められているなら、抜ける背景で描くよう worker への文言だけ足す。

        拡散モデルは alpha を出さない。透過は後処理で作るしかなく、後処理が
        当てにできるのは平らな単色背景だけである（`cutout`）。風景の中に
        置かれた被写体を抜こうとすれば被写体を削る。

        足すのは worker へ渡す複製に対してだけである。`job.request.intent` は
        評価器の判定基準であり資産名の素でもあるので、利用者が書いた文言を
        こちらの都合で書き換えない。
        """
        if not self._alpha_required(job):
            return intent
        if self._can_matte():
            # 形を推定して抜けるなら、背景を縛る理由が無い。単色背景の指示は
            # 「風景なし・影なし・地面なし・縁に触れるな」まで含んでおり、
            # 透過を頼むだけで作れる絵が狭まっていた。呼び出し側が書いた背景は
            # そのまま通す——抜くのに背景の種類を選ばない。
            return intent
        # 背景の注文はここで落とす。残したまま単色背景を頼むと、一つの
        # プロンプトが二つの違う背景を要求することになる。
        return f"{without_background_clauses(intent)}\n\n{FLAT_BACKGROUND_DIRECTIVE}"

    def _can_matte(self) -> bool:
        """形を推定して抜ける構成か。

        生成を頼む前に決まっている必要がある——抜き方によって、worker へ渡す
        文言が変わるからである。
        """
        return (
            self.image_runtime_python is not None
            and self.image_runtime_python.is_file()
            and self._matting_weights() is not None
        )

    # 出せる画素数の上限。取り込みの上限と同じ値を使う（別に持つと片方だけ動く）。
    # ここを超えたものは保存も検証もできないので、作らせてから断るのではなく
    # 受付で断る。
    MAX_OUTPUT_PIXELS = MAX_IMPORT_PIXELS

    def _resolved_upscale_request(
        self, job: Job, selected: ModelDescriptor, request: dict[str, Any],
        constraints: dict[str, Any],
    ) -> dict[str, Any]:
        """Fill the output size from the weights' scale and the size that was asked for.

        直しは標本化しない。歩数も seed も持たず、出す寸法は元画像と倍率だけで
        決まる。決めるのはここで、worker でも画面でもない。

        重みは 1 つの倍率しか持たないが、それを唯一の出す寸法にすると、もう十分に
        大きい荒い写真を持ってきた人に「4 倍にする」以外の道が無くなる。重みの
        倍率の約数までを受ける。約数に限るのは、割り切れる縮小だけが画素の格子を
        保つからである。
        """
        profile = selected.upscale or {}
        scale = int(profile.get("scale") or 0)
        # 1 は「寸法を変えずに直す」である（ブレ補正・消して埋める）。2 以上を
        # 求めると、拡大と同じ経路を通るその 2 つがここで断られる。
        if scale < 1:
            raise WorkerFailure("capability_unavailable", "この直しモデルは倍率を宣言していません")
        try:
            source = self.store.get_asset(job.request.inputs[0].resolved_asset_id)
        except (IndexError, KeyError) as exc:
            raise WorkerFailure("invalid_dimensions", "直す画像がありません") from exc
        if not source.width or not source.height:
            raise WorkerFailure("invalid_dimensions", "直す画像の寸法が分かりません")
        pixels = source.width * source.height
        bound = profile.get("max_source_pixels")
        if bound is not None and pixels > int(bound):
            raise WorkerFailure(
                "resource_limit",
                f"この画像は大きすぎます（{int(bound):,} 画素までを直せます）",
            )
        target = self._upscale_target(constraints, profile, scale, pixels)
        constraints["width"] = source.width * target
        constraints["height"] = source.height * target
        constraints["upscale_scale"] = target
        # 標本化しないものに歩数を渡すと、worker が使わない値を検査することになる。
        constraints.pop("steps", None)
        request["constraints"] = constraints
        return request

    def _upscale_target(
        self, constraints: dict[str, Any], profile: dict[str, Any], scale: int, pixels: int,
    ) -> int:
        """Pick the multiplier to hand the worker, and say why a request cannot have one.

        頼まれた倍率を黙って別の値に読み替えない。作れないなら、代わりに何が
        作れるかを言って断る。読み替えると、頼んだ寸法と返る寸法が違う。
        """
        declared = profile.get("target_scales") or [scale]
        offered = sorted({int(value) for value in declared})
        # 出力の上限に収まるものだけが本当に選べる。画面もここと同じ根拠で出す。
        fits = [value for value in offered if pixels * value * value <= self.MAX_OUTPUT_PIXELS]
        requested = constraints.get("upscale_scale")
        if requested is None:
            # 宣言が無ければ重みの倍率そのまま。今までの動きを変えない。
            # ただし、その倍率では出せない大きさの写真は断る（黙って縮めない）。
            requested = scale
        if isinstance(requested, bool) or not isinstance(requested, int):
            raise WorkerFailure("invalid_constraint", "upscale_scale は整数で指定してください")
        if requested not in offered:
            choices = "・".join(f"{value} 倍" for value in offered)
            raise WorkerFailure(
                "invalid_constraint", f"このモデルで選べるのは {choices} です",
            )
        if requested not in fits:
            if not fits:
                raise WorkerFailure(
                    "resource_limit",
                    f"この画像はどの倍率でも {self.MAX_OUTPUT_PIXELS:,} 画素を超えます",
                )
            choices = "・".join(f"{value} 倍" for value in fits)
            raise WorkerFailure(
                "resource_limit",
                f"この大きさでは {choices} までです"
                f"（{requested} 倍は {self.MAX_OUTPUT_PIXELS:,} 画素を超えます）",
            )
        return requested

    def _expected_runtime_sec(self, job: Job, selected: ModelDescriptor) -> float:
        """How long this particular request should take, where that is knowable.

        たいていの生成では、根拠は 1 枚ぶんの実測しか無い。枚数も解像度も要求ごとに
        変わるので総時間は予測できない。直し（拡大・ブレ補正）だけは違って、費用は
        元画像の面積にほぼ比例し、その係数をモデルが実測値として宣言している。

        宣言があるならそれで見積もる。1 枚ぶんの実測だけで打ち切りを組むと、大きな
        写真は必ず途中で切られる（35.6 秒で測った SwinIR に 12MP を通せば 4 分を
        超える。上限を上げただけでは、受け付けた job が時間切れで落ちる）。
        """
        measured = float(selected.measured_runtime_sec or 0)
        texture = self._measured_edit_profile(job, selected)
        if texture:
            return max(measured, float(texture["measured_runtime_sec"]) * max(
                1.0, job.request.output.count / int(texture["measured_count"]),
            ))
        profile = selected.upscale or {}
        cost = profile.get("per_source_megapixel_sec")
        if cost is None or job.request.constraints.get("edit_mode") not in {"upscale", "deblur"}:
            return measured
        try:
            source = self.store.get_asset(job.request.inputs[0].resolved_asset_id)
        except (IndexError, KeyError):
            return measured
        pixels = (source.width or 0) * (source.height or 0)
        if pixels <= 0:
            return measured
        return max(measured, float(cost) * pixels / 1_000_000)

    @staticmethod
    def _reference_edit_profile(job: Job, selected: ModelDescriptor) -> dict[str, Any] | None:
        if (job.request.operation == "image.edit" and len(job.request.inputs) == 1
                and job.request.constraints.get("edit_mode", "reference") == "reference"
                and job.request.constraints.get("strict_edit") is not True
                and job.request.profile is None
                and not isinstance(job.request.constraints.get("scene_texture"), dict)):
            return selected.reference_edit
        return None

    @classmethod
    def _measured_edit_profile(cls, job: Job, selected: ModelDescriptor) -> dict[str, Any] | None:
        if (job.request.operation == "image.edit" and len(job.request.inputs) == 1
                and job.request.constraints.get("edit_mode", "reference") == "reference"
                and job.request.constraints.get("strict_edit") is not True
                and isinstance(job.request.constraints.get("scene_texture"), dict)):
            return selected.texture_edit
        return cls._reference_edit_profile(job, selected)

    def _validate_generation_limits(self, job: Job, selected: ModelDescriptor) -> None:
        # 詳細設定から来る値。範囲を外れたものは、worker が読み込みを終えて
        # から落ちるより、ここで理由を付けて返す方がよい。
        steps = job.request.constraints.get("steps")
        if steps is not None and (
            isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 50
        ):
            raise WorkerFailure("invalid_steps", "歩数は 1〜50 で指定してください")
        guidance = job.request.constraints.get("guidance_scale")
        if guidance is not None and (
            isinstance(guidance, bool)
            or not isinstance(guidance, (int, float))
            or not 0 <= guidance <= 30
        ):
            raise WorkerFailure("invalid_guidance_scale", "ガイダンスは 0〜30 で指定してください")
        source = None
        if job.request.operation == "image.edit":
            try:
                source = self.store.get_asset(job.request.inputs[0].resolved_asset_id)
            except (IndexError, KeyError):
                pass
        width = job.request.constraints.get("width", source.width if source and source.width else 1024)
        height = job.request.constraints.get("height", source.height if source and source.height else 1024)
        if (
            not isinstance(width, int)
            or isinstance(width, bool)
            or not isinstance(height, int)
            or isinstance(height, bool)
        ):
            raise WorkerFailure("invalid_dimensions", "image dimensions must be integers")
        if (
            job.request.operation == "image.edit"
            and job.request.constraints.get("strict_edit") is True
            and job.request.constraints.get("edit_mode") != "outpaint"
        ):
            mask_id = job.request.constraints.get("editable_mask_asset_id")
            try:
                assert source is not None and isinstance(mask_id, str)
                plan = strict_edit_plan(self.store.asset_path(source.id), self.store.asset_path(mask_id))
            except (AssertionError, KeyError, StrictEditError) as exc:
                raise WorkerFailure("invalid_edit_mask", "strict edit mask could not be bounded") from exc
            # Real strict edit generates only a context-bearing patch, then the
            # worker composes it onto the full canvas and core independently
            # checks protected pixels. Admit against that bounded inference,
            # conservatively including 64px context on each side.
            crop_width = plan.crop_box[2] - plan.crop_box[0]
            crop_height = plan.crop_box[3] - plan.crop_box[1]
            width = max(256, (crop_width + 128 + 15) // 16 * 16)
            height = max(256, (crop_height + 128 + 15) // 16 * 16)
        if width > selected.max_width or height > selected.max_height or width * height > selected.max_pixels:
            raise WorkerFailure(
                "resource_limit",
                "requested image dimensions exceed this model's measured generation envelope",
            )

    @staticmethod
    def _produced_count(output_dir: Path) -> int:
        """今までに何枚できているか。数えられなければ 0 として扱う。"""
        try:
            return sum(1 for item in output_dir.iterdir() if item.is_file())
        except OSError:
            return 0

    async def _reuse_or_spawn_worker(
        self,
        signature: tuple[str, str, str, str],
        executable: Path,
        module: str,
        environment: dict[str, str],
    ) -> asyncio.subprocess.Process:
        """同じ worker なら前のプロセスを使い回す。

        worker の main() は stdin を1行ずつ読む loop で、ImageWorker は
        読み込んだ adapter を model_id で持ち続ける。つまり model を載せたまま
        次の要求を受けられる作りになっている。ところが呼び出し側が
        communicate() で stdin を閉じてプロセスごと捨てていたため、差分を
        4枚作ると毎回 13 秒の読み込みを払っていた。プロセスを残せば
        載せ直さずに済む。
        """
        warm = self._warm_worker
        if warm is not None:
            process, warm_signature = warm
            if warm_signature == signature and process.returncode is None:
                return process
            await self._retire_warm_worker()
        process = await asyncio.create_subprocess_exec(
            str(executable),
            "-m",
            module,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
            start_new_session=True,
            # 応答は1行。既定の 64KiB では枚数が多いと readline が溢れる。
            # 上限は worker 側の MAX_MESSAGE_BYTES と、受け側の検査に合わせる。
            limit=WORKER_MESSAGE_LIMIT_BYTES,
        )
        self._warm_worker = (process, signature)
        return process

    def _can_linger(self, job: Job, execution: HostExecution) -> bool:
        """生成後に model を載せたまま待ってよいか。

        待つ意味があるのは GPU に載っているときだけで、host（システムRAM）で
        走ったものを抱えても次が速くならない。worker が既に居ないなら抱える
        ものが無い。長さを 0 に設定してあれば従来どおり即座に降ろす。
        """
        if self.warm_linger_sec <= 0 or self.host_client is None:
            return False
        if execution.lease_id is None or execution.device_id != "gpu0":
            return False
        if job.request.qa.semantic:
            # 直後に Host が VLM を載せる。抱えたままでは入らない。
            return False
        warm = self._warm_worker
        return warm is not None and warm[0].returncode is None

    def _can_carry_lease(self, job: Job, execution: HostExecution) -> bool:
        """この lease を次の件へ持ち回ってよいか。

        持ち回るのは「続きが来る」と宣言されている間（batch）だけである。
        linger と同じ判断だが、引き金が時計ではなく宣言なので、
        warm_linger_sec を 0 にしていても効く（既定が 0 である）。

        GPU に載っているときに限る。host（システムRAM）で走ったものを持ち
        回っても次が速くならないし、broker から見た空きを狭めるだけになる。
        """
        if not self._keep_warm or self.host_client is None:
            return False
        if execution.lease_id is None or execution.device_id != "gpu0":
            return False
        if self._carried_lease is not None:
            # 二重に抱えない。持ち回りは常に 1 つで、次の件がそれを引き取る。
            return False
        if job.request.qa.semantic:
            # 直後に Host が VLM を載せる。抱えたままでは入らない。
            return False
        warm = self._warm_worker
        return warm is not None and warm[0].returncode is None

    async def _adopt_carried_lease(
        self, execution: HostExecution, selected: ModelDescriptor | None, *, job: Job | None = None
    ) -> bool:
        """前の件から持ち回った lease を、この件のものとして使う。

        使えるのは、同じ host job に属し、同じ model を GPU に載せたまま
        引き継いだときだけである。model が違えば worker は載せ直すので、
        常駐ぶんを改めて求めるのが正しい。

        identity も引き継ぐ。件ごとの受付を通らなくなるぶん、資格の更新も
        通らなくなるので、ここで明示して更新する。見張り（_maintain_host_lease）
        が更新するのは lease であって資格ではない。

        これをしないと、件ごとに「返す→同じ量を求める」を繰り返すことになる。
        その隙に broker が「置き場所が無い」と判じ、使っていない言語モデルを
        降ろす。実測では 4 枚のまとめ生成で 3 枚目まで同居できて、そこで降りた。
        """
        previous = self._carried_lease
        if previous is None:
            return False
        profile = self._measured_edit_profile(job, selected) if job is not None and selected is not None else None
        if profile and selected is not None:
            minimum = int(profile["execution_peak_vram_bytes"]) + int(selected.headroom_vram_bytes or 0)
            if (previous.granted_bytes or 0) < minimum:
                # The same model can need a larger edit reservation. End our
                # idle worker before returning its smaller generation lease.
                await self._retire_warm_worker()
                return False
        warm = self._warm_worker
        usable = (
            selected is not None
            and previous.lease_id is not None
            and previous.device_id == "gpu0"
            and previous.host_job_id == execution.host_job_id
            and warm is not None
            and warm[0].returncode is None
            and self._carried_model == selected.model_id
        )
        if usable:
            try:
                await self._refresh_host_identity(previous)
            except HostApiError:
                # 資格が切れていたら持ち回りは諦める。通常の受付が改めて取り、
                # そこで落ちれば job の error として報告される。黙って続けない。
                usable = False
        if not usable:
            # 使えないなら、抱えたままにしない。持ったまま新しい lease を取ると
            # 同じ device に 2 つぶんを求めることになり、かえって入らなくなる
            # ——それが言語モデルを降ろさせる当のものである。
            logger.info(
                "lease not adopted device=%s carried_model=%s selected=%s worker=%s",
                previous.device_id, self._carried_model,
                selected.model_id if selected is not None else None,
                warm is not None and warm[0].returncode is None,
            )
            await self._release_carried_lease()
            return False
        logger.info("lease adopted lease=%s device=%s", previous.lease_id, previous.device_id)
        self._carried_lease = None
        self._carried_model = None
        execution.identity = previous.identity
        execution.lease_id = previous.lease_id
        execution.device_id = previous.device_id
        execution.granted_bytes = previous.granted_bytes
        # 受付の要求は前の件のもので、返すのは lease の方である。両方を持つと
        # _release_host_resource がどちらを返すか曖昧になる。
        execution.request_id = None
        previous.lease_id = None
        previous.request_id = None
        return True

    async def _release_carried_lease(self) -> None:
        """持ち回っている lease を返す。続きが無くなったときに呼ぶ。"""
        execution = self._carried_lease
        self._carried_lease = None
        self._carried_model = None
        if execution is not None:
            await self._release_host_resource(execution)

    def _begin_linger(self, execution: HostExecution) -> None:
        """lease を持ったまま、次の依頼を待つ。"""
        self._linger_execution = execution
        self._linger_task = asyncio.create_task(
            self._linger(execution), name="media-forge-warm-linger"
        )

    async def _end_linger(self, *, retire: bool) -> None:
        """待つのをやめる。lease は必ず返す。

        `retire` は model も降ろすかどうか。次の job が続くなら降ろさない——
        載せ直しを省くために待っていたのだから、そこで降ろしては意味が無い。
        """
        task = self._linger_task
        self._linger_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        execution = self._linger_execution
        self._linger_execution = None
        if retire:
            # lease より先に降ろす。返しただけでは VRAM は空かない。
            await self._retire_warm_worker()
        if execution is not None:
            await self._release_host_resource(execution)

    async def _linger(self, execution: HostExecution) -> None:
        """model を載せたまま待ち、他が GPU を要った時点で降りる。

        待つ長さより優先するのが返却要求である。ControlDeck は LLM を載せる前に
        broker へ返却を求め、少しだけ待ってから載せに行く。こちらがそれに気付か
        なければ、同じ GPU へ重ねて載ることになる。

        renew は監査に残る操作なので、見張りには使わない。読むだけの pressure を
        短い間隔で見て、renew は従来どおりの間隔で打つ。
        """
        assert self.host_client is not None and execution.lease_id is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.warm_linger_sec
        renew_at = loop.time() + self.lease_renew_sec
        try:
            baseline = float((
                await self.host_client.device_pressure(execution.identity, "gpu0")
            ).get("release_requested_at") or 0.0)
        except HostApiError:
            # 様子が読めないなら抱えない。載せ直しを省くのは、確かめられる間だけ。
            await self._end_linger(retire=True)
            return
        try:
            while loop.time() < deadline:
                await asyncio.sleep(0.5)
                if self._job_tasks or not self._queue.empty():
                    return  # 次の job が引き継ぐ。降ろさない。
                if execution.identity.expires_at - int(time.time()) <= 120:
                    execution.identity = await self.host_client.refresh_lease_identity(
                        execution.identity, execution.lease_id
                    )
                pressure = await self.host_client.device_pressure(execution.identity, "gpu0")
                if float(pressure.get("release_requested_at") or 0.0) > baseline:
                    logger.info("warm linger: GPU を求められたので model を降ろす")
                    break
                if loop.time() >= renew_at:
                    status = await self.host_client.lease_action(
                        execution.identity, execution.lease_id, "renew"
                    )
                    renew_at = loop.time() + self.lease_renew_sec
                    if status.get("release_requested") is True:
                        logger.info("warm linger: lease の返却を求められた")
                        break
        except asyncio.CancelledError:
            raise
        except HostApiError:
            logger.info("warm linger: Host と話せなくなったので model を降ろす")
        except Exception:  # noqa: BLE001 - 待っている間の失敗で job を壊さない
            logger.exception("warm linger failed")
        await self._end_linger(retire=True)

    def held_models(self) -> dict[str, int]:
        """いま GPU に置いているものと、その目安の量（バイト）。

        worker は別の process なので、こちらから正確な量は見えない。ここにある
        のは実測から置いた目安で、**「誰に退いてくれと頼むか」を決めるためだけ**
        に使う。空きの判断そのものはホストが device を直接見て決めており（観測値
        と申告値の大きい方を使う）、目安が外れても受け入れが甘くなることはない。

        実測 2026-09-11: batch のあとに画像 worker が 19.4GB を抱えたまま残り、
        音楽生成が 300 秒待って期限切れになった。抱えている間は、その量をきちんと
        申告する。
        """
        warm = self._warm_worker
        if warm is None:
            return {}
        _process, model = warm
        return {str(model[0] if isinstance(model, tuple) else model): WARM_MODEL_VRAM_ESTIMATE}

    async def release_idle_now(self) -> tuple[list[str], int]:
        """場所が要ると言われたので、いま使っていない model を降ろす。

        時計も linger も待たない。後始末は既定で「続きが無ければ抱えない」だが、
        次を待って抱えている間（linger）と、batch のあいだ抱えている間がある。
        他の誰かが場所を欲しがっているなら、そちらを優先する。

        **走っている処理は切らない。** 切らないので、頼まれても空けられないことが
        ある。そのときは空で返す。使用中のものを取り上げても、取り上げられた側が
        落ちるだけで、GPU の取り合いは解決しない。
        """
        if self._job_tasks or not self._queue.empty():
            return [], 0
        held = self.held_models()
        if not held:
            return [], 0
        if self._linger_task is not None:
            await self._end_linger(retire=True)
        else:
            await self._retire_warm_worker()
        return sorted(held), sum(held.values())

    async def _retire_warm_worker(self) -> None:
        """常駐 worker を終わらせる。stdin を閉じれば main() の loop が抜ける。

        持ち回っている lease も、ここで必ず返す。抱えているものが無くなった
        のに lease だけ残ると、broker から見た空きが実際より狭いままになる。
        返すのは worker を終わらせた後である——返しただけでは VRAM は空かない。
        """
        warm = self._warm_worker
        self._warm_worker = None
        self._warm_model = None
        if warm is None:
            await self._release_carried_lease()
            return
        process, _ = warm
        try:
            if process.returncode is None:
                try:
                    if process.stdin is not None and not process.stdin.is_closing():
                        process.stdin.close()
                    await asyncio.wait_for(process.wait(), timeout=5)
                except asyncio.CancelledError:
                    # 終了中に取り消されても、worker を残さない。pipe を畳めば
                    # transport が生きているプロセスを終わらせる。
                    self._close_pipes(process)
                    raise
                except (TimeoutError, asyncio.TimeoutError, ConnectionResetError, BrokenPipeError):
                    await self._kill(process)
                except Exception:  # noqa: BLE001 - 後片付けで job を落とさない
                    await self._kill(process)
            self._close_pipes(process)
        finally:
            # 取り消されても lease は残さない。shield で取り消しの先へ通す。
            await asyncio.shield(asyncio.ensure_future(self._release_carried_lease()))

    @staticmethod
    async def _kill(process: asyncio.subprocess.Process) -> None:
        with suppress(ProcessLookupError):
            process.kill()
        with suppress(Exception):
            await process.wait()

    @staticmethod
    def _close_pipes(process: asyncio.subprocess.Process) -> None:
        """worker の pipe を畳む。まだ生きていれば transport が終わらせる。

        communicate() を使っていた頃は、その中で pipe が閉じられていた。
        使い回しでは呼ばないので、明示的に畳まないと後始末が GC 任せになり、
        loop を閉じた後に "Event loop is closed" として現れる。
        待てる状況とは限らないので、同期でできることだけをやる。
        """
        if process.stdin is not None and not process.stdin.is_closing():
            with suppress(Exception):
                process.stdin.close()
        transport = getattr(process, "_transport", None)
        if transport is not None:
            with suppress(Exception):
                transport.close()

    async def _exchange_while_progressing(
        self,
        process: asyncio.subprocess.Process,
        payload: bytes,
        output_dir: Path,
        idle_sec: float,
    ) -> tuple[bytes, bytes]:
        """1 要求を送り、1 応答行を受け取る。プロセスは残す。

        打ち切りの数え方は communicate 版と同じで、出来上がった枚数が増えている
        間は待つ。stderr は溜め込むと詰まるので、応答を待つ間に読み出す。
        """
        assert process.stdin is not None and process.stdout is not None
        errors: list[bytes] = []
        drain = asyncio.create_task(self._drain_stderr(process, errors))
        try:
            process.stdin.write(payload if payload.endswith(b"\n") else payload + b"\n")
            await process.stdin.drain()
            reply = asyncio.create_task(process.stdout.readline())
            produced = -1
            while True:
                done, _ = await asyncio.wait({reply}, timeout=idle_sec)
                if reply in done:
                    return reply.result(), b"".join(errors)  # noqa: TRY300
                advanced = self._produced_count(output_dir)
                if advanced <= produced:
                    reply.cancel()
                    with suppress(asyncio.CancelledError):
                        await reply
                    raise TimeoutError
                produced = advanced
        finally:
            drain.cancel()
            with suppress(asyncio.CancelledError):
                await drain

    @staticmethod
    async def _drain_stderr(
        process: asyncio.subprocess.Process, sink: list[bytes]
    ) -> None:
        """stderr を読み続ける。読まないとパイプが詰まって worker が止まる。"""
        if process.stderr is None:
            return
        total = 0
        while True:
            chunk = await process.stderr.readline()
            if not chunk:
                return
            if total < 64 * 1024:
                sink.append(chunk)
                total += len(chunk)


    @staticmethod
    def _device_mode(selected: ModelDescriptor, execution: HostExecution | None) -> str:
        """置き場所と枠に合わせた載せ方。

        broker が `host` を割り当てたら、VRAM を確保せずシステムRAMで走らせる
        （docs/design-ai-resource-broker.md §0 の Add-on 側の契約 3）。カタログの
        device_mode は GPU 前提の値なので、そのまま使うと VRAM を取りにいく。

        gpu0 でも、全常駐ぶんを貸してもらえたとは限らない。LLM が載っていれば
        残りだけが枠になる。足りないときは重みを RAM に置き、実行するモジュール
        だけを VRAM へ送る形へ切り替える。実測（FLUX.2 Klein 4B / 1024²）:
        全常駐 2.98秒、枠 8GiB で 6.7秒、RAM のみ 113秒。
        """
        if execution is None:
            return selected.device_mode
        if execution.device_id == HOST_DEVICE:
            return "cpu"
        granted = execution.granted_bytes
        if granted is not None and granted < _full_residency_bytes(selected):
            return "cpu_offload"
        return selected.device_mode

    def _resolved_device_mode(
        self, job_id: str, selected: ModelDescriptor, execution: HostExecution | None
    ) -> str:
        """一度枠に負けた job は、落とした載せ方のまま走らせる。"""
        return self._downgraded.get(job_id) or self._device_mode(selected, execution)

    async def _execute_worker(
        self,
        job_id: str,
        reporter: HostJobReporter | None,
        *,
        execution: HostExecution | None = None,
        maintenance: asyncio.Task[None] | None = None,
    ) -> None:
        job = self.store.get_job(job_id)
        await self._update(job_id, reporter, status=JobStatus.RUNNING, phase="normalize_request", progress=0.01)
        await self._update(job_id, reporter, phase="select_model", progress=0.03)
        await self._update(job_id, reporter, phase="generating", progress=0.05)
        job_root = contained(self.store.work_dir, self.store.work_dir / job_id)
        if job_root.exists():
            shutil.rmtree(job_root)
        job_root.mkdir(mode=0o700)
        output_dir = job_root / "outputs"
        worker_inputs = self._materialize_worker_inputs(job, job_root)
        selected = self._selected_models.get(job_id)
        payload: dict[str, Any]
        if selected is None:
            payload = job.request.model_dump(mode="json")
            payload["worker_output_dir"] = str(output_dir)
            payload["worker_inputs"] = worker_inputs
        else:
            assert selected.local_path is not None
            payload = {
                "model": {
                    "id": selected.model_id,
                    "path": str(selected.local_path),
                    "version": selected.version,
                    "weights_hash": selected.weights_hash,
                    "license": selected.license,
                    "runtime_adapter": selected.runtime_adapter,
                    "runtime_options": {
                        "device_mode": self._resolved_device_mode(job_id, selected, execution),
                        "disable_mmap": selected.disable_mmap,
                        # 量子化していない adapter には送らない。知らない鍵を
                        # 受け取ると worker は要求ごと弾く。
                        **({"text_encoder_quantization": selected.text_encoder_quantization}
                           if selected.text_encoder_quantization != "none" else {}),
                        **({"transformer_quantization": selected.transformer_quantization}
                           if selected.transformer_quantization != "none" else {}),
                        # まとめ生成の途中かどうか。部分退避の worker は仕事の
                        # たびに重みを手放すが、続きがあるなら抱えたままにする。
                        #
                        # 手放す理由は RAM である（VRAM を空けた分が RAM へ移り、
                        # 実測で 30 GB が尽きて 1 枚目が 176 秒かかった）。ところが
                        # まとめ生成では、1 件ごとに 12 GB を読み直すことになり、
                        # 同じ RAM 逼迫をもっと激しく起こす（実測: 4 枚の batch で
                        # 2 枚目が 147 秒）。抱えたままなら読み直しが 1 回で済む。
                        "keep_resident": bool(self._keep_warm),
                        **({"fit_reference_to_output": True}
                           if self._reference_edit_profile(job, selected) else {}),
                        # 系統ごとの既定。持たないモデルには送らない。
                        **({"negative_prompt": selected.negative_prompt}
                           if selected.negative_prompt else {}),
                        **({"guidance_scale": requested_guidance(job, selected)}
                           if requested_guidance(job, selected) is not None else {}),
                        **({"dtype": selected.dtype} if selected.dtype else {}),
                        # 単一ファイルの pipeline 選びと、LoRA の系統照合に使う。
                        **({"base_model": selected.base_model}
                           if selected.base_model and selected.runtime_adapter in BASE_MODEL_ADAPTERS
                           else {}),
                        # core が要求に埋めるので通常は使われない。worker を
                        # 単体で回す経路（評価・benchmark）のための控えである。
                        **({"default_steps": selected.default_steps}
                           if selected.default_steps is not None else {}),
                    },
                },
                "request": (
                    self._resolved_video_request(job, selected)
                    if self._is_video_model(selected)
                    else self._resolved_request(job, selected)
                ),
                "worker_output_dir": str(output_dir),
                "worker_inputs": {**worker_inputs, "loras": self._resolved_loras(job, selected)},
            }
        target = payload["request"] if selected is not None else payload
        target["intent"] = self._worker_intent(
            job, str(target.get("intent") or job.request.intent), selected
        )
        if job.request.qa.semantic:
            candidate_count = job.request.output.count + job.request.qa.max_regeneration_attempts
            target = payload["request"] if selected is not None else payload
            target["output"]["count"] = candidate_count
        backend_root = str(Path(__file__).resolve().parents[1])
        environment = dict(os.environ)
        environment["PYTHONPATH"] = backend_root + os.pathsep + environment.get("PYTHONPATH", "")
        module = "mediaforge.workers.fake"
        executable = Path(sys.executable)
        stdin_payload = json.dumps(payload).encode("utf-8")
        timeout_sec = self.worker_timeout_sec
        if selected is not None:
            assert selected.local_path is not None
            if self._is_video_model(selected):
                executable = self._video_worker_python(selected)
                module = "worker_packs.video.worker"
                # native の駆動系は python の依存を要さない。場所だけ渡す。
                if self.native_media_runtime_root is not None:
                    environment["MEDIA_FORGE_NATIVE_RUNTIME_ROOT"] = str(
                        self.native_media_runtime_root
                    )
                if self.wan_source_root is not None:
                    environment["MEDIA_FORGE_WAN22_SOURCE_ROOT"] = str(self.wan_source_root)
                if selected.runtime_adapter == ANIMATE2_ADAPTER:
                    environment.update(ANIMATE2_ALLOCATOR_ENV)
            else:
                if self.image_runtime_python is None or not self.image_runtime_python.is_file():
                    raise WorkerFailure("worker_not_installed", "image runtime is not installed")
                executable = self.image_runtime_python
                if selected.runtime_adapter == JOYAI_ADAPTER:
                    if self.joyai_runtime_python is None or not self.joyai_runtime_python.is_file():
                        raise WorkerFailure("worker_not_installed", "JoyAI runtime is not installed (./mf.sh env build joyai-diffusers)")
                    executable = self.joyai_runtime_python
                module = "worker_packs.image.worker"
                if selected.runtime_adapter in NATIVE_VULKAN_ADAPTERS:
                    if not runtime_installed(selected.runtime_adapter, vulkan_root=self.native_vulkan_runtime_root):
                        raise WorkerFailure("worker_not_installed", "native Vulkan image runtime is not installed")
                    if execution is None or execution.lease_id is None or execution.device_id != "gpu0":
                        raise WorkerFailure("resource_unavailable", "native Vulkan generation requires a GPU lease")
                    environment["MEDIA_FORGE_NATIVE_VULKAN_RUNTIME_ROOT"] = str(self.native_vulkan_runtime_root)
                    environment["MEDIA_FORGE_GPU_DEVICE_ID"] = execution.device_id
                # 画像にも native の駆動系を使うものがある（FLUX.2-dev は GGUF を
                # sd-cli で回す）。場所を渡さないと、adapter は起動できない。
                if self.native_media_runtime_root is not None:
                    environment["MEDIA_FORGE_NATIVE_RUNTIME_ROOT"] = str(
                        self.native_media_runtime_root
                    )
            # The heavyweight process may import only the worker pack and its
            # own runtime dependencies. Do not inherit a development
            # PYTHONPATH that can accidentally expose core implementations.
            environment["PYTHONPATH"] = str(REPOSITORY_ROOT)
            environment["MEDIA_FORGE_MODEL_ROOT"] = str(selected.local_path.parents[1])
            # LoRA は別の repository に入るので、モデルの境界には収まらない。
            # 導入先として使っている根だけを許す。
            environment["MEDIA_FORGE_LORA_ROOTS"] = os.pathsep.join(
                str(root) for root in (self.model_store_root, self.hf_home) if root is not None
            )
            environment["MEDIA_FORGE_WORK_ROOT"] = str(self.store.work_dir.resolve())
            # 貸してもらった枠。worker はこれを超えて確保しない。超えそうなときは
            # その process だけが OOM で落ち、同じカードに載っている LLM は無傷で
            # 済む（実測、枠 7/6/4/3 GiB のいずれでも LLM は無傷だった）。
            if execution is not None and execution.granted_bytes:
                worker_budget = int(execution.granted_bytes)
                edit_profile = self._measured_edit_profile(job, selected)
                if edit_profile:
                    worker_budget = min(worker_budget, int(edit_profile["worker_vram_budget_bytes"]))
                environment["MEDIA_FORGE_VRAM_BUDGET_BYTES"] = str(worker_budget)
            else:
                environment.pop("MEDIA_FORGE_VRAM_BUDGET_BYTES", None)
            stdin_payload += b"\n"
            # 総時間の見積りではなく、1 枚ぶんが止まったと判断するまでの猶予。
            # 枚数も解像度も要求ごとに変わるので、生成の総時間は必ず外れる。
            # 実機ではその外れ方で同じ設定が通ったり落ちたりした。1 枚ぶんの
            # 見積りは、面積で決まる直しだけモデルの宣言から引き直す。
            timeout_sec = max(
                self.worker_timeout_sec,
                self._expected_runtime_sec(job, selected) * 3 + 30,
            )
            if selected.runtime_adapter == ANIMATE2_ADAPTER:
                timeout_sec = max(timeout_sec, ANIMATE2_MIN_TIMEOUT_SEC)
            if selected.runtime_adapter == JOYAI_ADAPTER:
                # 初回は 50GB の重みの読み込みに数分、1 歩が約 9 秒（実測）。短い設定でも 10 分は待つ。
                timeout_sec = max(timeout_sec, JOYAI_MIN_TIMEOUT_SEC)
        # 同じ worker を続けて使うときだけ使い回す。環境変数は model や配置の指定を
        # 含むので、署名に入れて違えば作り直す。
        # 置き場所も署名に入れる。VRAM に載せたままのプロセスを host 配置の
        # job へ使い回すと、broker が「VRAM を取らない」と見なした要求が
        # 前の job の 20GB を抱えたまま走る。
        placement = execution.device_id if execution is not None else None
        signature = (
            str(executable),
            module,
            json.dumps(sorted(environment.items()), separators=(",", ":")),
            placement or "",
        )
        process = await self._reuse_or_spawn_worker(signature, executable, module, environment)
        self._processes[job_id] = process
        try:
            stdout, stderr = await self._exchange_while_progressing(
                process, stdin_payload, output_dir, timeout_sec
            )
        except TimeoutError:
            # retire が既に始末していることもあるので、取りこぼしだけ止める。
            await self._retire_warm_worker()
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(Exception):
                await process.wait()
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="generating",
                error=ErrorDetail(code="worker_timeout", message="image worker exceeded its timeout"),
            )
            return
        except (BrokenPipeError, ConnectionResetError):
            # 使い回そうとした相手が既に死んでいた。作り直して次の job で拾う。
            await self._retire_warm_worker()
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="generating",
                error=ErrorDetail(code="worker_error", message="the worker exited before it answered"),
            )
            return
        finally:
            self._processes.pop(job_id, None)
        if not stdout:
            # 応答が無いまま stdout が閉じた = worker が落ちている。
            await self._retire_warm_worker()
        if self._stopping:
            return
        host_failure = self._host_failures.get(job_id)
        if host_failure is not None:
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="generating",
                error=ErrorDetail(code=host_failure.code, message=str(host_failure)[:300]),
            )
            return
        if self.store.cancel_requested(job_id):
            await self._finish_canceled(job_id, reporter)
            return
        if len(stdout) > 1024 * 1024 or len(stderr) > 64 * 1024:
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="generating",
                error=ErrorDetail(code="worker_output_too_large", message="worker output exceeded its bound"),
            )
            return
        response: dict[str, Any] = {}
        try:
            response = json.loads(stdout)
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
        if selected is not None and isinstance(response, dict):
            if response.get("ok") is True and isinstance(response.get("result"), dict):
                response = response["result"]
            elif response.get("ok") is False:
                detail = response.get("error", {})
                error_code = str(detail.get("code", "worker_error"))
                if error_code == "resource_oom":
                    self._record_oom(selected)
                    lighter = _LIGHTER_MODE.get(payload["model"]["runtime_options"]["device_mode"])
                    if lighter is not None and not self._downgraded.get(job_id):
                        # 枠が足りなかった。必要量は解像度・枚数・参照画像で変わる
                        # ので、事前に言い当てられない。落ちたら軽い載せ方で
                        # 走り直す。RAM のみなら VRAM の空きに左右されない。
                        self._downgraded[job_id] = lighter
                        await self._retire_warm_worker()
                        await self._update(job_id, reporter, phase="generating", progress=0.06)
                        await self._execute_worker(
                            job_id, reporter, execution=execution, maintenance=maintenance
                        )
                        return
                await self._update(
                    job_id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="generating",
                    error=ErrorDetail(
                        code=error_code,
                        message=str(detail.get("message", "image worker failed"))[:300],
                    ),
                )
                return
        # 失敗は応答の形で分かる。worker を残している間は returncode がまだ無いので、
        # 終了コードだけを見ると、error を返して抜けた worker を成功と取り違える。
        reported = response.get("error") if isinstance(response, dict) else None
        if isinstance(reported, dict) or process.returncode not in (None, 0):
            # error を返した worker はその場で抜ける。使い回しの相手から外す。
            await self._retire_warm_worker()
            detail = reported if isinstance(reported, dict) else {}
            code = str(detail.get("code", "worker_crash"))
            message = str(detail.get("message", f"worker exited with code {process.returncode}"))
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="generating",
                error=ErrorDetail(code=code, message=message[:300]),
            )
            return
        # 応答が返った worker は、その model を載せたまま次を受けられる。次の
        # 要求で broker へ「重みは既に自分が持っている」と言えるように残す。
        #
        # 載っている場所は worker の報告を正とする。要求時の execution は lease を
        # まだ持っておらず、grant が device を返すかは host 側の都合である
        # （stub は返さない）。実際にどこへ置いたかを知っているのは worker だけ。
        metrics = response.get("runtime_metrics") if isinstance(response, dict) else None
        device_mode = str((metrics or {}).get("device_mode") or "")
        if selected is not None and self._warm_worker is not None and device_mode in _RESIDENT_MODES:
            self._warm_model = selected.model_id
        elif selected is not None and device_mode:
            # RAM 実行や部分退避では、VRAM に重みを抱えていない。
            self._warm_model = None
        if isinstance(metrics, dict):
            load_sec = metrics.get("load_sec")
            generation_sec = metrics.get("generation_sec")
            if (
                isinstance(load_sec, (int, float))
                and not isinstance(load_sec, bool)
                and 0 <= load_sec <= timeout_sec
                and isinstance(generation_sec, (int, float))
                and not isinstance(generation_sec, bool)
                and 0 <= generation_sec <= timeout_sec
            ):
                logger.info(
                    "image worker timing job=%s load_sec=%.6f generation_sec=%.6f",
                    job_id,
                    float(load_sec),
                    float(generation_sec),
                )
            placement = metrics.get("placement")
            if isinstance(placement, dict):
                logger.info(
                    "image worker placement job=%s device_mode=%s component_devices=%s "
                    "offload_hooks=%s non_gpu_devices=%s non_gpu_map_targets=%s",
                    job_id,
                    str(metrics.get("device_mode", "unknown"))[:40],
                    placement.get("component_devices", {}),
                    placement.get("offload_hooks", []),
                    placement.get("non_gpu_devices", {}),
                    placement.get("non_gpu_map_targets", []),
                )
        # The GPU worker is gone and its outputs are now ordinary files.  Release
        # the generation lease before deterministic post-processing can opt into
        # Host vision evaluation.  Keeping an exclusive image lease while asking
        # the Host to load its VLM creates a Broker deadlock on single-GPU hosts.
        if execution is not None:
            if maintenance is not None:
                maintenance.cancel()
                await asyncio.gather(maintenance, return_exceptions=True)
            if job.request.qa.semantic:
                # lease を返す前に worker を終わらせる。返しただけでは VRAM は
                # 空かない（worker は次の job のために残っている）。broker から
                # 見て「空いた」のに物理的には埋まったまま Host に VLM を
                # 載せさせると、単一 GPU では入らない。上の deadlock 回避が
                # 効くのは、lease と VRAM の寿命が揃っているときだけである。
                await self._retire_warm_worker()
            if self._can_linger(job, execution):
                # まだ返さない。model を載せたまま次の依頼を待つ。lease を持ち
                # 続けるのは、抱えている VRAM を broker から見えるようにして
                # おくためで、他が要れば pressure を見て即座に降りる。
                self._begin_linger(execution)
            elif self._can_carry_lease(job, execution):
                # まだ返さない。続きが来ると宣言されているので、次の件がこれを
                # そのまま使う。返して取り直す隙が、言語モデルを降ろさせる。
                self._carried_lease = execution
                self._carried_model = selected.model_id if selected is not None else None
                logger.info(
                    "lease carried job=%s lease=%s device=%s", job_id, execution.lease_id, execution.device_id
                )
            elif not await self._release_host_resource(execution):
                await self._update(
                    job_id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="release_resource",
                    error=ErrorDetail(
                        code="host_resource_release_failed",
                        message="ControlDeck did not confirm generation resource release",
                    ),
                )
                return
        await self._update(job_id, reporter, phase="postprocess", progress=0.65)
        try:
            asset_ids = await self._register_outputs(job, response, job_root)
        except CreativeEvaluationError as exc:
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="semantic_review",
                error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
            )
            return
        except WorkerFailure as exc:
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="semantic_review",
                error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
            )
            return
        except StrictEditError as exc:
            code = (
                "outpaint_invariant_failed"
                if job.request.constraints.get("edit_mode") == "outpaint"
                else "strict_edit_invariant_failed"
            )
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="validate",
                error=ErrorDetail(code=code, message=str(exc)[:300]),
            )
            return
        except BriefDefectError as exc:
            # 用途に対して客観的に誤っている。予算の話ではないので、成功として
            # 返さず理由を名指しで失敗させる。作り直しは A3 の範囲。
            logger.info(
                "job %s does not satisfy its brief: %s",
                job_id,
                [item.document() for item in exc.defects],
            )
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="validate",
                error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
            )
            return
        except (KeyError, TypeError, ValueError, OSError) as exc:
            await self._update(
                job_id,
                reporter,
                status=JobStatus.FAILED,
                phase="validate",
                error=ErrorDetail(code="artifact_integrity_failed", message=str(exc)[:300]),
            )
            return
        # 完了を告げる前に降ろす。ここで抱えたままにすると、成功を受け取った
        # 呼び出し側が次を頼んだとき、GPU はまだ埋まっている。
        await self._purge_if_idle(job_id)
        await self._update(
            job_id,
            reporter,
            status=JobStatus.SUCCEEDED,
            phase="register_asset",
            progress=1,
            asset_ids=asset_ids,
        )

    def _materialize_worker_inputs(self, job: Job, job_root: Path) -> dict[str, Any]:
        snapshot = self.store.job_profile_snapshot(job.id)
        profile_asset_ids = snapshot.get("reference_asset_ids", [])
        if job.request.operation == "video.generate":
            # 画像 1 枚だけを source として渡す。worker は拒否できる adapter では
            # これを見て断る（黙って text-to-video にしない）。
            if self._is_character_animate(job):
                # 画像 1 枚（参照）と動画 1 本（動きの手本）。順番は問わない。
                inputs_dir = contained(job_root, job_root / "inputs")
                inputs_dir.mkdir(mode=0o700)
                result: dict[str, Any] = {}
                for item in job.request.inputs:
                    asset_id = item.resolved_asset_id
                    mime = self.store.get_asset(asset_id).mime_type
                    if mime in self.VIDEO_INPUT_IMAGE_SUFFIXES:
                        name, key = f"source{self.VIDEO_INPUT_IMAGE_SUFFIXES[mime]}", "source_path"
                    else:
                        name, key = f"driving{self.VIDEO_INPUT_VIDEO_SUFFIXES[mime]}", "driving_path"
                    destination = contained(inputs_dir, inputs_dir / name)
                    shutil.copyfile(self.store.asset_path(asset_id), destination)
                    result[key] = str(destination)
                return result
            if len(job.request.inputs) != 1:
                return {}
            inputs_dir = contained(job_root, job_root / "inputs")
            inputs_dir.mkdir(mode=0o700)
            asset_id = job.request.inputs[0].resolved_asset_id
            suffix = self.VIDEO_INPUT_IMAGE_SUFFIXES[self.store.get_asset(asset_id).mime_type]
            destination = contained(inputs_dir, inputs_dir / f"source{suffix}")
            shutil.copyfile(self.store.asset_path(asset_id), destination)
            return {"source_path": str(destination)}
        if job.request.operation != "image.edit" and not profile_asset_ids:
            return {}
        inputs_dir = contained(job_root, job_root / "inputs")
        inputs_dir.mkdir(mode=0o700)
        result: dict[str, Any] = {}
        # 透過を求められているなら、参照の透明を頼むのと同じ単色にする。
        # 透明のまま渡すと model に届くまでに黒へ潰れ、返ってきた画も黒い背景
        # になる（実機で唐揚げダンジョンの slime.png がそうなった）。参照と
        # 指示が同じ背景を指せば、後段の背景抜きがそのまま効く。
        flatten = self._alpha_required(job)
        if job.request.operation == "image.edit":
            source_id = job.request.inputs[0].resolved_asset_id
            source_destination = contained(inputs_dir, inputs_dir / "source.png")
            shutil.copyfile(self.store.asset_path(source_id), source_destination)
            if flatten:
                flatten_onto_flat_background(source_destination)
            result["source_path"] = str(source_destination)
        reference_paths: list[str] = []
        for index, reference in enumerate(job.request.inputs[1:], start=1):
            destination = contained(inputs_dir, inputs_dir / f"reference-{index}.png")
            shutil.copyfile(self.store.asset_path(reference.resolved_asset_id), destination)
            if flatten:
                flatten_onto_flat_background(destination)
            reference_paths.append(str(destination))
        if reference_paths:
            result["reference_paths"] = reference_paths
        profile_reference_paths: list[str] = []
        direct_input_ids = {item.resolved_asset_id for item in job.request.inputs}
        for index, asset_id in enumerate(profile_asset_ids, start=1):
            if asset_id in direct_input_ids:
                continue
            destination = contained(inputs_dir, inputs_dir / f"profile-reference-{index}.png")
            shutil.copyfile(self.store.asset_path(str(asset_id)), destination)
            if flatten:
                flatten_onto_flat_background(destination)
            profile_reference_paths.append(str(destination))
        if profile_reference_paths:
            result["profile_reference_paths"] = profile_reference_paths
        if (
            job.request.constraints.get("strict_edit") is True
            and job.request.constraints.get("edit_mode") != "outpaint"
        ):
            mask_id = str(job.request.constraints["editable_mask_asset_id"])
            mask_destination = contained(inputs_dir, inputs_dir / "mask.png")
            shutil.copyfile(self.store.asset_path(mask_id), mask_destination)
            result["mask_path"] = str(mask_destination)
        return result

    async def _prepare_creative(self, job: Job, reporter: HostJobReporter | None) -> Job:
        """Run the direction and validation the browser used to orchestrate.

        These were three separate calls from the page, with the results held
        only in that page: the reference analysis, the director's plan, and the
        validated request. Nothing durable owned the sequence until
        `jobs.create` at the end, so closing the tab lost work that had already
        cost a VLM and an LLM turn — and the Host's "busy" warning was telling
        the truth about it.

        The job record already survives the browser, so the same steps run here
        as phases. Whatever the page still sends is honoured unchanged; this
        only takes over when the request asks for direction.
        """
        constraints = job.request.constraints or {}
        spec = constraints.get("creative_spec")
        mode = str(constraints.get("director_mode") or "original")
        if not isinstance(spec, dict) or self.creative_validate is None:
            return job

        request = job.request
        plan = None
        if mode != "original" and self.creative_director is not None:
            await self._update(job.id, reporter, phase="direct", progress=0.015)
            try:
                directed = await self.creative_director(job, spec, mode)
            except Exception:  # noqa: BLE001 - 演出が立たなくても生成は続ける
                logger.exception("creative direction failed for %s", job.id)
                directed = None
            if directed is not None:
                spec = directed.get("creative_spec", spec)
                plan = directed.get("plan")

        await self._update(job.id, reporter, phase="validate_request", progress=0.02)
        try:
            request = await self.creative_validate(job, request, spec, plan)
        except WorkerFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise WorkerFailure("creative_validation_failed", str(exc)[:200]) from exc
        return self.store.replace_job_request(job.id, request)

    def _unverified_hard_constraints(self, job: Job) -> list[str]:
        """Hard constraints nobody in this run was in a position to check.

        Deterministic validation covers geometry, mode and alpha. It cannot
        read a picture, so a requirement like "no text in the image" is only
        ever checked by the evaluator, and the evaluator is off by default on
        purpose. Reporting them as unverified is the honest middle: no forced
        model swap, and no silent implication that the requirement held.
        """
        if job.request.qa.semantic:
            return []
        brief = job.request.constraints.get("asset_brief") if job.request.constraints else None
        if not isinstance(brief, dict):
            return []
        constraints = brief.get("hard_constraints")
        if not isinstance(constraints, list):
            return []
        return [str(item)[:200] for item in constraints if isinstance(item, str) and item.strip()]

    @staticmethod
    def _admission_failure(reason: str, *, state: str = "") -> ErrorDetail:
        # 時間切れと拒否は、画面で別の文と別の出口になる（待てば通る / 空きを作る）。
        code = {"expired": "resource_wait_expired", "rejected": "resource_rejected"}.get(
            state, "resource_unavailable"
        )
        return ErrorDetail(
            code=code,
            message=f"ControlDeck admission failed: {reason}"[:300],
        )

    async def _acquire_host_lease(
        self,
        job: Job,
        execution: HostExecution,
        reporter: HostJobReporter | None,
    ) -> bool:
        assert self.host_client is not None and reporter is not None
        selected = self._selected_models.get(job.id)
        delay = float(job.request.constraints.get("_fake_delay_sec", 0))
        estimate = max(1.0, min(self.worker_timeout_sec, delay + 1.0))
        try:
            await self._refresh_host_identity(execution)
            resource_request = self._resource_request(job, execution, selected, estimate)
            status = await self.host_client.request_resource(execution.identity, resource_request)
            request_id = status.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                raise HostApiError("invalid_host_response", "ControlDeck did not return a resource request ID")
            execution.request_id = request_id
            last_contact = time.monotonic()
            while status.get("state") == "waiting":
                reason = status.get("reason")
                # 画面は理由・順番・見込み・相手をここから読む（Host へは理由だけを送る）。
                self.store.set_job_wait(job.id, wait_info(status))
                await self._update(
                    job.id,
                    reporter,
                    phase="waiting_resource",
                    progress=max(self.store.get_job(job.id).progress, 0.03),
                    wait_reason=reason if isinstance(reason, str) else None,
                )
                # 並んでいる間の一時的な不達（Host が別の受理で手一杯・再起動中）で、
                # 順番待ちごと捨てない。以前は 1 回の timeout で FAILED にしていたので、
                # 音楽の生成が GPU を使っている間に画像を頼むと host_unreachable で落ちた。
                try:
                    if await self._host_or_local_cancel_requested(job.id, execution):
                        await self._finish_canceled(job.id, reporter)
                        return False
                    # A waiting request does not need a high-frequency busy poll.
                    # Keeping this at two checks per second bounds Host traffic for
                    # multi-cut jobs while retaining responsive cancellation.
                    await asyncio.sleep(0.5)
                    status = await self.host_client.resource_status(execution.identity, request_id)
                    last_contact = time.monotonic()
                except HostApiError as exc:
                    if not _transient_host_failure(exc):
                        raise
                    if time.monotonic() - last_contact >= RESOURCE_POLL_GRACE_SEC:
                        raise
                    logger.info(
                        "host poll failed while waiting for a lease; still queued job=%s code=%s",
                        job.id, exc.code,
                    )
                    if self.store.cancel_requested(job.id):
                        await self._finish_canceled(job.id, reporter)
                        return False
                    await asyncio.sleep(1.0)
            self.store.set_job_wait(job.id, None)
            if status.get("state") == "canceled":
                await self._finish_canceled(job.id, reporter)
                return False
            if status.get("state") != "granted" or not isinstance(status.get("lease_id"), str):
                reason = str(status.get("reason") or status.get("state") or "unknown")
                await self._update(
                    job.id,
                    reporter,
                    status=JobStatus.FAILED,
                    phase="waiting_resource",
                    error=self._admission_failure(reason, state=str(status.get("state") or "")),
                )
                return False
            execution.lease_id = status["lease_id"]
            # どこを割り当てられたかは grant が返す。要求の順序ではない。
            device_id = status.get("device_id")
            execution.device_id = device_id if isinstance(device_id, str) and device_id else None
            # 枠も grant が返す。全常駐に足りないぶんは自分で締める。
            granted = status.get("granted_bytes")
            execution.granted_bytes = (
                int(granted)
                if isinstance(granted, int) and not isinstance(granted, bool) and granted > 0
                else None
            )
            await self.host_client.lease_action(execution.identity, execution.lease_id, "activate")
            await self._update(job.id, reporter, phase="starting", progress=0.04)
            return True
        except HostApiError as exc:
            self.store.set_job_wait(job.id, None)
            if exc.status_code == 409:
                # Host 側でこの Job がもう終わっている（利用者が Host で中止した等）。
                # こちらの失敗ではないので、「失敗」ではなく中止として静かに閉じる。
                logger.info("host job is already terminal while waiting for a lease job=%s", job.id)
                await self._finish_canceled(job.id, None)
                return False
            await self._update(
                job.id,
                # Admission can fail while the Host Job API remains reachable.
                # Keep the owned child terminal in sync; _update preserves the
                # local failure even if this best-effort notification also fails.
                reporter=reporter,
                status=JobStatus.FAILED,
                phase="waiting_resource",
                error=ErrorDetail(code=exc.code, message=str(exc)[:300]),
            )
            return False

    def _resource_request(
        self,
        job: Job,
        execution: HostExecution,
        selected: ModelDescriptor | None,
        fake_runtime_sec: float,
    ) -> dict[str, Any]:
        request = (
            image_model_request(
                execution.host_job_id,
                selected,
                workload_class=execution.workload_class,
                estimated_runtime_sec=self._expected_runtime_sec(job, selected),
                already_resident=self._warm_holds(selected),
            )
            if selected is not None
            else fake_image_request(
                execution.host_job_id, runtime_sec=fake_runtime_sec, workload_class=execution.workload_class
            )
        )
        if selected is not None:
            edit_profile = self._measured_edit_profile(job, selected)
            if edit_profile:
                for key in ("execution_peak_bytes", "cold_load_peak_bytes"):
                    request["vram"][key] = max(int(request["vram"][key]), int(edit_profile["execution_peak_vram_bytes"]))
                # A smaller text-generation grant has not been measured for
                # this edit workload, even when the model is already warm.
                request["vram"]["minimum_bytes"] = (
                    max(request["vram"]["execution_peak_bytes"], request["vram"]["cold_load_peak_bytes"])
                    + request["vram"]["headroom_bytes"]
                )
            floor = self._admission_floor_bytes.get(selected.model_id)
            if floor is not None:
                headroom = int(request["vram"]["headroom_bytes"])
                peak_floor = max(0, floor - headroom)
                for key in ("execution_peak_bytes", "cold_load_peak_bytes"):
                    request["vram"][key] = max(int(request["vram"][key]), peak_floor)
        return request

    def _warm_holds(self, selected: ModelDescriptor) -> bool:
        """この model を、いま自分の worker が GPU に載せたまま持っているか。

        続けて生成するとき（batch）にだけ真になる。worker が生きていて、前の
        job で載せたのが同じ model で、それが gpu0 だったときに限る。違えば
        worker は載せ直すので、常駐ぶんを改めて求めるのが正しい。

        見るのは「いま抱えているもの」であって、これから取る lease ではない。
        要求を組み立てる時点では自分の device はまだ決まっていないので、そこを
        見ると常に空になる（実機で minimum_bytes が一度も出なかったのがこれ）。
        """
        if selected.runtime_adapter in NATIVE_VULKAN_ADAPTERS:
            # Each sd-cli invocation releases all weights before responding.
            return False
        warm = self._warm_worker
        if warm is None or warm[0].returncode is not None:
            return False
        return self._warm_model == selected.model_id

    def _record_oom(self, selected: ModelDescriptor) -> None:
        measured = selected.measured_vram_bytes or 0
        current_floor = self._admission_floor_bytes.get(selected.model_id, measured)
        self._admission_floor_bytes[selected.model_id] = max(measured, current_floor) + OOM_FLOOR_INCREMENT_BYTES

    async def _maintain_host_lease(self, job_id: str, execution: HostExecution) -> None:
        assert self.host_client is not None and execution.lease_id is not None
        loop = asyncio.get_running_loop()
        renew_at = loop.time() + self.lease_renew_sec
        try:
            while True:
                await asyncio.sleep(0.25)
                if await self._host_or_local_cancel_requested(job_id, execution):
                    process = self._processes.get(job_id)
                    if process is not None and process.returncode is None:
                        process.terminate()
                    return
                if loop.time() >= renew_at:
                    await self.host_client.lease_action(execution.identity, execution.lease_id, "renew")
                    renew_at = loop.time() + self.lease_renew_sec
        except asyncio.CancelledError:
            raise
        except HostApiError as exc:
            self._host_failures[job_id] = exc
            self.store.request_cancel(job_id)
            process = self._processes.get(job_id)
            if process is not None and process.returncode is None:
                process.terminate()

    async def _maintain_host_control(self, job_id: str, execution: HostExecution) -> None:
        """Propagate Host cancellation for CPU-only work that has no GPU lease task."""
        try:
            while True:
                await asyncio.sleep(0.25)
                if await self._host_or_local_cancel_requested(job_id, execution):
                    return
        except asyncio.CancelledError:
            raise
        except HostApiError as exc:
            self._host_failures[job_id] = exc
            self.store.request_cancel(job_id)

    async def _host_or_local_cancel_requested(self, job_id: str, execution: HostExecution) -> bool:
        if self.store.cancel_requested(job_id):
            return True
        assert self.host_client is not None
        await self._refresh_host_identity(execution)
        control = await self.host_client.job_control(execution.identity, execution.host_job_id)
        if control.get("cancel_requested") is True:
            self.store.request_cancel(job_id)
            return True
        return False

    async def _refresh_host_identity(self, execution: HostExecution) -> None:
        """Keep queue/control/terminal consumers on one still-valid identity."""
        assert self.host_client is not None
        async with execution.identity_lock:
            if execution.identity.expires_at - time.time() > 120:
                return
            if execution.identity.expires_at <= time.time():
                raise HostApiError("host_context_lost", "Host execution credential expired", status_code=401)
            if execution.lease_id is not None:
                execution.identity = await self.host_client.refresh_lease_identity(execution.identity, execution.lease_id)
            else:
                execution.identity = await self.host_client.refresh_job_identity(execution.identity, execution.host_job_id)

    async def _release_host_resource(self, execution: HostExecution) -> bool:
        if self.host_client is None:
            return True
        try:
            if execution.lease_id is not None:
                await self.host_client.lease_action(execution.identity, execution.lease_id, "release")
            elif execution.request_id is not None:
                await self.host_client.cancel_resource(execution.identity, execution.request_id)
        except HostApiError:
            logger.exception("failed to release ControlDeck resource state for %s", execution.host_job_id)
            return False
        execution.lease_id = None
        execution.request_id = None
        return True

    async def _finish_canceled(self, job_id: str, reporter: HostJobReporter | None) -> None:
        current = self.store.get_job(job_id)
        effective_reporter = reporter
        if reporter is not None and reporter.execution.owns_terminal and self.host_client is not None:
            try:
                control = await self.host_client.job_control(
                    reporter.execution.identity,
                    reporter.execution.host_job_id,
                )
                if control.get("status") == "canceled":
                    effective_reporter = None
            except HostApiError:
                effective_reporter = None
        await self._update(
            job_id,
            effective_reporter,
            status=JobStatus.CANCELED,
            phase=current.phase or "canceled",
            progress=current.progress,
        )

    async def _update(
        self,
        job_id: str,
        reporter: HostJobReporter | None,
        *,
        status: JobStatus | None = None,
        phase: str,
        progress: float | None = None,
        asset_ids: list[str] | None = None,
        error: ErrorDetail | None = None,
        wait_reason: str | None = None,
    ) -> Job:
        current = await asyncio.to_thread(self.store.get_job, job_id)
        normalized_progress = current.progress if progress is None else progress
        terminal = status in {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELED}
        result = await asyncio.to_thread(
            self.store.update_job, job_id, status=status, phase=None if terminal else phase,
            progress=normalized_progress, asset_ids=asset_ids, error=error, preserve_terminal=True,
        )
        if self._stopping and not terminal:
            raise asyncio.CancelledError
        if reporter is not None and terminal:
            # Commit local truth before transport. An owned pending terminal can
            # be reconstructed after a crash, without retaining its credential.
            try:
                if reporter.execution.owns_terminal:
                    outbox = await asyncio.to_thread(self.store.owned_job_terminal, job_id)
                    payload = outbox["payload"] if outbox else {
                        "status": status.value,
                        "result": {"asset_ids": asset_ids} if status == JobStatus.SUCCEEDED else None,
                        "error": error.message if error is not None else None,
                    }
                    await reporter.terminal(
                        payload["status"],
                        phase=phase,
                        progress=normalized_progress,
                        result=payload.get("result"),
                        error=payload.get("error"),
                    )
                    if outbox is not None:
                        await asyncio.to_thread(self.store.acknowledge_owned_job_terminal, job_id, payload, sent=True)
                else:
                    await reporter.finish_attached(phase=phase, progress=normalized_progress)
            except HostApiError as exc:
                if exc.status_code == 409:
                    # Host 側が先に終端にしている（Host での中止など）。食い違いではない。
                    logger.info(
                        "host job was already terminal job=%s status=%s", job_id, status.value if status else None,
                    )
                else:
                    logger.exception(
                        "host job final update failed job=%s status=%s phase=%s progress=%s",
                        job_id, status.value if status else None, phase, normalized_progress,
                    )
            except Exception:
                logger.exception(
                    "host job final update failed job=%s status=%s phase=%s progress=%s",
                    job_id, status.value if status else None, phase, normalized_progress,
                )
        if reporter is not None and not terminal:
            try:
                await reporter.progress(phase, normalized_progress, wait_reason=wait_reason)
            except HostApiError:
                # 進捗の報告は job の結末ではない。Host が受け取らなかった
                # （間隔の制限に掛かった等）ことで、動いている生成を殺さない。
                logger.warning(
                    "host job progress update failed job=%s phase=%s progress=%s",
                    job_id, phase, normalized_progress,
                )
        return result

    @staticmethod
    def _brief_context(job: Job) -> tuple[AssetBrief | None, ResolvedLayout | None]:
        """The brief this job was resolved against, for defect checks and evaluation."""
        try:
            brief = parse_brief(job.request.constraints.get("asset_brief"))
        except AssetBriefError:
            logger.warning("job %s carries an unreadable asset_brief", job.id)
            return None, None
        if brief is None:
            brief = infer_brief_from_intent(job.request.intent)
        recorded = job.request.constraints.get("resolved_layout")
        if brief is None or not isinstance(recorded, dict):
            return brief, None
        return brief, ResolvedLayout(
            width=int(recorded.get("width", 0)),
            height=int(recorded.get("height", 0)),
            alpha=bool(recorded.get("alpha", False)),
            source=str(recorded.get("source", "")),
            aspect_ratio=str(recorded.get("aspect_ratio", "")),
        )

    @staticmethod
    def _brief_defects(
        job: Job, width: int, height: int, validation: list[dict[str, Any]]
    ) -> list[BriefDefect]:
        """Compare the produced image against what the brief structurally required."""
        try:
            brief = parse_brief(job.request.constraints.get("asset_brief"))
        except AssetBriefError:
            # ingress で弾いているので、ここへ来た不正は記録だけして先へ進める。
            logger.warning("job %s carries an unreadable asset_brief", job.id)
            return []
        if brief is None and job.request.operation != "image.edit":
            # 生成は用途を散文でしか書かない呼び出し側が居るので、構造的な語だけ
            # 決定的に拾う。編集では推し量らない（`_alpha_required` と揃える）
            # ——推し量ると、頼まれていない透過を検査だけが要求することになる。
            brief = infer_brief_from_intent(job.request.intent)
        if brief is None:
            return []
        recorded = job.request.constraints.get("resolved_layout")
        if isinstance(recorded, dict):
            resolved = ResolvedLayout(
                width=int(recorded.get("width", width)),
                height=int(recorded.get("height", height)),
                alpha=bool(recorded.get("alpha", False)),
                source=str(recorded.get("source", "")),
                aspect_ratio=str(recorded.get("aspect_ratio", "")),
            )
        elif (
            job.request.operation == "image.edit"
            and effective_alpha_intent(brief) == "required"
        ):
            # 画面を名指ししていない編集の寸法は元画像から導かれる。比べる相手が
            # 無いので出来た画面をそのまま置き、用途が求めた透過だけを検べる。
            resolved = ResolvedLayout(
                width=width, height=height, alpha=True,
                source="brief.alpha_intent", aspect_ratio="",
            )
        else:
            return []
        has_alpha = any(
            item.get("validator") == "image.alpha" and item.get("has_transparency") is True
            for item in validation
        )
        return inspect_against_brief(
            brief, resolved, width=width, height=height, has_alpha=has_alpha
        )

    def _conform_outputs(
        self, job: Job, outputs: list[dict[str, Any]], job_root: Path
    ) -> None:
        """要求が画面を決めていたら、その画面へ揃える。

        生成は brief から、編集は呼び出し側が両辺を名指ししたときだけ画面が
        決まる。どちらも `resolved_layout` が残っているかどうかで見分けられる
        ので、ここは記録の有無だけを見る。守る画素があるもの（strict_edit /
        inpaint / outpaint）と倍率で決まるもの（upscale / deblur / erase）は
        そもそも記録を残さない。
        """
        if job.request.operation not in {"image.generate", "image.edit"}:
            return
        recorded = job.request.constraints.get("resolved_layout")
        if not isinstance(recorded, dict):
            return
        try:
            width = int(recorded["width"])
            height = int(recorded["height"])
        except (KeyError, TypeError, ValueError):
            # 読めない記録で生成物を作り替えない。検査がそのまま理由を名指しする。
            logger.warning("job %s carries an unreadable resolved_layout", job.id)
            return
        for output in outputs:
            path = contained(job_root, Path(output["path"]))
            if conform_to_layout(path, width, height):
                logger.info(
                    "job %s conformed %s to the resolved canvas %dx%d",
                    job.id, path.name, width, height,
                )

    def _cutout_outputs(
        self, job: Job, outputs: list[dict[str, Any]], job_root: Path
    ) -> None:
        """brief が透過を求めていたら、平らな背景を抜いて alpha を作る。

        生成側は `_directed_intent` で単色背景を頼んである。抜けたときだけ
        書き換わり、抜けなければ画は元のまま残る。無理に抜いて被写体を削った
        ものを「透過あり」として通すより、`alpha_missing` で理由を名指しする
        ほうが呼び出し側にとって正しい。

        画を丸ごと描き直す編集も同じく抜く。参照から描き直したものは新しい画
        であって、元画像の透過がそのまま残るわけではない（実際、透過を持つ
        sprite を参照にした編集は真っ黒な背景で返ってきていた）。塗った所を
        守る編集は触らない——守った画素を後から透明にすれば、守った意味が
        無くなる。
        """
        if not self._alpha_required(job):
            return
        for index, output in enumerate(outputs):
            path = contained(job_root, Path(output["path"]))
            try:
                how = self._cut_out(job, path, job_root, index)
            except OSError:
                logger.exception("job %s could not cut out %s", job.id, path.name)
                continue
            logger.info(
                "job %s %s %s",
                job.id,
                how or "left the background of (it could not be cut)",
                path.name,
            )

    def _cut_out(self, job: Job, path: Path, job_root: Path, index: int) -> str:
        """被写体を抜く。抜けた方法の名前を返す（抜けなければ空）。

        形を推定するほうを先に試す。背景色を当てにしないので、縁に背景色が
        残らず、平らな背景でなくても抜ける。使えなければクロマキーへ退避する
        ——重みが未導入の環境でも、これまでどおり抜けるほうが大事である。
        """
        mask_path = contained(job_root, job_root / f"matte-{index}.png")
        try:
            matte_mask(
                path,
                mask_path,
                runtime_python=self.image_runtime_python,
                model_path=self._matting_weights(),
                repository_root=REPOSITORY_ROOT,
            )
        except MattingUnavailable as exc:
            logger.info("job %s falls back to the flat-background cut: %s", job.id, exc)
        else:
            if apply_matte(path, mask_path):
                return "cut the subject out of"
            logger.info("job %s could not use the estimated matte for %s", job.id, path.name)
        return "cut the flat background out of" if cut_out_background(path) else ""

    def _matting_weights(self) -> Path | None:
        """形を推定する重みの場所。未導入なら None（判定は matting.matting_weights と共通）。"""
        return matting_weights(self.model_manifest, self.hf_home, self.model_catalog_manifest, self.model_store_root)

    def matting_runtime(self) -> tuple[Path | None, Path | None]:
        """(画像ランタイムの Python, 重み)。動画のコマの背景抜き（mech_flow）も同じものを使う。"""
        return self.image_runtime_python, self._matting_weights()

    def _validate_output(
        self,
        job: Job,
        output: dict[str, Any],
        job_root: Path,
    ) -> tuple[Path, int, int, list[dict[str, Any]]]:
        path = contained(job_root, Path(output["path"]))
        if path.stat().st_size > MAX_ARTIFACT_BYTES:
            raise ValueError("worker artifact exceeded the 64 MiB limit")
        width, height, validation = validate_png(path)
        outpaint = (
            job.request.operation == "image.edit"
            and job.request.constraints.get("edit_mode") == "outpaint"
        )
        strict_edit = (
            job.request.operation == "image.edit"
            and job.request.constraints.get("strict_edit") is True
            and not outpaint
        )
        source_path = contained(job_root, job_root / "inputs" / "source.png") if strict_edit or outpaint else None
        if strict_edit:
            mask_path = contained(job_root, job_root / "inputs" / "mask.png")
            assert source_path is not None
            validation.append(validate_strict_edit(source_path, mask_path, path))
        if outpaint:
            assert source_path is not None
            validation.append(validate_outpaint(
                source_path,
                path,
                width=int(job.request.constraints["width"]),
                height=int(job.request.constraints["height"]),
            ))
        if is_m5_profile(job.request.profile):
            try:
                validation.extend(validate_m5_image(path, str(job.request.profile)))
            except M5CompanionError as exc:
                raise ValueError(str(exc)) from exc
        return path, width, height, validation

    async def _evaluation_selection(
        self,
        job: Job,
        outputs: list[dict[str, Any]],
        validated: list[tuple[Path, int, int, list[dict[str, Any]]]],
    ) -> tuple[list[int], dict[int, tuple[dict[str, Any], list[str], str]]]:
        if not job.request.qa.semantic:
            return list(range(len(outputs))), {}
        execution = self._host_executions.get(job.id)
        identity = execution.identity if execution is not None else None
        target_count = job.request.output.count
        retry_budget = job.request.qa.max_regeneration_attempts
        if self.creative_evaluator is None or not await self.creative_evaluator.available(identity):
            selected = list(range(target_count))
            return selected, {
                index: (
                    {
                        "validator": "evaluation.unified",
                        "passed": True,
                        "available": False,
                        "reason": "vision_analyzer_unavailable",
                    },
                    ["unified evaluator unavailable; deterministic validation passed"],
                    "",
                )
                for index in selected
            }
        snapshot = self.store.job_profile_snapshot(job.id)
        reference_paths = tuple(
            self.store.asset_path(str(asset_id))
            for asset_id in snapshot.get("reference_asset_ids", [])
        )
        creative_plan = job.request.constraints.get("creative_plan", {})
        if not isinstance(creative_plan, dict):
            creative_plan = {}
        # 用途が分かっているなら、単体の美しさではなく用途への適合を訊く。
        brief, resolved_layout = self._brief_context(job)
        selected: list[int] = []
        reviews: dict[int, tuple[dict[str, Any], list[str], str]] = {}
        rejected = 0
        review_budget_used = 0
        for index, (path, _, _, _) in enumerate(validated):
            try:
                evaluated = await self.creative_evaluator.evaluate(
                    path,
                    job.request.intent,
                    creative_plan=creative_plan,
                    reference_paths=reference_paths,
                    identity=identity,
                    brief=brief,
                    resolved_layout=resolved_layout,
                )
            except CreativeEvaluationError as exc:
                selected.extend(
                    candidate for candidate in range(index, len(validated))
                    if candidate not in selected
                )
                selected = selected[:target_count]
                for candidate in selected:
                    reviews.setdefault(candidate, (
                        {
                            "validator": "evaluation.unified",
                            "passed": True,
                            "available": False,
                            "reason": exc.code,
                        },
                        ["unified evaluator unavailable; deterministic validation passed"],
                        "",
                    ))
                return selected, reviews
            review_budget_used += 1
            result = evaluated.result.model_copy(update={"review_budget_used": review_budget_used})
            validation = {
                "validator": "evaluation.unified",
                "passed": result.accepted_for_requested_constraints,
                "evaluation": result.model_dump(mode="json"),
                "relevant_dimensions": list(evaluated.relevant_dimensions),
            }
            if result.accepted_for_requested_constraints:
                selected.append(index)
                reviews[index] = (validation, [], evaluated.evaluator)
            elif retry_budget == 0:
                selected.append(index)
                reviews[index] = (
                    validation,
                    [f"evaluation advisory: {evaluated.summary}"],
                    evaluated.evaluator,
                )
            else:
                rejected += 1
            if len(selected) == target_count:
                return selected, reviews
            if rejected > retry_budget:
                break
        raise WorkerFailure(
            "semantic_review_exhausted",
            f"semantic review rejected all candidates within retry budget {retry_budget}",
        )

    async def _register_video_outputs(
        self, job: Job, response: dict[str, Any], job_root: Path
    ) -> list[str]:
        """Register a clip the worker already normalized and probed.

        画像側の検証は絵を見る前提で組んである（brief の defect、意味レビュー）。
        動画にそのまま当てても答えが出ないので、ここは形の検証だけを行う。
        中身が本当に動画かは worker 側の probe が見ており、そこを通ったものだけが
        来る。core は job root の外を指されていないことと、寸法・尺・fps が
        worker の申告どおりであることを確かめる。
        """
        outputs = response["outputs"]
        if not isinstance(outputs, list) or len(outputs) != 1:
            raise WorkerFailure("worker_error", "the video worker returned an unexpected output count")
        output = outputs[0]
        if not isinstance(output, dict) or output.get("mime_type") != "video/mp4":
            raise WorkerFailure("worker_error", "the video worker returned an unexpected media type")
        path = contained(job_root, Path(str(output.get("path"))))
        if not path.is_file() or path.stat().st_size <= 0:
            raise WorkerFailure("worker_error", "the video worker produced no file")
        if path.stat().st_size > MAX_ARTIFACT_BYTES:
            raise WorkerFailure("artifact_too_large", "the clip exceeded the 64 MiB artifact bound")
        width = output.get("width")
        height = output.get("height")
        duration = output.get("duration_sec")
        frame_rate = output.get("frame_rate")
        if not all(isinstance(value, int) and value > 0 for value in (width, height)):
            raise WorkerFailure("worker_error", "the clip has no usable dimensions")
        if not all(
            isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
            for value in (duration, frame_rate)
        ):
            raise WorkerFailure("worker_error", "the clip has no usable duration")

        model = response["model"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        now = utc_now()
        asset_id = f"asset_{uuid.uuid4().hex}"
        provenance_id = f"prov_{uuid.uuid4().hex}"
        # 参照画像と動きの手本は、この動画の親である（lineage）。
        parents = (
            [item.resolved_asset_id for item in job.request.inputs]
            if self._is_character_animate(job) else []
        )
        asset = Asset(
            id=asset_id,
            job_id=job.id,
            parent_asset_ids=parents,
            mime_type="video/mp4",
            width=int(width),
            height=int(height),
            duration_sec=float(duration),
            frame_rate=float(frame_rate),
            size_bytes=path.stat().st_size,
            sha256=digest,
            suggested_filename=f"media-forge-{job.id[4:12]}.mp4",
            provenance_id=provenance_id,
            created_at=now,
        )
        provenance = Provenance(
            id=provenance_id,
            asset_id=asset_id,
            parent_asset_ids=parents,
            operation=job.request.operation,
            intent=job.request.intent,
            model_id=str(model["id"]),
            model_version=str(model["version"]),
            weights_hash=str(model["weights_hash"]),
            license=str(model["license"]),
            runtime_adapter=str(model["runtime_adapter"]),
            runtime_version=str(model["runtime_version"]),
            tool_versions={"media-forge": __version__, "ffmpeg.normalize": "1.0.0"},
            seed=int(response.get("seed", 0)),
            parameters={
                "model_policy": job.request.model_policy,
                "constraints": dict(job.request.constraints),
                "output": job.request.output.model_dump(mode="json"),
                **({"model_route": self._route_summary(job.id)} if job.id in self._routes else {}),
            },
            reference_asset_hashes={},
            postprocessing=[str(item) for item in response.get("postprocessing", [])],
            validation=[{
                "validator": "video.normalized",
                "status": "passed",
                "width": int(width),
                "height": int(height),
                "duration_sec": float(duration),
                "frame_rate": float(frame_rate),
                "frame_count": output.get("frame_count"),
            }],
            warnings=[],
            output_sha256=digest,
            created_at=now,
        )
        self.store.register_asset(asset, provenance, path)
        return [asset_id]

    async def _register_outputs(self, job: Job, response: dict[str, Any], job_root: Path) -> list[str]:
        if job.request.operation == "video.generate":
            return await self._register_video_outputs(job, response, job_root)
        outputs = response["outputs"]
        expected = job.request.output.count + (
            job.request.qa.max_regeneration_attempts if job.request.qa.semantic else 0
        )
        if not isinstance(outputs, list) or len(outputs) != expected:
            raise ValueError("worker returned an unexpected output count")
        model = response["model"]
        reference_hashes = {
            item.resolved_asset_id: self.store.get_asset(item.resolved_asset_id).sha256 for item in job.request.inputs
        }
        snapshot = self.store.job_profile_snapshot(job.id)
        for asset_id in snapshot.get("reference_asset_ids", []):
            reference_hashes[str(asset_id)] = self.store.get_asset(str(asset_id)).sha256
        if job.request.constraints.get("strict_edit") is True and job.request.constraints.get("edit_mode") != "outpaint":
            mask_id = str(job.request.constraints["editable_mask_asset_id"])
            reference_hashes[mask_id] = self.store.get_asset(mask_id).sha256
        # 生成は学習寸法のバケットで行われる（_resolved_request の snap_to_native）。
        # brief が決めた画面はそのバケットとは限らないので、検査より先に要求どおりの
        # 画面へ揃える。ここで揃えないと、比を守って描けた画が canvas_mismatch で
        # 毎回落ちる。揃えるのは決定的な操作なので、検査の前で完結させる。
        self._conform_outputs(job, outputs, job_root)
        # 透過は生成では作れない。brief が求めているなら、検査より前に
        # 決定的に作る。ここで作らないと sprite / icon / emblem は
        # alpha_missing で必ず落ちる（作れないものを咎めるだけになる）。
        self._cutout_outputs(job, outputs, job_root)
        # Complete every deterministic validation before invoking a subjective
        # reviewer. A semantic pass can therefore never mask file/invariant failure.
        validated = [self._validate_output(job, output, job_root) for output in outputs]
        # brief に対して客観的に誤っている候補を落とす。複数枚を頼まれている
        # のに 1 枚の defect で全部を捨てるのは、候補を出す意味を消してしまう。
        # ただし残りが 0 なら理由を名指しで失敗する。黙って返さない。
        defects = [
            self._brief_defects(job, width, height, validation)
            for _path, width, height, validation in validated
        ]
        usable = [index for index, found in enumerate(defects) if not found]
        if not usable:
            raise BriefDefectError(defects[0] if defects else [])
        dropped = len(validated) - len(usable)
        if dropped:
            logger.info(
                "job %s dropped %d candidate(s) that did not satisfy the brief: %s",
                job.id,
                dropped,
                [item.document() for found in defects for item in found],
            )
            outputs = [outputs[index] for index in usable]
            validated = [validated[index] for index in usable]
        brief_warnings = [
            f"{dropped} candidate(s) did not satisfy the asset brief and were discarded"
        ] if dropped else []
        # hard_constraints は「譲れない」と宣言されたものだが、その中身を確かめ
        # られるのは評価器だけである。既定で評価器を回さないのは意図した設計
        # （毎回の model 載せ替えを強いない）なので、ここでは回さない。
        # 黙るのは別で、A5 実行で "no text in the image" を宣言した資産が文字
        # 入りで返り、warnings は空だった。確かめていないことを、確かめたよう
        # に見せない。
        unverified = self._unverified_hard_constraints(job)
        if unverified:
            brief_warnings.append(
                "以下は宣言された必須条件ですが、この実行では検査していません"
                f"（qa.semantic を有効にすると検査します）: {'; '.join(unverified)}"
            )
        selected, evaluations = await self._evaluation_selection(job, outputs, validated)
        asset_ids: list[str] = []
        self.store.update_job(job.id, phase="validate", progress=0.75)
        for result_index, candidate_index in enumerate(selected):
            output = outputs[candidate_index]
            path, width, height, validation = validated[candidate_index]
            sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
            review_validation, warnings, reviewer = evaluations.get(candidate_index, ({}, [], ""))
            warnings = [*brief_warnings, *warnings]
            if review_validation:
                validation.append(review_validation)
            now = utc_now()
            asset_id = f"asset_{uuid.uuid4().hex}"
            provenance_id = f"prov_{uuid.uuid4().hex}"
            parent_asset_ids = (
                [job.request.inputs[0].resolved_asset_id]
                if job.request.operation == "image.edit"
                else [item.resolved_asset_id for item in job.request.inputs]
            )
            asset = Asset(
                id=asset_id,
                job_id=job.id,
                parent_asset_ids=parent_asset_ids,
                mime_type="image/png",
                width=width,
                height=height,
                size_bytes=path.stat().st_size,
                sha256=sha256,
                suggested_filename=f"media-forge-{job.id[4:12]}-{result_index + 1}.png",
                provenance_id=provenance_id,
                created_at=now,
            )
            provenance = Provenance(
                id=provenance_id,
                asset_id=asset_id,
                parent_asset_ids=asset.parent_asset_ids,
                operation=job.request.operation,
                intent=job.request.intent,
                model_id=str(model["id"]),
                model_version=str(model["version"]),
                weights_hash=str(model["weights_hash"]),
                license=str(model["license"]),
                runtime_adapter=str(model["runtime_adapter"]),
                runtime_version=str(model["runtime_version"]),
                tool_versions={
                    "media-forge": __version__,
                    "validator.png": "1.0.0",
                    **({"evaluator.unified": reviewer} if reviewer else {}),
                },
                seed=int(output.get("seed", response["seed"])),
                parameters={
                    "model_policy": job.request.model_policy,
                    "constraints": job.request.constraints,
                    "output": job.request.output.model_dump(mode="json"),
                    # なぜこのモデルが選ばれたか。provenance にしか置かない。
                    # 生成応答や capability discovery にモデル名を出さない規約
                    # （AGENTS.md 7 / docs/api.md）を保つ。
                    **({"model_route": self._route_summary(job.id)} if self._routes.get(job.id) else {}),
                    **({"resolved_profiles": snapshot.get("profiles", {})} if snapshot else {}),
                    # どう載せて、どう量子化して作ったか。同じ model_id と
                    # weights_hash でも、載せ方と量子化で出る絵は変わる（実測:
                    # text_encoder を int4 にすると埋め込みの誤差が 14% に跳ね、
                    # 絵が別物になった）。残さないと後から区別できない。
                    **_placement_summary(response),
                },
                reference_asset_hashes=reference_hashes,
                postprocessing=[str(item) for item in response.get("postprocessing", [])],
                validation=validation,
                warnings=warnings,
                output_sha256=sha256,
                created_at=now,
            )
            self.store.update_job(job.id, phase="package", progress=0.85)
            self.store.update_job(job.id, phase="register_asset", progress=0.92)
            self.store.register_asset(asset, provenance, path)
            asset_ids.append(asset_id)
        return asset_ids
