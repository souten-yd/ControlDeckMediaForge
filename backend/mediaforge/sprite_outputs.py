"""スプライトの出力を作り、asset として登録する（postprocess・generate・animate・vfx 共通の 1 つの出口）。

VFX など、コマ（RGBA の PIL.Image の並び）を作る側は `build_outputs` → `publish` へ渡す。
別の asset 基盤・書き出しは作らない。
"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from typing import Any

from PIL import Image, __version__ as PILLOW_VERSION

from . import __version__
from . import pixelart as pa
from . import spritesheet as ss
from .domain import Asset, AssetInput, ErrorDetail, JobRequest, JobStatus, Provenance
from .paths import contained
from .sprite_requests import AnimationSettings, SpriteSettings
from .store import utc_now
from .validators import validate_png


def options_of(settings: SpriteSettings) -> pa.SpriteOptions:
    return pa.SpriteOptions(
        size=settings.size, canvas_height=settings.canvas_height, margin=settings.margin,
        grid_pitch=settings.grid_pitch, palette=settings.palette, colors=settings.colors,
        dither=settings.dither, outline=settings.outline, anchor=settings.anchor,
        resample=settings.resample, remove_background=settings.remove_background,
    )


@dataclass
class BuiltOutputs:
    primary: bytes                       # 主の PNG（静止=スプライト、アニメ=シート）
    primary_name: str
    extras: dict[str, bytes]             # zip へ束ねる（名前 → 中身）
    report: dict[str, Any]
    checks: list[dict[str, Any]]
    aseprite: dict[str, Any] | None


def build_outputs(
    images: list[Image.Image], *, name: str, sprite: SpriteSettings, animation: AnimationSettings,
    outputs: list[str], names: list[str] | None = None, already_processed: bool = False,
    durations_ms: list[int] | None = None, tags: list[ss.Tag] | None = None,
    variant_base: Image.Image | None = None, align_variants: bool = True,
) -> BuiltOutputs:
    """画像（1 枚＝静止、複数＝コマ）を整えて、要求された形式をすべて作る（CPU・決定論）。"""
    if already_processed:
        if len({f.size for f in images}) != 1:
            raise pa.PixelArtError("frame_size_mismatch", "コマの大きさが揃っていない")

        def anchor_of(frame: Image.Image) -> dict[str, float]:
            try:
                x, y = pa.foot_anchor(frame)
            except pa.PixelArtError:  # 全面が透明のコマ（VFX の最初・最後など）
                x, y = frame.width / 2.0, frame.height - 1
            return {"x": x, "y": float(y)}

        frames, report = images, {"canvas": list(images[0].size), "frame_count": len(images),
                                  "anchors": [anchor_of(f) for f in images], "warnings": []}
    else:
        if variant_base is not None:
            # 基準も一緒に整える（縮尺・パレット・置き場を共有する）。基準は出力のコマには入れない。
            joined, report = ss.process_frames([variant_base, *images], options_of(sprite), align=animation.align)
            variant_base, frames = joined[0], joined[1:]
            report["frame_count"] = len(frames)
            report["anchors"] = report["anchors"][1:]
        else:
            frames, report = ss.process_frames(images, options_of(sprite), align=animation.align)
    variant_notes: list[dict[str, Any]] = []
    if variant_base is not None:
        # 差分の版は基準と同じ場所・大きさでなければ重ねて差し替えられない。ずれは整数画素で
        # 合わせ直し（拡縮はしない）、それでも 1px 以内に収まらなければ検査が不合格にする。
        if align_variants and variant_base.size == frames[0].size:
            moved = [ss.align_variant(variant_base, f) for f in frames]
            frames = [m[0] for m in moved]
            variant_notes = [{"frame": i, "shifted_px": list(m[1])} for i, m in enumerate(moved) if m[1] != (0, 0)]
            report["variant_alignment_shifts"] = variant_notes
            if variant_notes:
                report.setdefault("warnings", []).append("variant_realigned")
    single = len(frames) == 1
    extras: dict[str, bytes] = {}
    aseprite: dict[str, Any] | None = None
    duration: int | list[int] = durations_ms or int(round(1000 / animation.fps))
    if isinstance(duration, list) and len(duration) != len(frames):
        raise pa.PixelArtError("duration_count_mismatch", "durations の数がコマ数と違う")
    checks: list[dict[str, Any]] = []
    buffer = io.BytesIO()
    if single:
        frames[0].save(buffer, format="PNG")
    else:
        sheet, aseprite = ss.build_sheet(
            frames, columns=animation.columns, names=names or [f"{name} {i}" for i in range(len(frames))],
            durations_ms=duration, tags=tags or [ss.Tag(animation.tag, 0, len(frames) - 1, animation.direction)],
            pivot=report["anchors"][0], image_name=f"{name}.png",
        )
        sheet.save(buffer, format="PNG")
        checks = ss.inspect_frames(frames, loop=animation.loop)
        if "sheet" in outputs:
            extras[f"{name}.json"] = json.dumps(aseprite, indent=2, ensure_ascii=False).encode("utf-8")
        if "gif" in outputs:
            extras[f"{name}.gif"] = ss.render_gif(frames, duration)
        if "apng" in outputs:
            extras[f"{name}.apng"] = ss.render_apng(frames, duration)
    if single:
        checks = ss.inspect_frames(frames, loop=animation.loop)
    if variant_base is not None:
        checks = [*checks, *ss.inspect_variants(variant_base, frames)]
    if "clipped_pixels" in report:
        # 置いた結果が canvas からはみ出して切れた画素。見た目では気づけないので検査に出す。
        clipped = int(report["clipped_pixels"])
        checks = [*checks, {"validator": "sprite.clipped", "status": "warning" if clipped else "passed",
                            "clipped_pixels": clipped}]
    if "rgb565" in outputs:
        metas = []
        for index, frame in enumerate(frames):
            raw, meta = ss.render_rgb565(frame)
            member = f"{name}.rgb565" if single else f"{name}_{index:03d}.rgb565"
            extras[member] = raw
            metas.append((member, meta))
        document = {**metas[0][1], "file": metas[0][0]} if single else {
            **metas[0][1], "frame_count": len(frames), "files": [m for m, _ in metas],
            "frame_duration_ms": duration,
        }
        if not single:
            document.pop("bytes", None)
        extras[f"{name}.rgb565.json"] = json.dumps(document, indent=2).encode("utf-8")
    return BuiltOutputs(buffer.getvalue(), f"{name}.png", extras, report, checks, aseprite)


def publish(
    store: Any, built: BuiltOutputs, *, request: JobRequest, parent_asset_ids: list[str],
    operation: str, intent: str, parameters: dict[str, Any],
    job_id: str | None = None, seed: int = 0, extra_postprocessing: list[str] | None = None,
    model_id: str = "media-forge/sprite-postprocess",
    finish_job: bool = True,
) -> dict[str, Any]:
    """出力を asset（主の PNG ＋ 束ねた zip）として登録する。job を渡さなければ作る。

    `finish_job=False` は、渡した job が複数の出力をまとめる親（画面の「候補作り」など）のとき。
    終わりの印は親が付ける。"""
    if job_id is None:
        job_id = store.create_job(request, initial_status=JobStatus.RUNNING, initial_phase="sprite").id
    root = contained(store.work_dir, store.work_dir / f"{job_id}-sprite")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        png_path = contained(root, root / built.primary_name)
        png_path.write_bytes(built.primary)
        width, height, validation = validate_png(png_path)
        validation = [*validation, *built.checks]
        hashes = {a: store.get_asset(a).sha256 for a in parent_asset_ids}
        now = utc_now()
        files: list[dict[str, Any]] = [{"name": built.primary_name, "kind": "png"}]

        def provenance(asset_id: str, parents: list[str], digest: str, post: list[str],
                       extra: dict[str, Any]) -> Provenance:
            return Provenance(
                id=f"prov_{uuid.uuid4().hex}", asset_id=asset_id, parent_asset_ids=parents,
                operation=operation, intent=intent, model_id=model_id, model_version=__version__,
                weights_hash="sha256:" + "0" * 64, license="derived-from-parent-assets",
                runtime_adapter="deterministic.pillow-sprite", runtime_version=PILLOW_VERSION,
                tool_versions={"media-forge": __version__, "sprite.pixelart": "1", "validator.png": "1.0.0"},
                seed=seed, parameters={**parameters, **extra}, reference_asset_hashes=hashes,
                postprocessing=[*(extra_postprocessing or []), *post], validation=validation,
                warnings=list(built.report.get("warnings", [])), output_sha256=digest, created_at=now,
            )

        asset_id = f"asset_{uuid.uuid4().hex}"
        digest = hashlib.sha256(built.primary).hexdigest()
        extra: dict[str, Any] = {"report": built.report}
        if built.aseprite is not None:
            extra["aseprite"] = built.aseprite
        prov = provenance(asset_id, parent_asset_ids, digest,
                          ["sprite.grid_snap", "sprite.fit", "sprite.palette", "sprite.place", "png.normalize"], extra)
        store.register_asset(Asset(
            id=asset_id, job_id=job_id, parent_asset_ids=parent_asset_ids, mime_type="image/png",
            width=width, height=height, size_bytes=len(built.primary), sha256=digest,
            suggested_filename=built.primary_name, provenance_id=prov.id, created_at=now,
        ), prov, png_path)
        asset_ids = [asset_id]
        if built.extras:
            zip_path = contained(root, root / "bundle.zip")
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as bundle:
                for member, data in built.extras.items():
                    bundle.writestr(zipfile.ZipInfo(member, (2026, 1, 1, 0, 0, 0)), data)
                    files.append({"name": member, "kind": member.rsplit(".", 1)[-1]})
            zdigest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            zid = f"asset_{uuid.uuid4().hex}"
            zprov = provenance(zid, [asset_id], zdigest, ["sprite.bundle"], {"files": [f["name"] for f in files[1:]]})
            store.register_asset(Asset(
                id=zid, job_id=job_id, parent_asset_ids=[asset_id], mime_type="application/zip",
                size_bytes=zip_path.stat().st_size, sha256=zdigest,
                suggested_filename=f"{built.primary_name.rsplit('.', 1)[0]}-bundle.zip",
                provenance_id=zprov.id, created_at=now,
            ), zprov, zip_path)
            asset_ids.append(zid)
        if finish_job:
            store.update_job(job_id, status=JobStatus.SUCCEEDED, progress=1, asset_ids=asset_ids)
        return {
            "job_id": job_id, "status": "succeeded", "asset_ids": asset_ids, "files": files,
            "report": built.report,
            "checks": [{"validator": c["validator"], "status": c["status"]} for c in built.checks],
        }
    except Exception as exc:
        if finish_job:
            store.update_job(job_id, status=JobStatus.FAILED, progress=1,
                             error=ErrorDetail(code="sprite_publish_failed", message=str(exc)[:300]))
        raise
    finally:
        shutil.rmtree(root, ignore_errors=True)


def postprocess_assets(store: Any, asset_ids: list[str], *, name: str, sprite: SpriteSettings,
                       animation: AnimationSettings, outputs: list[str]) -> dict[str, Any]:
    """既存の画像 asset を整えて登録する（同期・CPU。呼び出し側は to_thread で呼ぶ）。"""
    images = []
    for asset_id in asset_ids:
        try:
            asset = store.get_asset(asset_id)
            path = store.asset_path(asset_id)
        except KeyError as exc:
            raise pa.PixelArtError("asset_not_found", asset_id) from exc
        if not asset.mime_type.startswith("image/"):
            raise pa.PixelArtError("invalid_sprite_request", f"{asset_id} は画像ではない")
        with Image.open(path) as opened:
            opened.load()
            images.append(opened.convert("RGBA"))
    built = build_outputs(images, name=name, sprite=sprite, animation=animation, outputs=outputs)
    request = JobRequest(
        operation="asset.pack", intent=f"Sprite postprocess: {name}",
        inputs=[AssetInput(asset_id=a) for a in asset_ids],
        constraints={"sprite": sprite.model_dump(mode="json"), "animation": animation.model_dump(mode="json")},
    )
    return publish(
        store, built, request=request, parent_asset_ids=asset_ids, operation="sprite.postprocess",
        intent=request.intent,
        parameters={"sprite": sprite.model_dump(mode="json"), "animation": animation.model_dump(mode="json"),
                    "outputs": outputs},
    )


def render_vfx_assets(store: Any, request: Any) -> dict[str, Any]:
    """手続き型 VFX（Pixelbolt）を描き、同じ出力段で asset にする（同期・CPU・GPU/lease なし）。"""
    import tempfile
    from pathlib import Path

    from . import vfx

    if request.list_only:
        return {"presets": vfx.list_presets(request.find)}
    with tempfile.TemporaryDirectory(prefix="mf-vfx-out-") as tmp:
        result = vfx.render_vfx(
            out_dir=Path(tmp) / "out", preset=request.preset, source=request.source,
            size=tuple(request.size) if request.size else None, frames=request.frames, gif=False)
        images, durations = vfx.load_frames(result)
        atlas_names = list(json.loads(result.atlas.read_text(encoding="utf-8"))["frames"]) if request.is_autotile else None
        # 配る物は一時フォルダが消える前に読む（試験マップ・マスク表・.tsx・.tres・タイルのシート）
        tile_files = {member: path.read_bytes() for member, path in result.autotile_files.items()}
    if request.ramp:
        images = vfx.apply_ramp(images, request.ramp)
    sprite = request.sprite or SpriteSettings()
    outputs = request.effective_outputs(len(images))
    if request.sprite is None:
        # 指定が無ければ Pixelbolt の絵をそのまま渡す（縮めない・色を変えない）。
        built = build_outputs(images, name=request.name, sprite=sprite, animation=request.animation,
                              outputs=outputs, already_processed=True, durations_ms=durations, names=atlas_names)
    else:
        # 指定があれば共通の整形（パレット固定・大きさ）を通す。VFX の絵は格子の検出を要さない。
        shaped = sprite.model_copy(update={"grid_pitch": 0.0 if sprite.grid_pitch is None else sprite.grid_pitch})
        built = build_outputs(images, name=request.name, sprite=shaped, animation=request.animation,
                              outputs=outputs, durations_ms=durations)
    built.extras.update(tile_files)  # autotile のとき: zip の autotile/ に入る
    if tile_files:
        built.report["autotile"] = {"files": sorted(tile_files)}
    built.report["vfx"] = {"preset": request.preset, "name": result.name, "size": [result.width, result.height],
                           "frames": result.frames, "pixelbolt_warnings": result.warnings,
                           "pixelbolt_check": result.check}
    job_request = JobRequest(
        operation="image.generate", intent=f"Sprite VFX: {request.preset or 'custom'}",
        inputs=[], constraints={"sprite_vfx": {"preset": request.preset, "size": request.size,
                                               "frames": request.frames}},
    )
    return publish(
        store, built, request=job_request, parent_asset_ids=[], operation="sprite.vfx",
        intent=job_request.intent, model_id="media-forge/pixelbolt",
        parameters={"preset": request.preset, "source": request.source, "size": request.size,
                    "frames": request.frames, "outputs": outputs, "ramp": request.ramp},
        extra_postprocessing=["vfx.pixelbolt", *(["vfx.ramp"] if request.ramp else []),
                              *(["vfx.autotile"] if tile_files else [])],
    )


def _model_sheet_json(atlas: dict[str, Any], *, image_name: str) -> dict[str, Any]:
    """SpriteKiln の JSON（frames が辞書）を、既存の出力と同じ配列形の Aseprite JSON へ写す。

    足元の pivot は meta.slices[name=anchor] に（既存の anchor と同じ意味。整数に丸める）。
    SpriteKiln 固有（方向・イベント・ソケット・法線・発光の名前・時間）は `spritekiln` ブロックにそのまま残す。
    """
    table = atlas["frames"]
    entries = [{"filename": name, **body} for name, body in table.items()]
    meta = dict(atlas["meta"])
    meta.update({"app": f"{meta.get('app', 'spritekiln')} {meta.get('version', '')}".strip(), "image": image_name,
                 "version": str(meta.get("version", "1.0"))})
    extension = atlas.get("spritekiln") or {}
    pivot = extension.get("pivot")
    size = extension.get("frame_size")
    meta["slices"] = []
    if isinstance(pivot, dict) and isinstance(size, int):
        meta["slices"].append({
            "name": "anchor", "color": "#0000ffff",
            "keys": [{"frame": 0, "bounds": {"x": 0, "y": 0, "w": size, "h": size},
                      "pivot": {"x": int(round(pivot["x"])), "y": int(round(pivot["y"]))}}],
        })
    return {"frames": entries, "meta": meta, "spritekiln": extension}


def _model_strips(atlas_image: Image.Image, atlas: dict[str, Any]) -> list[tuple[str, list[Image.Image], list[int]]]:
    """（タグ名、コマ、時間 ms）。タグは `<動作>_<方向>`。"""
    entries = list(atlas["frames"].values())
    strips = []
    for tag in atlas["meta"].get("frameTags", []):
        chosen = entries[tag["from"]: tag["to"] + 1]
        crops = [atlas_image.crop((e["frame"]["x"], e["frame"]["y"], e["frame"]["x"] + e["frame"]["w"],
                                   e["frame"]["y"] + e["frame"]["h"])) for e in chosen]
        strips.append((tag["name"], crops, [int(e.get("duration") or 100) for e in chosen]))
    return strips


def build_model_outputs(request: Any) -> tuple[BuiltOutputs, list[str], str]:
    """SpriteKiln のモデル（YAML）を描き、出力の束（BuiltOutputs）にする。asset 登録はしない（CLI と共用）。"""
    import tempfile
    from pathlib import Path

    from . import sprite_model

    with tempfile.TemporaryDirectory(prefix="mf-kiln-out-") as tmp:
        result = sprite_model.render(
            request.yaml, Path(tmp) / "out", directions=request.directions, animations=request.animations,
            size=request.size, draft=request.draft)
        out = result["directory"]
        name = request.name or result["name"]
        outputs = request.effective_outputs()
        extras: dict[str, bytes] = {}
        atlas_path = out / f"{result['name']}.png"
        json_path = out / f"{result['name']}.json"
        aseprite: dict[str, Any] | None = None
        report: dict[str, Any] = {"warnings": list(result["warnings"]), "qa": result["qa"],
                                  "renderer_log": result["log"], "draft": result["draft"]}
        if atlas_path.is_file() and json_path.is_file():
            primary = atlas_path.read_bytes()
            primary_name = f"{name}.png"
            atlas = json.loads(json_path.read_text(encoding="utf-8"))
            aseprite = _model_sheet_json(atlas, image_name=primary_name)
            ext = aseprite["spritekiln"]
            if isinstance(ext.get("pivot"), dict):
                report["anchors"] = [{"x": float(ext["pivot"]["x"]), "y": float(ext["pivot"]["y"])}]
            report.update(canvas=[ext.get("frame_size"), ext.get("frame_size")], directions=ext.get("directions"),
                          animations=list((ext.get("animations") or {}).keys()), view=ext.get("view"),
                          frame_count=len(aseprite["frames"]))
            if "sheet" in outputs:
                extras[f"{name}.json"] = json.dumps(aseprite, indent=2, ensure_ascii=False).encode("utf-8")
                for suffix in ("normal", "emissive"):
                    path = out / f"{result['name']}_{suffix}.png"
                    if path.is_file():
                        extras[f"{name}_{suffix}.png"] = path.read_bytes()
                extras["qa.json"] = (out / "qa.json").read_bytes() if (out / "qa.json").is_file() else b"{}"
            if "apng" in outputs or "rgb565" in outputs:
                atlas_image = Image.open(atlas_path).convert("RGBA")
                for tag, crops, durations in _model_strips(atlas_image, atlas):
                    if "apng" in outputs:
                        extras[f"{name}_{tag}.apng"] = ss.render_apng(crops, durations)
                    if "rgb565" in outputs:
                        for index, crop in enumerate(crops):
                            raw, meta = ss.render_rgb565(crop)
                            extras[f"{name}_{tag}_{index:03d}.rgb565"] = raw
                        extras[f"{name}_{tag}.rgb565.json"] = json.dumps(
                            {**meta, "frame_count": len(crops), "frame_duration_ms": durations}, indent=2).encode()
        else:  # draft: 原寸の atlas は無い。コンタクトシートだけ
            sheets = sorted((out / "preview-draft").glob("contact_*.png"))
            if not sheets:
                raise sprite_model.ModelError("render produced no image")
            primary, primary_name = sheets[0].read_bytes(), f"{name}.png"
        if "gif" in outputs:
            for folder in ("preview", "preview-draft"):
                for path in sorted((out / folder).glob("*.gif")) if (out / folder).is_dir() else []:
                    extras[f"{name}_{path.stem}.gif"] = path.read_bytes()
                for path in sorted((out / folder).glob("contact_*.png")) if (out / folder).is_dir() else []:
                    if path.read_bytes() != primary:
                        extras[f"{name}_{path.stem}.png"] = path.read_bytes()
    qa = result["qa"]
    checks = [{"validator": "spritekiln.qa", "status": "failed", "message": str(m)[:300]} for m in qa.get("errors", [])]
    checks += [{"validator": "spritekiln.qa", "status": "warning", "message": str(m)[:300]} for m in qa.get("warnings", [])]
    if not checks:
        checks = [{"validator": "spritekiln.qa", "status": "passed"}]
    return BuiltOutputs(primary, primary_name, extras, report, checks, aseprite), outputs, name


def compare_model_assets(store: Any, request: Any) -> dict[str, Any]:
    """モデルの描画を参照画像と並べた比較シート（PNG）を asset にする。IoU と所見は返事と provenance に残す。"""
    from . import sprite_model

    try:
        asset = store.get_asset(request.reference_asset_id)
        path = store.asset_path(request.reference_asset_id)
    except KeyError as exc:
        raise pa.PixelArtError("asset_not_found", request.reference_asset_id) from exc
    if not asset.mime_type.startswith("image/"):
        raise pa.PixelArtError("invalid_sprite_request", f"{request.reference_asset_id} は画像ではない")
    with Image.open(path) as opened:
        opened.load()
        if max(opened.size) > 4096:
            raise pa.PixelArtError("invalid_sprite_request", "参照画像が大きすぎる（4096px まで）")
        buffer = io.BytesIO()
        opened.convert("RGBA").save(buffer, format="PNG")
    result = sprite_model.compare(
        request.yaml, buffer.getvalue(), direction=request.direction,
        animation=request.animations[0] if request.animations else None, frame=request.frame,
        pitch_correction=request.pitch_correction)
    name = request.name or "model"
    report = {"iou": result["iou"], "direction": request.direction, "pitch_correction": request.pitch_correction,
              "compare": result["report"], "notes": result["text"], "warnings": []}
    built = BuiltOutputs(result["png"], f"{name}_compare_{request.direction}.png", {}, report, [], None)
    job_request = JobRequest(
        operation="image.generate", intent=f"Sprite model compare: {name}", inputs=[],
        constraints={"sprite_model_compare": {"direction": request.direction,
                                              "pitch_correction": request.pitch_correction}},
    )
    reply = publish(
        store, built, request=job_request, parent_asset_ids=[request.reference_asset_id],
        operation="sprite.model.compare", intent=job_request.intent, model_id="media-forge/spritekiln",
        parameters={"yaml": request.yaml, "direction": request.direction, "frame": request.frame,
                    "animations": request.animations, "pitch_correction": request.pitch_correction,
                    "spritekiln_version": sprite_model.EXPECTED_VERSION},
        extra_postprocessing=["model.spritekiln.compare"],
    )
    reply["iou"] = result["iou"]
    reply["notes"] = result["text"]
    return reply


def render_model_assets(store: Any, request: Any) -> dict[str, Any]:
    """SpriteKiln のモデル（YAML）を描き、同じ出力段で asset にする（同期・CPU・GPU/lease なし）。"""
    from . import sprite_model

    built, outputs, name = build_model_outputs(request)
    job_request = JobRequest(
        operation="image.generate", intent=f"Sprite model: {name}", inputs=[],
        constraints={"sprite_model": {"directions": request.directions, "animations": request.animations,
                                      "size": request.size, "draft": request.draft}},
    )
    return publish(
        store, built, request=job_request, parent_asset_ids=[], operation="sprite.model",
        intent=job_request.intent, model_id="media-forge/spritekiln",
        parameters={"yaml": request.yaml, "directions": request.directions, "animations": request.animations,
                    "size": request.size, "draft": request.draft, "outputs": outputs,
                    "spritekiln_version": sprite_model.EXPECTED_VERSION},
        extra_postprocessing=["model.spritekiln"],
    )
