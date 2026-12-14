"""2D ゲーム素材の画面（Game2dStudio）の口。

画面が扱う「素材 1 つ」（候補 → 選んだ 1 枚 → 動作ごとのシート）を、**新しい保存先を作らずに**
既存の asset・provenance・job から引いて組み立てる。

- 候補: provenance.operation = "sprite.candidate" の PNG（parameters に sprite_project・要求・元の大きな画像の id）。
- 動作のシート: operation = "sprite.animate"（または sprite.turnaround）の PNG。画面で作ったものは parameters に
  sprite_project・sprite_candidate・sprite_action・sprite_loop を持つ。コマの外す・並べ替え・長さは「版」として
  新しい asset（同じ operation）に残し、いちばん新しい版を見る。
- 仕事: 画面の仕事は 1 つの親 job（constraints.sprite_kind = candidates | animate）。進み具合・中止・失敗は既存の
  Jobs の流儀（job.changed・jobs.cancel）にそのまま乗る。中の画像生成は既存の image job を投入する。
- 画面の外（OpenCode・MCP）で作った sprite asset も同じ一覧に出す。元の画像（parent_asset_ids の先頭）でまとめる。

契約は docs/design-game-asset-authoring.md §8。ここは §8 の道具を呼ぶ側であって、別の生成の道は持たない。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import random
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from PIL import Image

from . import pixelart as pa
from . import spritesheet as ss
from . import sprite_runtime
from . import vfx as sprite_vfx
from .domain import ErrorDetail, JobRequest, JobStatus
from .sprite_motion import MOTIONS
from .sprite_outputs import BuiltOutputs, build_outputs, options_of, publish
from .sprite_recipes import (
    LOOPING, SpriteRecipeError, generate_request, run_animate, run_generate,
)
from .sprite_requests import AnimationSettings, SpriteAnimateRequest, SpriteGenerateRequest, SpriteSettings

logger = logging.getLogger(__name__)

SUBJECTS = ("ship", "character", "prop", "effect")
SPRITE_OPERATIONS = {"sprite.vfx", "sprite.postprocess", "sprite.turnaround", "sprite.animate", "sprite.candidate"}
TERMINAL = {"succeeded", "failed", "canceled"}
SIZES = [16, 24, 32, 48, 64, 96, 128]
SIDE = 1024
SUBJECT_HINT = {
    "ship": "a spaceship seen from above", "character": "a game character", "prop": "a game item or object",
    "effect": "a visual effect",
}

# 画面の題材 → 生成の様式（sprite_recipes.style_for の題材）。人物の様式（既定）で描かせると、船・物・効果まで人物になる。
STYLE_SUBJECT = {"ship": "ship", "character": "character", "prop": "object", "effect": "effect"}

# (id, 既定のコマ数, どの種類で選べるか, 最初から選んでおく種類, GPU を使わない動きか)
ACTION_TABLE: list[tuple[str, int, tuple[str, ...], tuple[str, ...], bool]] = [
    ("idle", 4, ("ship", "character", "prop"), ("ship", "character", "prop"), True),
    ("walk", 4, ("character",), ("character",), False),
    ("run", 4, ("character",), (), False),
    ("attack", 4, ("ship", "character"), ("ship", "character"), False),
    ("hit", 3, ("ship", "character", "prop"), (), False),
    ("die", 3, ("character",), (), False),
    ("explode", 3, ("ship", "prop", "effect"), ("ship", "effect"), False),
    ("bob", 4, ("ship", "character", "prop"), (), True),
    ("bounce", 4, ("character", "prop"), (), True),
    ("breathe", 4, ("character",), (), True),
    ("shake", 4, ("ship", "character", "prop"), (), True),
    ("flash", 4, ("ship", "character", "prop", "effect"), (), True),
]
PALETTE_NAMES = {"pico8": ("PICO-8", "PICO-8"), "gameboy": ("ゲームボーイ風", "Game Boy style")}
EXPORT_FORMATS = ["sheet", "gif", "apng", "rgb565"]
EXPORT_SCALES = [1, 2, 4, 8]


class SpriteWorkspaceError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


class _Canceled(Exception):
    pass


Submit = Callable[[JobRequest], dict[str, Any]]


def _luma(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.299 * r + 0.587 * g + 0.114 * b


class SpriteWorkspace:
    def __init__(self, store: Any, *, submit: Submit, cancel_job: Callable[[str], Awaitable[Any]],
                 wait_cleanup: Callable[[str], Awaitable[Any]],
                 keep_warm: Callable[[], Any]) -> None:
        self.store = store
        self._submit = submit
        self._cancel_job = cancel_job
        self._wait_cleanup = wait_cleanup
        self._keep_warm = keep_warm
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._presets: list[dict[str, str]] | None = None

    # ── 起動・停止 ──────────────────────────────────────────────────────────
    def recover(self) -> int:
        """前の起動で走っていた画面の仕事は、もう誰も進めていない。終わった印を付ける（出来た分の asset は残る）。"""
        count = 0
        for job in self.store.list_jobs(500, include_cleared=True):
            if _kind(job) and job.status.value in {"queued", "running"}:
                self.store.update_job(job.id, status=JobStatus.FAILED, phase=None, progress=1, preserve_terminal=True,
                                      error=ErrorDetail(code="service_stopped", message="Service stopped while the job was active"))
                count += 1
        return count

    async def stop(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    def forget_presets(self) -> None:
        """Node を入れた直後に、次の options で preset を読み直させる。"""
        self._presets = None

    # ── 選べるもの ──────────────────────────────────────────────────────────
    async def options(self) -> dict[str, Any]:
        if self._presets is None:
            try:
                found = await asyncio.to_thread(sprite_vfx.list_presets)
                self._presets = [{"id": key, "description": value, "description_en": value} for key, value in sorted(found.items())]
            except sprite_vfx.VfxError:
                # node の実行環境が無い。エフェクトの preset だけ出さない（ほかは使える）。次の呼び出しでまた試す。
                return self._options([])
        return self._options(self._presets)

    def _options(self, presets: list[dict[str, str]]) -> dict[str, Any]:
        return {
            "sizes": SIZES, "default_size": 32,
            "palettes": [{"id": key, "name": PALETTE_NAMES.get(key, (key, key))[0], "name_en": PALETTE_NAMES.get(key, (key, key))[1],
                          "colors": list(colors)} for key, colors in pa.BUNDLED_PALETTES.items()],
            "default_palette": "auto", "custom_palette_max": 64, "auto_colors": [4, 8, 16, 32], "default_auto_colors": 16,
            # 向きは 1（正面だけ）か、4・8（向きの見本 = turnaround を作る）。動きは正面だけ作る。
            "directions": [1, 4, 8],
            "actions": [{"id": name, "frames": frames, "loop": name in LOOPING, "subjects": list(subjects),
                         **({"preset": True} if presets_for else {}),
                         **({"procedural": True} if procedural else {})}
                        for name, frames, subjects, presets_for, procedural in ACTION_TABLE],
            "candidate_counts": [1, 2, 4, 6, 8], "default_candidates": 4,
            "outlines": ["none", "auto"], "dithers": ["none", "floyd", "bayer"],
            "effect_presets": presets, "tools": sprite_runtime.status(), "export_formats": EXPORT_FORMATS, "export_scales": EXPORT_SCALES,
        }

    # ── 一覧・1 件 ──────────────────────────────────────────────────────────
    def _records(self) -> tuple[dict[str, list[tuple[Any, Any]]], dict[str, list[Any]]]:
        """sprite の PNG を project ごとに（新しい順）、親 job を project ごとに（古い順）まとめる。"""
        groups: dict[str, list[tuple[Any, Any]]] = {}
        for asset, prov in self.store.list_asset_records(1500):
            if asset.mime_type != "image/png" or not prov.operation.startswith("sprite."):
                continue
            if prov.operation in SPRITE_OPERATIONS:
                groups.setdefault(group_of(asset, prov), []).append((asset, prov))
        jobs: dict[str, list[Any]] = {}
        for job in reversed(self.store.list_jobs(800, include_cleared=True)):
            if (kind := _kind(job)):
                jobs.setdefault(str(job.request.constraints.get("sprite_project") or ""), []).append(job)
        return groups, jobs

    def list(self) -> list[dict[str, Any]]:
        groups, jobs = self._records()
        items = [self._project(key, groups.get(key, []), jobs.get(key, []), light=True) for key in {*groups, *jobs}]
        items = [item for item in items if item is not None]
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return [{key: item[key] for key in ("id", "title", "subject", "size", "state", "origin", "updated_at", "thumbnail", "action_count")}
                for item in items]

    def get(self, project_id: str) -> dict[str, Any]:
        groups, jobs = self._records()
        found = self._project(project_id, groups.get(project_id, []), jobs.get(project_id, []))
        if found is None:
            raise SpriteWorkspaceError("sprite_not_found")
        return found

    def _project(self, key: str, assets: list[tuple[Any, Any]], jobs: list[Any], *, light: bool = False) -> dict[str, Any] | None:
        if not assets and not jobs:
            return None
        workspace = key.startswith("spr_")
        candidates = [(a, p) for a, p in assets if p.operation == "sprite.candidate"
                      or (not workspace and p.operation == "sprite.postprocess" and not _is_sheet(p))
                      or (not workspace and p.operation == "sprite.vfx" and not _is_sheet(p))]
        sheets = [(a, p) for a, p in assets if p.operation in {"sprite.animate", "sprite.turnaround"}
                  or (p.operation in {"sprite.postprocess", "sprite.vfx"} and _is_sheet(p))]
        # 候補は、いちばん新しい「候補作り」の分だけ（作り直したら前の分は画面から外れる。asset は残る）。
        if workspace and candidates:
            latest = candidates[0][1].parameters.get("batch")
            candidates = [(a, p) for a, p in candidates if p.parameters.get("batch") == latest]
        candidates.sort(key=lambda pair: (pair[1].parameters.get("index", 0), pair[0].created_at))
        request = self._request(key, assets, jobs)
        active = next((job for job in reversed(jobs) if job.status.value in {"queued", "running"}), None)
        newest = jobs[-1] if jobs else None
        chosen: str | None = None
        candidate_ids = {a.id for a, _ in candidates}
        for job in reversed(jobs):
            if _kind(job) == "animate" and job.request.constraints.get("candidate_id") in candidate_ids:
                chosen = str(job.request.constraints["candidate_id"])
                break
        if chosen is None:
            chosen = next((str(p.parameters["sprite_candidate"]) for a, p in sheets if p.parameters.get("sprite_candidate") in candidate_ids), None)
        if chosen is None and not workspace and candidates:
            chosen = candidates[0][0].id
        animations = self._animations(sheets, chosen, workspace, request) if not light else []
        if light:
            made = {(p.parameters.get("sprite_action") or p.parameters.get("action") or p.operation) for a, p in sheets
                    if not workspace or p.parameters.get("sprite_candidate") == chosen}
        else:
            made = {item["action"] for item in animations}
        if active is not None:
            state = "animating" if _kind(active) == "animate" else "generating"
        elif not candidates:
            state = "failed"
        elif chosen and made:
            state = "ready"
        else:
            state = "choosing"
        error = None
        if active is None and newest is not None and newest.status.value in {"failed", "canceled"}:
            error = "canceled" if newest.status.value == "canceled" else (newest.error.code if newest.error else "media_job_failed")
        shown = next((pair for pair in candidates if pair[0].id == chosen), candidates[0] if candidates else None)
        updated = max([a.created_at for a, _ in assets] + [j.updated_at for j in jobs])
        size = int(request.get("size") or (shown[0].width if shown else 32) or 32)
        project = {
            "id": key, "title": str(request.get("description", ""))[:60].strip() or str(request.get("effect_preset") or ""),
            "subject": request["subject"], "size": size, "state": state, "origin": "workspace" if workspace else "agent",
            "updated_at": updated, "thumbnail": _ref(shown[0]) if shown else None, "action_count": len(made),
        }
        if light:
            return project
        return {
            **project, "request": request, "colors": self._colors(request, shown[0] if shown else None),
            # 動きは正面だけ作る。向きの見本（turnaround）は 1 つの動作として並ぶ。
            "directions": 1, "job_id": active.id if active else None,
            "candidates": [{"id": a.id, "image": _ref(a)} for a, _ in candidates],
            "chosen_candidate_id": chosen, "animations": animations, "error_code": error,
        }

    def _request(self, key: str, assets: list[tuple[Any, Any]], jobs: list[Any]) -> dict[str, Any]:
        for job in reversed(jobs):
            value = job.request.constraints.get("sprite_request")
            if isinstance(value, dict):
                return value
        for _, prov in assets:
            value = prov.parameters.get("sprite_request")
            if isinstance(value, dict):
                return value
        # 画面の外で作ったもの。分かる範囲で組み立てる。
        asset, prov = assets[-1]
        sprite = prov.parameters.get("sprite") if isinstance(prov.parameters.get("sprite"), dict) else {}
        palette: dict[str, Any] = {"auto": int(sprite.get("colors") or 16)}
        if isinstance(sprite.get("palette"), str):
            palette = {"preset": sprite["palette"]}
        elif isinstance(sprite.get("palette"), list):
            palette = {"colors": sprite["palette"]}
        side = int(sprite.get("size") or asset.height or 32)
        return {"subject": "effect" if prov.operation == "sprite.vfx" else "prop",
                "description": prov.intent.removeprefix("Sprite postprocess: ").removeprefix("Sprite VFX: ")[:200],
                "size": side, "palette": palette, "directions": 1, "actions": []}

    def _colors(self, request: dict[str, Any], shown: Any) -> list[str]:
        palette = request.get("palette") or {}
        if "colors" in palette:
            return [str(c) for c in palette["colors"]]
        if "preset" in palette and palette["preset"] in pa.BUNDLED_PALETTES:
            return list(pa.BUNDLED_PALETTES[palette["preset"]])
        if shown is None:
            return []
        try:
            with Image.open(self.store.asset_path(shown.id)) as opened:
                image = opened.convert("RGBA")
        except (OSError, KeyError):
            return []
        found = {f"#{r:02x}{g:02x}{b:02x}" for r, g, b, a in getattr(image, "get_flattened_data", image.getdata)() if a >= 128}
        return sorted(found, key=_luma)[:64]

    def _animations(self, sheets: list[tuple[Any, Any]], chosen: str | None, workspace: bool,
                    request: dict[str, Any]) -> list[dict[str, Any]]:
        seen: dict[tuple[str, int], dict[str, Any]] = {}
        for asset, prov in sheets:  # 新しい順。いちばん新しい版が勝つ。
            if workspace and chosen and prov.parameters.get("sprite_candidate") != chosen:
                continue
            action = str(prov.parameters.get("sprite_action") or prov.parameters.get("action")
                         or ("turnaround" if prov.operation == "sprite.turnaround" else _tag_of(prov) or "idle"))
            direction = int(prov.parameters.get("sprite_direction") or 0)
            if (action, direction) in seen:
                continue
            frames = prov.parameters.get("sprite_frames") or _frames_of(action, direction, prov)
            if not frames:
                continue
            loop = prov.parameters.get("sprite_loop")
            seen[(action, direction)] = {
                "action": action, "direction": direction, "loop": bool(action in LOOPING if loop is None else loop),
                "sheet": _ref(asset), "frames": frames, "asset_id": asset.id,
            }
        order = {name: index for index, name in enumerate([*request.get("actions", []), "turnaround"])}
        return sorted(({k: v for k, v in item.items() if k != "asset_id"} for item in seen.values()),
                      key=lambda item: (order.get(item["action"], 99), item["direction"]))

    # ── 仕事を始める ────────────────────────────────────────────────────────
    def _validate(self, request: dict[str, Any]) -> dict[str, Any]:
        subject = request.get("subject")
        description = str(request.get("description", "")).strip()
        preset = request.get("effect_preset") or None
        if subject not in SUBJECTS or not (description or preset) or not isinstance(request.get("size"), int) \
                or not 8 <= request["size"] <= 256 or not isinstance(request.get("palette"), dict) \
                or request.get("directions", 1) not in (1, 4, 8):
            raise SpriteWorkspaceError("invalid_sprite_request")
        actions = request.get("actions") or []
        known = {name for name, *_ in ACTION_TABLE}
        if not isinstance(actions, list) or not actions or any(a not in known for a in actions):
            raise SpriteWorkspaceError("invalid_sprite_request")
        count = request.get("candidates")
        if count is not None and (not isinstance(count, int) or not 1 <= count <= 8):
            raise SpriteWorkspaceError("invalid_sprite_request")
        self._settings(request)  # 形の検査
        return {**request, "description": description}

    def _settings(self, request: dict[str, Any]) -> SpriteSettings:
        palette = request["palette"]
        values: dict[str, Any] = {"size": request["size"], "dither": request.get("dither") or "none"}
        outline = request.get("outline")
        values["outline"] = "auto" if outline == "auto" else None
        if "preset" in palette:
            values["palette"] = palette["preset"]
        elif "colors" in palette:
            values["palette"] = list(palette["colors"])
        elif "auto" in palette:
            values["colors"] = int(palette["auto"])
        try:
            settings = SpriteSettings.model_validate(values)
            if settings.palette is not None:
                pa.parse_palette(settings.palette)
        except Exception as exc:  # noqa: BLE001 - 形の誤りは 1 つの理由にそろえる
            raise SpriteWorkspaceError("invalid_sprite_request", str(exc)[:200]) from exc
        return settings

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        request = self._validate(request)
        project = f"spr_{uuid.uuid4().hex}"
        return self._start(project, "candidates", request, {})

    def regenerate(self, project_id: str) -> dict[str, Any]:
        current = self.get(project_id)
        if not project_id.startswith("spr_"):
            raise SpriteWorkspaceError("sprite_not_editable", "画面で作った素材だけ作り直せる")
        self._require_idle(current)
        return self._start(project_id, "candidates", self._validate(current["request"]), {})

    def animate(self, project_id: str, candidate_id: str, actions: list[str]) -> dict[str, Any]:
        current = self.get(project_id)
        self._require_idle(current)
        if candidate_id not in {c["id"] for c in current["candidates"]}:
            raise SpriteWorkspaceError("candidate_not_found")
        request = current["request"]
        known = {name: subjects for name, _, subjects, _, _ in ACTION_TABLE}
        if not actions or any(a not in known or request["subject"] not in known[a] for a in actions):
            raise SpriteWorkspaceError("invalid_sprite_request")
        source = self.store.get_provenance(candidate_id).parent_asset_ids
        if request.get("effect_preset"):
            source = [candidate_id]  # preset のエフェクトは元の大きな画像を使わない
        if not source:
            raise SpriteWorkspaceError("candidate_has_no_source", "元の大きな画像が無いので動きを作れない")
        return self._start(project_id, "animate", {**request, "actions": actions},
                           {"candidate_id": candidate_id, "source_asset_id": source[0]})

    def _require_idle(self, current: dict[str, Any]) -> None:
        if current["job_id"]:
            raise SpriteWorkspaceError("sprite_busy", "いま作っている途中")

    def _start(self, project: str, kind: str, request: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
        title = request.get("description") or request.get("effect_preset") or "sprite"
        label = "candidates" if kind == "candidates" else "frames"
        job = self.store.create_job(JobRequest(
            operation="image.generate", intent=f"Sprite {label}: {title}"[:200],
            constraints={"sprite_project": project, "sprite_kind": kind, "sprite_request": request, **extra},
        ), initial_status=JobStatus.RUNNING, initial_phase="sprite")
        runner = self._run_candidates if kind == "candidates" else self._run_animate
        task = asyncio.create_task(self._guard(job.id, runner(job.id, project, request, extra)), name=f"sprite-{job.id}")
        self._tasks[job.id] = task
        task.add_done_callback(lambda _t, key=job.id: self._tasks.pop(key, None))
        return self.get(project)

    async def _guard(self, job_id: str, work: Awaitable[list[str]]) -> None:
        try:
            async with self._keep_warm():
                assets = await work
            self.store.update_job(job_id, status=JobStatus.SUCCEEDED, phase=None, progress=1, asset_ids=assets, preserve_terminal=True)
        except _Canceled:
            self.store.update_job(job_id, status=JobStatus.CANCELED, phase=None, progress=1, preserve_terminal=True)
        except asyncio.CancelledError:
            self.store.update_job(job_id, status=JobStatus.FAILED, phase=None, progress=1, preserve_terminal=True,
                                  error=ErrorDetail(code="service_stopped", message="Service stopped while the job was active"))
            raise
        except (SpriteRecipeError, SpriteWorkspaceError, pa.PixelArtError, sprite_vfx.VfxError) as exc:
            code = getattr(exc, "code", "sprite_failed")
            self.store.update_job(job_id, status=JobStatus.FAILED, phase=None, progress=1, preserve_terminal=True,
                                  error=ErrorDetail(code=str(code), message=str(exc)[:300]))
        except Exception as exc:  # noqa: BLE001 - 仕事の失敗は job に残す。握り潰さない
            logger.exception("sprite job failed")
            self.store.update_job(job_id, status=JobStatus.FAILED, phase=None, progress=1, preserve_terminal=True,
                                  error=ErrorDetail(code="sprite_failed", message=str(exc)[:300]))

    def _step(self, job_id: str, done: float, total: int, phase: str = "sprite") -> None:
        if self.store.cancel_requested(job_id):
            raise _Canceled
        self.store.update_job(job_id, phase=phase, progress=min(0.98, max(0.02, done / total)), preserve_terminal=True)

    def _runner(self, job_id: str, done: Callable[[], float], total: int) -> Callable[[JobRequest], Awaitable[dict[str, Any]]]:
        """image job を投入して終わりまで待つ。待つ間に親の中止を見て、中の job も止める。"""
        async def run(job_request: JobRequest) -> dict[str, Any]:
            child = self._submit(job_request)
            child_id = child["id"]
            while True:
                if self.store.cancel_requested(job_id):
                    await self._cancel_job(child_id)
                    raise _Canceled
                current = self.store.get_job(child_id)
                if current.status.value in TERMINAL:
                    await self._wait_cleanup(child_id)
                    return current.model_dump(mode="json")
                self.store.update_job(job_id, phase="sprite", progress=min(0.98, max(0.02, (done() + current.progress) / total)),
                                      preserve_terminal=True)
                await asyncio.sleep(0.1)
        return run

    # ── 候補作り ────────────────────────────────────────────────────────────
    async def _run_candidates(self, job_id: str, project: str, request: dict[str, Any], extra: dict[str, Any]) -> list[str]:
        settings = self._settings(request)
        preset = request.get("effect_preset")
        count = 1 if preset else int(request.get("candidates") or 4)
        base_seed = request.get("seed")
        if not isinstance(base_seed, int):
            base_seed = random.randrange(0, 2**31 - count - 1)
        tag = {"sprite_project": project, "batch": job_id, "sprite_request": request}
        finished = 0
        run = self._runner(job_id, lambda: finished, count)
        made: list[str] = []
        for index in range(count):
            self._step(job_id, finished, count)
            seed = base_seed + index
            if preset:
                shown = await asyncio.to_thread(self._render_effect, request, preset, settings)
                images, source = [shown], []
                name = "effect"
            else:
                prompt = f"{SUBJECT_HINT[request['subject']]}: {request['description']}"
                terminal = await run(generate_request(prompt, seed, SIDE, STYLE_SUBJECT[request["subject"]]))
                if terminal.get("status") != "succeeded" or not terminal.get("asset_ids"):
                    code = (terminal.get("error") or {}).get("code", "media_job_failed")
                    raise SpriteRecipeError(str(code), f"生成 job が成功しなかった（{code}）")
                big = str(terminal["asset_ids"][0])
                with Image.open(self.store.asset_path(big)) as opened:
                    opened.load()
                    images = [opened.convert("RGBA")]
                source, name = [big], "candidate"
            built = await asyncio.to_thread(
                build_outputs, images, name=f"{name}_{index + 1}", sprite=settings, animation=AnimationSettings(),
                outputs=["png"], already_processed=bool(preset))
            result = await asyncio.to_thread(
                publish, self.store, built, request=_asset_request(f"Sprite candidate: {request['description'][:100]}", source),
                parent_asset_ids=source, operation="sprite.candidate", intent=f"Sprite candidate: {request['description'][:200]}",
                parameters={**tag, "index": index, "seed": seed, "sprite": settings.model_dump(mode="json")},
                job_id=job_id, seed=seed, finish_job=False)
            made.extend(result["asset_ids"])
            finished += 1
        return made

    def _render_effect(self, request: dict[str, Any], preset: str, settings: SpriteSettings) -> Image.Image:
        import tempfile
        from pathlib import Path
        side = int(request["size"])
        with tempfile.TemporaryDirectory(prefix="mf-vfx-out-") as tmp:
            result = sprite_vfx.render_vfx(out_dir=Path(tmp) / "out", preset=preset, source=None, size=(side, side), frames=None, gif=False)
            images, _ = sprite_vfx.load_frames(result)
        return images[len(images) // 2].convert("RGBA")

    # ── 動き作り ────────────────────────────────────────────────────────────
    async def _run_animate(self, job_id: str, project: str, request: dict[str, Any], extra: dict[str, Any]) -> list[str]:
        settings = self._settings(request)
        actions: list[str] = list(request["actions"])
        directions = int(request.get("directions") or 1)
        candidate, source = extra["candidate_id"], extra["source_asset_id"]
        if request.get("effect_preset"):
            return await self._run_effect(job_id, project, request, candidate)
        total = len(actions) + (1 if directions > 1 else 0)
        finished = 0
        run = self._runner(job_id, lambda: finished, total)
        made: list[str] = []
        seed = int(request["seed"]) if isinstance(request.get("seed"), int) else 42
        tag = {"sprite_project": project, "sprite_candidate": candidate, "batch": job_id}
        if directions > 1:
            self._step(job_id, finished, total)
            result = await run_generate(self.store, run, SpriteGenerateRequest(
                prompt=request["description"] or "sprite", kind="turnaround", directions=directions, base_asset_id=source,
                seed=seed, name="turnaround", sprite=settings, outputs=["sheet"]),
                tag={**tag, "sprite_action": "turnaround", "sprite_loop": False}, job_id=job_id)
            made.extend(result["asset_ids"])
            finished += 1
        by_name = {name: frames for name, frames, *_ in ACTION_TABLE}
        for action in actions:
            self._step(job_id, finished, total)
            frames = request.get("frames_per_action") or by_name[action]
            result = await run_animate(self.store, run, SpriteAnimateRequest(
                base_asset_id=source, subject=STYLE_SUBJECT[request["subject"]], action=action, frames=max(2, min(16, int(frames))), seed=seed, name=action, sprite=settings,
                animation=AnimationSettings(tag=action, loop=action in LOOPING), outputs=["sheet"]),
                tag={**tag, "sprite_action": action, "sprite_direction": 0, "sprite_loop": action in LOOPING}, job_id=job_id)
            made.extend(result["asset_ids"])
            finished += 1
        return made

    async def _run_effect(self, job_id: str, project: str, request: dict[str, Any], candidate: str) -> list[str]:
        """preset のエフェクト: GPU も job も使わず、手続きで描く。動作は 1 つ（先頭の動作の名前で置く）。"""
        import tempfile
        from pathlib import Path
        self._step(job_id, 0, 1)
        action = request["actions"][0]
        side = int(request["size"])

        def render() -> BuiltOutputs:
            with tempfile.TemporaryDirectory(prefix="mf-vfx-out-") as tmp:
                result = sprite_vfx.render_vfx(out_dir=Path(tmp) / "out", preset=request["effect_preset"], source=None,
                                               size=(side, side), frames=None, gif=False)
                images, durations = sprite_vfx.load_frames(result)
            return build_outputs(images, name=action, sprite=self._settings(request), animation=AnimationSettings(tag=action, loop=action in LOOPING),
                                 outputs=["sheet"], already_processed=True, durations_ms=durations)
        built = await asyncio.to_thread(render)
        result = await asyncio.to_thread(
            publish, self.store, built, request=_asset_request(f"Sprite effect: {request['effect_preset']}", [candidate]),
            parent_asset_ids=[candidate], operation="sprite.animate", intent=f"Sprite effect: {request['effect_preset']}",
            parameters={"sprite_project": project, "sprite_candidate": candidate, "batch": job_id, "sprite_action": action,
                        "sprite_direction": 0, "sprite_loop": action in LOOPING, "preset": request["effect_preset"]},
            job_id=job_id, finish_job=False, model_id="media-forge/pixelbolt")
        return result["asset_ids"]

    # ── コマの編集 ──────────────────────────────────────────────────────────
    async def save_animation(self, project_id: str, edit: dict[str, Any]) -> dict[str, Any]:
        current = self.get(project_id)
        self._require_idle(current)
        found = next((a for a in current["animations"]
                      if a["action"] == edit.get("action") and a["direction"] == edit.get("direction", 0)), None)
        if found is None:
            raise SpriteWorkspaceError("animation_not_found")
        by_id = {f["id"]: f for f in found["frames"]}
        wanted = edit.get("frames")
        if not isinstance(wanted, list) or {w.get("id") for w in wanted} != set(by_id) or len(wanted) != len(by_id):
            raise SpriteWorkspaceError("invalid_sprite_request", "コマの一覧がもとのコマと合わない")
        frames = []
        for item in wanted:
            duration = item.get("duration_ms")
            if not isinstance(duration, int) or isinstance(duration, bool) or not 1 <= duration <= 60000:
                raise SpriteWorkspaceError("invalid_sprite_request", "コマの長さは 1〜60000 ms")
            frames.append({**by_id[item["id"]], "duration_ms": duration, "enabled": bool(item.get("enabled", True))})
        await asyncio.to_thread(self._write_revision, project_id, found, frames, bool(edit.get("loop", found["loop"])))
        return self.get(project_id)

    def _write_revision(self, project_id: str, found: dict[str, Any], frames: list[dict[str, Any]], loop: bool) -> None:
        """並べ替えた順で貼り直した版を、新しい asset として残す（もとのシートは消さない）。"""
        asset_id = found["sheet"]["asset_id"]
        old = self.store.get_provenance(asset_id)
        with Image.open(self.store.asset_path(asset_id)) as opened:
            sheet = opened.convert("RGBA")
        w, h = _cell_of(old, sheet)
        ordered = [sheet.crop((f["x"], f["y"], f["x"] + w, f["y"] + h)) for f in frames]
        columns = min(len(ordered), 8)
        out = Image.new("RGBA", (columns * w, -(-len(ordered) // columns) * h), (0, 0, 0, 0))
        placed = []
        for index, (frame, image) in enumerate(zip(frames, ordered, strict=True)):
            x, y = (index % columns) * w, (index // columns) * h
            out.paste(image, (x, y))
            placed.append({**frame, "x": x, "y": y})
        buffer = io.BytesIO()
        out.save(buffer, format="PNG")
        name = f"{found['action']}.png"
        built = BuiltOutputs(buffer.getvalue(), name, {}, {"revision_of": asset_id, "frame_count": len(placed)}, [], None)
        parameters = {k: v for k, v in old.parameters.items() if k not in {"report", "aseprite"}}
        parameters.update({"sprite_project": project_id, "sprite_action": found["action"], "sprite_direction": found["direction"],
                           "sprite_loop": loop, "sprite_frames": placed, "sprite_cell": [w, h], "revision_of": asset_id})
        publish(self.store, built, request=_asset_request(f"Sprite edit: {found['action']}", [asset_id]), parent_asset_ids=[asset_id],
                operation=old.operation if old.operation in {"sprite.animate", "sprite.turnaround"} else "sprite.animate",
                intent=f"Sprite edit: {found['action']}", parameters=parameters, seed=old.seed)

    # ── 書き出し ────────────────────────────────────────────────────────────
    async def export(self, project_id: str, request: dict[str, Any]) -> dict[str, Any]:
        current = self.get(project_id)
        fmt = request.get("format")
        scale = request.get("scale", 1)
        if fmt not in EXPORT_FORMATS or scale not in EXPORT_SCALES:
            raise SpriteWorkspaceError("invalid_sprite_request")
        wanted = request.get("actions") or []
        chosen = [a for a in current["animations"] if not wanted or a["action"] in wanted]
        if not chosen:
            raise SpriteWorkspaceError("nothing_to_export")
        return await asyncio.to_thread(self._export, project_id, current, chosen, fmt, scale)

    def _export(self, project_id: str, current: dict[str, Any], chosen: list[dict[str, Any]], fmt: str, scale: int) -> dict[str, Any]:
        base = _slug(current["title"]) or "sprite"
        rows: list[tuple[dict[str, Any], list[Image.Image], list[dict[str, Any]]]] = []
        for animation in chosen:
            with Image.open(self.store.asset_path(animation["sheet"]["asset_id"])) as opened:
                sheet = opened.convert("RGBA")
            prov = self.store.get_provenance(animation["sheet"]["asset_id"])
            w, h = _cell_of(prov, sheet)
            used = [f for f in animation["frames"] if f["enabled"]]
            if used:
                rows.append((animation, [sheet.crop((f["x"], f["y"], f["x"] + w, f["y"] + h)) for f in used], used))
        if not rows:
            raise SpriteWorkspaceError("nothing_to_export", "外していないコマが無い")
        parents = [row[0]["sheet"]["asset_id"] for row in rows]
        settings = SpriteSettings(size=max(8, min(256, current["size"])))
        extras: dict[str, bytes] = {}
        report: dict[str, Any] = {"export": fmt, "scale": scale}
        if fmt == "sheet":
            width = max(len(frames) for _, frames, _ in rows)
            cell_w, cell_h = rows[0][1][0].size
            canvas = Image.new("RGBA", (width * cell_w, len(rows) * cell_h), (0, 0, 0, 0))
            document = {"meta": {"image": f"{base}.png", "scale": scale, "frame": {"w": cell_w * scale, "h": cell_h * scale}}, "animations": []}
            for row, (animation, frames, used) in enumerate(rows):
                for column, frame in enumerate(frames):
                    canvas.paste(frame, (column * cell_w, row * cell_h))
                document["animations"].append({
                    "action": animation["action"], "direction": animation["direction"], "loop": animation["loop"],
                    "frames": [{"x": column * cell_w * scale, "y": row * cell_h * scale, "duration_ms": f["duration_ms"]}
                               for column, f in enumerate(used)]})
            canvas = _scaled(canvas, scale)
            document["meta"]["size"] = {"w": canvas.width, "h": canvas.height}
            buffer = io.BytesIO()
            canvas.save(buffer, format="PNG")
            extras[f"{base}.json"] = json.dumps(document, indent=2, ensure_ascii=False).encode("utf-8")
            built = BuiltOutputs(buffer.getvalue(), f"{base}.png", extras, report, [], None)
        else:
            for animation, frames, used in rows:
                name = f"{base}_{animation['action']}" + (f"_{animation['direction']}" if animation["direction"] else "")
                if len(frames) == 1:
                    frames = frames * 2 if fmt in {"gif", "apng"} else frames
                durations = [f["duration_ms"] for f in used] if len(used) > 1 else [used[0]["duration_ms"]] * len(frames)
                scaled = [_scaled(f, 1 if fmt == "rgb565" else scale) for f in frames]
                one = build_outputs(scaled, name=name, sprite=settings, animation=AnimationSettings(
                    tag=animation["action"][:40] or "anim", loop=animation["loop"]), outputs=[fmt], already_processed=True,
                    durations_ms=durations)
                extras.update(one.extras)
            first = rows[0][1][0]
            buffer = io.BytesIO()
            _scaled(first, 1 if fmt == "rgb565" else scale).save(buffer, format="PNG")
            built = BuiltOutputs(buffer.getvalue(), f"{base}_preview.png", extras, report, [], None)
        request = _asset_request(f"Sprite export ({fmt}): {base}", parents)
        result = publish(self.store, built, request=request, parent_asset_ids=parents[:32], operation="sprite.export",
                         intent=request.intent, parameters={"sprite_project": project_id, "format": fmt, "scale": scale})
        files = [{"filename": built.primary_name, "mime_type": "image/png", "asset_id": result["asset_ids"][0]}]
        if len(result["asset_ids"]) > 1:
            files.append({"filename": f"{built.primary_name.rsplit('.', 1)[0]}-bundle.zip", "mime_type": "application/zip",
                          "asset_id": result["asset_ids"][1]})
        return {"files": files}


# ── 組み立ての小さな道具 ───────────────────────────────────────────────────
def _kind(job: Any) -> str | None:
    constraints = getattr(job.request, "constraints", None) or {}
    kind = constraints.get("sprite_kind")
    return kind if kind in {"candidates", "animate"} else None


def group_of(asset: Any, prov: Any) -> str:
    project = prov.parameters.get("sprite_project")
    if isinstance(project, str) and project:
        return project
    return "ext_" + (prov.parent_asset_ids[0] if prov.parent_asset_ids else asset.id)


def _is_sheet(prov: Any) -> bool:
    return isinstance(prov.parameters.get("aseprite"), dict) and len(prov.parameters["aseprite"].get("frames", [])) > 1


def _ref(asset: Any) -> dict[str, Any]:
    return {"asset_id": asset.id, "width": asset.width or 0, "height": asset.height or 0}


def _tag_of(prov: Any) -> str | None:
    tags = ((prov.parameters.get("aseprite") or {}).get("meta") or {}).get("frameTags") or []
    return str(tags[0]["name"]) if tags else None


def _cell_of(prov: Any, sheet: Image.Image) -> tuple[int, int]:
    cell = prov.parameters.get("sprite_cell")
    if isinstance(cell, list) and len(cell) == 2:
        return int(cell[0]), int(cell[1])
    frames = (prov.parameters.get("aseprite") or {}).get("frames") or []
    if frames:
        return int(frames[0]["frame"]["w"]), int(frames[0]["frame"]["h"])
    return sheet.size


def _frames_of(action: str, direction: int, prov: Any) -> list[dict[str, Any]]:
    entries = (prov.parameters.get("aseprite") or {}).get("frames") or []
    return [{"id": f"{action}-{direction}-{i}", "x": int(e["frame"]["x"]), "y": int(e["frame"]["y"]),
             "duration_ms": int(e.get("duration", 100)), "enabled": True} for i, e in enumerate(entries)]


def _scaled(image: Image.Image, scale: int) -> Image.Image:
    return image if scale == 1 else image.resize((image.width * scale, image.height * scale), Image.NEAREST)


def _slug(text: str) -> str:
    out = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "-" for c in text.strip())
    return "-".join(part for part in out.split("-") if part)[:40]


def _asset_request(intent: str, parents: list[str]) -> JobRequest:
    from .domain import AssetInput
    return JobRequest(operation="asset.pack" if parents else "image.generate", intent=intent[:8000],
                      inputs=[AssetInput(asset_id=a) for a in parents[:32]], constraints={"sprite_workspace": True})
