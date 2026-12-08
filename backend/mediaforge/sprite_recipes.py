"""スプライトの生成レシピ（pixel_sprite・turnaround・animate_keyframes）。

画像を描く仕事は既存の `image.generate` / `image.edit` の job にそのまま渡す（同じ klein・同じ
lease・同じ provenance）。ここは「何を・どの順で頼むか」と、結果を後処理（pixelart・spritesheet）
へ渡す所だけを持つ。LLM は持たない（補強が要るときは host/ai.py の共有ルート）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from PIL import Image, ImageOps

from . import pixelart as pa
from . import spritesheet as ss
from .domain import AssetInput, JobRequest
from .sprite_motion import MOTIONS, motion_frames
from .sprite_outputs import build_outputs, options_of, publish
from .sprite_requests import AnimationSettings, SpriteAnimateRequest, SpriteGenerateRequest

# 用途。透過は既存の背景除去（matting→cutout）が生成 job の中で行う。試験では "general" へ差し替える。
SPRITE_BRIEF_ROLE = "sprite"

STYLE = ("Pixel art game sprite, flat colors, a limited palette, hard pixel edges, no anti-aliasing, "
         "no gradients, no outline glow, one character centered, full body, plain background")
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


def generate_request(prompt: str, seed: int, side: int) -> JobRequest:
    text = f"{STYLE}. {prompt}"
    return JobRequest(operation="image.generate", intent=text[:8000], constraints={
        "width": side, "height": side, "seed": seed, "asset_brief": _brief(prompt)})


def edit_request(base_asset_id: str, pose: str, seed: int, side: int, extra: str = "") -> JobRequest:
    text = f"{STYLE}. {KEEP} Pose: {pose}. {extra}".strip()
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


async def run_generate(store: Any, run: Run, value: SpriteGenerateRequest, *, enhanced: str | None = None,
                       warnings: list[str] | None = None, tag: dict[str, Any] | None = None,
                       job_id: str | None = None) -> dict[str, Any]:
    prompt = enhanced or value.prompt
    if value.base_asset_id:
        base = value.base_asset_id
        if value.kind == "sprite":
            raise SpriteRecipeError("invalid_sprite_request", "kind=sprite に base_asset_id は不要")
    else:
        base = await _asset_of(run, generate_request(prompt, value.seed, value.generation_size))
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
        poses = [value.description]
    if value.frames is not None and value.action != "custom" and value.frames < len(poses):
        step = len(poses) / value.frames
        poses = [poses[int(i * step)] for i in range(value.frames)]
    parents = [value.base_asset_id]
    frames_assets = []
    for pose in poses:
        extra = value.description if value.action != "custom" else ""
        frames_assets.append(await _asset_of(run, edit_request(
            value.base_asset_id, pose, value.seed, value.generation_size, extra)))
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
