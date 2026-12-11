"""スプライトの生成レシピ（pixel_sprite・turnaround・animate_keyframes）。

画像を描く仕事は既存の `image.generate` / `image.edit` の job にそのまま渡す（同じ klein・同じ
lease・同じ provenance）。ここは「何を・どの順で頼むか」と、結果を後処理（pixelart・spritesheet）
へ渡す所だけを持つ。LLM は持たない（補強が要るときは host/ai.py の共有ルート）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

import asyncio
import hashlib
import io
import uuid

from . import __version__
from . import pixelart as pa
from . import spritesheet as ss
from .domain import Asset, AssetInput, ErrorDetail, JobRequest, JobStatus, Provenance
from .sprite_mask import build_mask, restore_outside
from .store import utc_now
from .sprite_motion import MOTIONS, motion_frames
from .sprite_outputs import build_outputs, options_of, publish
from .sprite_requests import AnimationSettings, SpriteAnimateRequest, SpriteGenerateRequest

# 用途。透過は既存の背景除去（matting→cutout）が生成 job の中で行う。試験では "general" へ差し替える。
SPRITE_BRIEF_ROLE = "sprite"

STYLE = ("Pixel art game sprite, flat colors, a limited palette, hard pixel edges, no anti-aliasing, "
         "no gradients, no outline glow, one subject centered, whole subject visible, plain background")
NEUTRAL_SUBJECT = "one subject centered, whole subject visible"
# 題材ごとの「何を 1 つ描くか」。STYLE に人物の語を入れると、物・効果まで人物になる（AI-017）。
# character は従来の文面そのまま（既定の結果を変えない）。
SUBJECT_PHRASE = {
    "character": "one character centered, full body",
    "object": "one object centered, whole object visible",
    "effect": "one effect centered, whole effect visible, no people, no character",
}
SUBJECT_NOUN = {"character": "character", "object": "object", "effect": "effect"}


def style_for(subject: str = "character") -> str:
    """様式の前置き。人物は従来と同じ文面、物・効果は人物の語を含まない文面。"""
    if subject not in SUBJECT_PHRASE:
        raise SpriteRecipeError("invalid_sprite_request", f"subject は {sorted(SUBJECT_PHRASE)} のどれか: {subject}")
    return STYLE.replace(NEUTRAL_SUBJECT, SUBJECT_PHRASE[subject])




# 様式を崩す語。レトロなドット絵の指定に反するので、見つけたら警告する（黙って消さない）。
# 出どころ: kitepon/sprite-forge-mcp（MIT・fdb346d）の「様式句が抜けるとアニメ調へ流れる」。
# MediaForge は STYLE を必ず先頭へ付ける（上の generate_request / edit_request）。
STYLE_CONFLICT_WORDS = ("anime", "realistic", "photorealistic", "photo", "3d render", "painterly",
                        "watercolor", "oil painting", "smooth shading", "gradient", "anti-aliased", "vector")


def style_conflicts(prompt: str) -> list[str]:
    low = prompt.lower()
    return [w for w in STYLE_CONFLICT_WORDS if w in low]


KEEP = ("Keep exactly the same character as the reference image: the same design, colors, outfit, "
        "proportions, pixel size and art style.")
KEEP_NON_CHARACTER = ("Keep exactly the same {noun} as the reference image: the same design, colors, "
                      "proportions, pixel size and art style.")


def keep_for(subject: str = "character") -> str:
    return KEEP if subject == "character" else KEEP_NON_CHARACTER.format(noun=SUBJECT_NOUN[subject])

DIRECTION_TEXT = {
    "front": "facing the viewer (front view)", "right": "facing right (side view, profile)",
    "back": "facing away from the viewer (back view)", "left": "facing left (side view, profile)",
    "front_right": "facing front-right (three-quarter view)", "back_right": "facing back-right (three-quarter view from behind)",
    "back_left": "facing back-left (three-quarter view from behind)", "front_left": "facing front-left (three-quarter view)",
}
MIRROR = {"left": "right", "back_left": "back_right", "front_left": "front_right"}

POSES: dict[str, list[str]] = {
    "walk": ["walking, contact pose, left foot forward, right arm forward",
             "walking, down pose, knees bent, body slightly lower",
             "walking, passing pose, legs together, one foot lifted",
             "walking, up pose, body slightly raised, pushing off",
             "walking, contact pose, right foot forward, left arm forward",
             "walking, down pose, knees bent, body slightly lower, opposite leg",
             "walking, passing pose, legs together, other foot lifted",
             "walking, up pose, body slightly raised, opposite leg pushing off"],
    "run": ["running, contact pose, long stride, leaning forward", "running, airborne, both feet off the ground",
            "running, contact pose, opposite foot forward, leaning forward", "running, airborne, tucked legs"],
    "idle": ["standing idle, relaxed", "standing idle, chest slightly raised", "standing idle, relaxed, head slightly tilted",
             "standing idle, chest slightly lowered"],
    "attack": ["attack, winding up, weapon pulled back", "attack, swinging, weapon mid-air with motion",
               "attack, strike at full extension", "attack, recovering, returning to stance"],
    "hit": ["flinching from a hit, body leaning back", "recoiling, eyes closed, knocked back", "recovering balance"],
    "die": ["staggering, falling backward", "falling, body tilted", "lying on the ground, defeated"],
    "explode": ["exploding, bursting into pieces, flash", "exploding, debris flying outward, smoke", "debris and smoke fading"],
}
LOOPING = {"idle", "walk", "run", "bob", "bounce", "breathe", "shake", "flash"}
DEFAULT_PROCEDURAL = {"idle": "breathe"}


class SpriteRecipeError(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


Run = Callable[[JobRequest], Awaitable[dict[str, Any]]]


def _brief(subject: str) -> dict[str, Any]:
    return {"role": SPRITE_BRIEF_ROLE, "subject": subject[:500], "aspect_intent": "square"}


def generate_request(prompt: str, seed: int, side: int, subject: str = "character") -> JobRequest:
    text = f"{style_for(subject)}. {prompt}"
    return JobRequest(operation="image.generate", intent=text[:8000], constraints={
        "width": side, "height": side, "seed": seed, "asset_brief": _brief(prompt)})


def edit_request(base_asset_id: str, pose: str, seed: int, side: int, extra: str = "",
                 subject: str = "character") -> JobRequest:
    text = f"{style_for(subject)}. {keep_for(subject)} Pose: {pose}. {extra}".strip()
    return JobRequest(operation="image.edit", intent=text[:8000], inputs=[AssetInput(asset_id=base_asset_id)],
                      constraints={"edit_mode": "reference", "seed": seed, "width": side, "height": side,
                                   "asset_brief": _brief(pose)})


async def _asset_of(run: Run, request: JobRequest) -> str:
    terminal = await run(request)
    if terminal.get("status") != "succeeded" or not terminal.get("asset_ids"):
        code = (terminal.get("error") or {}).get("code", "media_job_failed")
        raise SpriteRecipeError(str(code), f"生成 job が成功しなかった（{code}）")
    return str(terminal["asset_ids"][0])


def _open(store: Any, asset_id: str) -> Image.Image:
    with Image.open(store.asset_path(asset_id)) as opened:
        opened.load()
        return opened.convert("RGBA")


def _publish(store: Any, built: Any, *, name: str, parents: list[str], operation: str, intent: str,
             parameters: dict[str, Any], seed: int, extra: dict[str, Any],
             tag: dict[str, Any] | None = None, job_id: str | None = None) -> dict[str, Any]:
    request = JobRequest(operation="asset.pack", intent=intent,
                         inputs=[AssetInput(asset_id=a) for a in parents[:32]], constraints={"sprite_recipe": operation})
    result = publish(store, built, request=request, parent_asset_ids=parents, operation=operation,
                     intent=intent, parameters={**parameters, **(tag or {})}, seed=seed,
                     extra_postprocessing=["sprite.recipe"], model_id="media-forge/sprite-recipe",
                     job_id=job_id, finish_job=job_id is None)
    return {**result, **extra}


def _register_png(store: Any, image: Image.Image, *, filename: str, parents: list[str], operation: str,
                  intent: str, parameters: dict[str, Any], postprocessing: list[str], seed: int) -> str:
    """決定論の中間物（マスク・戻し済みの画）を 1 枚の PNG asset として登録する。系譜は parents で残す。"""
    import tempfile
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()
    request = JobRequest(operation="asset.pack", intent=intent[:2000],
                         inputs=[AssetInput(asset_id=a) for a in parents[:32]], constraints={"sprite_recipe": operation})
    job_id = store.create_job(request, initial_status=JobStatus.RUNNING, initial_phase="sprite").id
    asset_id = f"asset_{uuid.uuid4().hex}"
    digest = hashlib.sha256(data).hexdigest()
    now = utc_now()
    try:
        with tempfile.TemporaryDirectory(prefix="mf-variant-") as scratch:
            path = Path(scratch) / filename
            path.write_bytes(data)
            prov = Provenance(
                id=f"prov_{uuid.uuid4().hex}", asset_id=asset_id, parent_asset_ids=parents, operation=operation,
                intent=intent[:2000], model_id="media-forge/sprite-variant", model_version=__version__,
                weights_hash="sha256:" + "0" * 64, license="derived-from-parent-assets",
                runtime_adapter="deterministic.pillow-sprite", runtime_version=Image.__version__,
                tool_versions={"media-forge": __version__}, seed=seed, parameters=parameters,
                reference_asset_hashes={a: store.get_asset(a).sha256 for a in parents},
                postprocessing=postprocessing, validation=[], warnings=[], output_sha256=digest, created_at=now)
            store.register_asset(Asset(
                id=asset_id, job_id=job_id, parent_asset_ids=parents, mime_type="image/png", width=image.width,
                height=image.height, size_bytes=len(data), sha256=digest, suggested_filename=filename,
                provenance_id=prov.id, created_at=now), prov, path)
        store.update_job(job_id, status=JobStatus.SUCCEEDED, progress=1, asset_ids=[asset_id])
    except Exception as exc:
        store.update_job(job_id, status=JobStatus.FAILED, progress=1,
                         error=ErrorDetail(code="sprite_publish_failed", message=str(exc)[:300]))
        raise
    return asset_id


# 文での検出。(画像のパス, 指す部分の文, しきい値) → sam3-server の detections。重い・同期なので to_thread で呼ぶ。
Segment = Callable[[str, str, float], list[dict[str, Any]]]


def variant_request(base_asset_id: str, mask_asset_id: str, instruction: str, region: str, seed: int,
                    subject: str = "character") -> JobRequest:
    text = (f"{style_for(subject)}. {keep_for(subject)} Redraw only the masked region ({region}) as follows: {instruction}. "
            "Leave everything outside the mask exactly as in the reference.")
    return JobRequest(operation="image.edit", intent=text[:8000], inputs=[AssetInput(asset_id=base_asset_id)],
                      # klein の経路は image.inpaint（strict_edit＋マスク。白い所だけ描く）。masked_edit は
                      # FLUX.2-dev（非商用 GGUF）だけが持つ capability で、klein の本番では 422 capability_unavailable になる
                      # （2026-12-08 実機）。マスクの外は restore_outside でも元へ戻すので、どちらでも結果は同じ。
                      constraints={"edit_mode": "inpaint", "strict_edit": True, "editable_mask_asset_id": mask_asset_id,
                                   "seed": seed, "asset_brief": _brief(instruction)})


async def run_variant(store: Any, run: Run, value: SpriteGenerateRequest, segment: Segment) -> dict[str, Any]:
    """差分の版: region_prompt → SAM のマスク → masked_edit → マスク外を元へ戻す → 後処理。"""
    from .sprite_outputs import postprocess_assets
    base_id = value.base_asset_id or ""
    base = _open(store, base_id).convert("RGBA")
    detections = await asyncio.to_thread(segment, str(store.asset_path(base_id)), value.region_prompt or "",
                                         value.region_threshold)
    mask = build_mask(detections, base.size, grow=value.mask_grow)
    params = {"region_prompt": value.region_prompt, "mask_grow": value.mask_grow,
              "region_threshold": value.region_threshold, "instances": len(detections)}
    # 登録するマスクは RGBA（strict の編集は 8bit RGBA だけ受ける。白＝描く所、alpha は全面 255）。
    mask_rgba = Image.merge("RGBA", (mask, mask, mask, Image.new("L", mask.size, 255)))
    mask_id = _register_png(store, mask_rgba, filename=f"{value.name}-mask.png", parents=[base_id],
                            operation="sprite.variant_mask", intent=f"Variant mask: {value.region_prompt}",
                            parameters=params, postprocessing=["sam3.text_detect", "mask.union", "mask.grow"], seed=value.seed)
    edited_id = await _asset_of(run, variant_request(base_id, mask_id, value.prompt, value.region_prompt or "", value.seed,
                                                      value.subject))
    restored = restore_outside(base, _open(store, edited_id), mask)
    restored_id = _register_png(store, restored, filename=f"{value.name}-variant.png", parents=[base_id, mask_id, edited_id],
                                operation="sprite.variant", intent=f"Sprite variant: {value.prompt[:200]}",
                                parameters=params, postprocessing=["image.masked_edit", "mask.restore_outside"], seed=value.seed)
    outputs = value.outputs or ["png"]
    result = await asyncio.to_thread(postprocess_assets, store, [restored_id], name=value.name, sprite=value.sprite,
                                     animation=AnimationSettings(), outputs=outputs)
    return {**result, "source_asset_id": restored_id, "mask_asset_id": mask_id, "edited_asset_id": edited_id,
            "warnings": []}


async def run_generate(store: Any, run: Run, value: SpriteGenerateRequest, *, enhanced: str | None = None,
                       warnings: list[str] | None = None, tag: dict[str, Any] | None = None,
                       job_id: str | None = None) -> dict[str, Any]:
    if value.kind == "variant":
        raise SpriteRecipeError("invalid_sprite_request", "kind=variant は run_variant で扱う")
    prompt = enhanced or value.prompt
    if value.base_asset_id:
        base = value.base_asset_id
        if value.kind == "sprite":
            raise SpriteRecipeError("invalid_sprite_request", "kind=sprite に base_asset_id は不要")
    else:
        base = await _asset_of(run, generate_request(prompt, value.seed, value.generation_size, value.subject))
        clash = style_conflicts(prompt)
        if clash:
            warnings = [*(warnings or []), "style_conflict:" + ",".join(clash)]
    outputs = value.outputs or (["png"] if value.kind == "sprite" else ["sheet", "gif"])
    sprite_settings = value.sprite
    if value.kind == "sprite":
        from .sprite_outputs import postprocess_assets
        result = postprocess_assets(store, [base], name=value.name, sprite=sprite_settings,
                                    animation=AnimationSettings(), outputs=outputs)
        return {**result, "source_asset_id": base, "warnings": warnings or []}
    order = ["front", "right", "back", "left"] if value.directions == 4 else [
        "front", "front_right", "right", "back_right", "back", "back_left", "left", "front_left"]
    sources: dict[str, Image.Image] = {"front": _open(store, base)}
    parents = [base]
    for direction in order[1:]:
        if value.mirror_left and direction in MIRROR:
            continue
        asset = await _asset_of(run, edit_request(base, DIRECTION_TEXT[direction], value.seed, value.generation_size))
        sources[direction] = _open(store, asset)
        parents.append(asset)
    for direction in order:
        if direction not in sources:
            sources[direction] = ImageOps.mirror(sources[MIRROR[direction]])
    images = [sources[d] for d in order]
    built = build_outputs(images, name=value.name, sprite=sprite_settings, animation=AnimationSettings(),
                          outputs=outputs, names=[f"{value.name} {d}" for d in order],
                          tags=[ss.Tag(d, i, i) for i, d in enumerate(order)])
    built.report["directions"] = order
    return _publish(store, built, name=value.name, parents=parents, operation="sprite.turnaround",
                    intent=f"Sprite turnaround: {value.prompt[:200]}", seed=value.seed,
                    parameters={"directions": order, "mirror_left": value.mirror_left, "sprite": value.sprite.model_dump(mode="json")},
                    extra={"source_asset_id": base, "directions": order, "warnings": warnings or []},
                    tag=tag, job_id=job_id)


async def run_animate(store: Any, run: Run, value: SpriteAnimateRequest, *, tag: dict[str, Any] | None = None,
                      job_id: str | None = None) -> dict[str, Any]:
    loop = value.action in LOOPING
    animation = value.animation if "loop" in value.animation.model_fields_set else value.animation.model_copy(
        update={"loop": loop})
    if "tag" not in value.animation.model_fields_set:
        animation = animation.model_copy(update={"tag": value.action})
    motion = value.action if value.action in MOTIONS else (
        DEFAULT_PROCEDURAL.get(value.action) if value.description == "" else None)
    if motion is not None:
        count = value.frames or 4
        # 先に 1 枚を整えて、その整数ドットのずらしだけで動かす（色が増えない）。
        base_image = _open(store, value.base_asset_id)
        single, report = ss.process_frames([base_image], options_of(value.sprite), align="foot")
        frames = motion_frames(single[0], motion, count)
        built = build_outputs(frames, name=value.name, sprite=value.sprite, animation=animation,
                              outputs=value.outputs or ["sheet", "gif"], already_processed=True)
        built.report.update({"motion": motion, "base_report": report})
        return _publish(store, built, name=value.name, parents=[value.base_asset_id], operation="sprite.animate",
                        intent=f"Sprite animate ({motion})", seed=value.seed,
                        parameters={"action": value.action, "motion": motion, "frames": count},
                        extra={"method": "procedural"}, tag=tag, job_id=job_id)
    base_size = store.get_asset(value.base_asset_id)
    if (base_size.width or 0) < 256 or (base_size.height or 0) < 256:
        raise SpriteRecipeError(
            "base_too_small", "基準の画像が小さすぎる。media.sprite.generate が返した source_asset_id（元の大きな画像）を渡す")
    poses = POSES.get(value.action) or [value.description]
    if value.action == "custom":
        poses = list(value.poses) if value.poses else [value.description]
    if value.frames is not None and value.action != "custom" and value.frames < len(poses):
        step = len(poses) / value.frames
        poses = [poses[int(i * step)] for i in range(value.frames)]
    parents = [value.base_asset_id]
    frames_assets = []
    for pose in poses:
        # description は、custom が 1 コマの姿勢そのものとして使うとき以外は全コマへの追記。
        extra = value.description if (value.action != "custom" or value.poses) else ""
        frames_assets.append(await _asset_of(run, edit_request(
            value.base_asset_id, pose, value.seed, value.generation_size, extra, value.subject)))
    parents += frames_assets
    images = [_open(store, a) for a in frames_assets]
    built = build_outputs(images, name=value.name, sprite=value.sprite, animation=animation,
                          outputs=value.outputs or ["sheet", "gif"],
                          variant_base=_open(store, value.base_asset_id) if value.align_to_base else None)
    built.report["poses"] = poses
    # 採用の記録: どの候補をどの条件で採ったか（provenance の parameters.adoption へ）。
    adoption = {"candidates": frames_assets, "seed": value.seed, "poses": poses,
                "gates": [{"validator": c["validator"], "status": c["status"]} for c in built.checks],
                "style_conflicts": style_conflicts(value.description),
                "aligned_to_base": value.align_to_base}
    return _publish(store, built, name=value.name, parents=parents, operation="sprite.animate",
                    intent=f"Sprite animate ({value.action})", seed=value.seed,
                    parameters={"action": value.action, "poses": poses, "sprite": value.sprite.model_dump(mode="json"),
                                "adoption": adoption},
                    extra={"method": "keyframes", "frame_asset_ids": frames_assets}, tag=tag, job_id=job_id)
