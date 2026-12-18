"""core の中で走る段（CPU・決定論・GPU なし）。runner がスレッドから呼ぶ。

proxy   簡易図形の休み姿勢・手本の動画・部位のラベル図を作って登録する。
score   肉付けの候補を採点する（design の job が終わった後）。
pick    選んだ候補の背景を正規化して「参照の絵」として登録する。
frames  動画のコマを取り出し、緑の背景を抜いて、透過のコマの zip を登録する。
sheet   スプライトシート PNG・透過の動画・束ねの zip を登録する。
どの生成物にも provenance と lineage（親の asset）がつく（assets.StageRecorder）。
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops

from ..spritesheet import Tag, build_sheet
from ..store import Store
from . import imaging, media, proxy
from .assets import StageRecorder
from .common import BG, FPS, H, W
from .model import MechFlow, MechFlowRequest, MechFlowStage

MAX_FRAME_ENTRIES = 121
MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_FRAMES_TOTAL_BYTES = 512 * 1024 * 1024
FRAME_NAME = re.compile(r"^frame-\d{4}\.png$")
MIN_COVERAGE = 0.004           # 背景を抜いた後、機体が残っているコマの最低の割合
SHEET_PAD = 8
SHEET_COLUMNS = 8


class StageFailed(RuntimeError):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _rgba_from_labels(labels: Image.Image) -> Image.Image:
    """ラベル（L）を、R=G=B=ラベル番号・A=255 の RGBA にする（asset の PNG は RGBA だけ受ける）。"""
    return Image.merge("RGBA", (labels, labels, labels, Image.new("L", labels.size, 255)))


def _open(store: Store, asset_id: str) -> Image.Image:
    with Image.open(store.asset_path(asset_id)) as opened:
        opened.load()
        return opened.copy()


def _slug(text: str) -> str:
    out = re.sub(r"[^A-Za-z0-9_-]+", "-", text).strip("-")[:40]
    return out or "mech"


# ── proxy ──────────────────────────────────────────────────────────────
def run_proxy(flow: MechFlow, stage: MechFlowStage, value: MechFlowRequest, store: Store) -> None:
    spec = proxy.make_spec(value.system, value.mech_type)
    rig = proxy.rig_of_spec(spec)
    rest, labels, names = proxy.render_proxy(spec, rig, "idle", 0)
    drive = proxy.drive_frames(spec, value.action)
    intent = f"Mech flow proxy: {value.system} {value.mech_type} {value.action}"
    base = {"system": value.system, "mech_type": value.mech_type, "action": value.action}
    with StageRecorder(store, flow.id, "proxy", intent, []) as rec:
        rest_path = rec.path("rest.png")
        rest.convert("RGBA").save(rest_path)
        labels_path = rec.path("labels.png")
        _rgba_from_labels(labels).save(labels_path)
        mp4 = media.encode_mp4(drive, rec.path("drive.mp4"), rec.root, FPS)
        steps = ["proxy.procedural_shapes"]
        a_rest = rec.register(rest_path, mime_type="image/png", filename="mech-rest.png", operation="mech_flow.proxy.rest",
                              parameters={**base, "pose": "idle", "background": list(BG)}, postprocessing=steps, intent=intent)
        a_labels = rec.register(labels_path, mime_type="image/png", filename="mech-labels.png", operation="mech_flow.proxy.labels",
                                parameters={**base, "label_names": names, "encoding": "R=G=B=part number (0=background)"},
                                postprocessing=steps, intent=intent)
        a_drive = rec.register(mp4, mime_type="video/mp4", filename="mech-drive.mp4", operation="mech_flow.proxy.drive",
                               parameters={**base, "frames": len(drive), "fps": FPS}, postprocessing=[*steps, "ffmpeg.h264"], intent=intent)
    flow.outputs.update(rest=a_rest.id, labels=a_labels.id, drive=a_drive.id)
    stage.asset_ids = [a_rest.id, a_drive.id, a_labels.id]
    stage.data.update(weapon_box=proxy.weapon_box(spec), label_names=names, frames=len(drive), fps=FPS, action=value.action)


# ── design の採点 ───────────────────────────────────────────────────────
def score_design(flow: MechFlow, stage: MechFlowStage, store: Store) -> None:
    labels = _open(store, flow.outputs["labels"]).convert("RGBA").getchannel("R")
    box = flow.stage("proxy").data["weapon_box"]
    scores = [imaging.score_candidate(_open(store, asset_id).convert("RGB"), labels, box) for asset_id in stage.asset_ids]
    stage.data["scores"] = scores
    stage.data["best"] = imaging.best_candidate(scores)


# ── pick ───────────────────────────────────────────────────────────────
def run_pick(flow: MechFlow, stage: MechFlowStage, value: MechFlowRequest, store: Store) -> None:
    design = flow.stage("design")
    choice = int(stage.data["choice"])
    source_id = design.asset_ids[choice]
    source = _open(store, source_id).convert("RGB")
    if source.size != (W, H):
        source = source.resize((W, H), Image.LANCZOS)
    keyed = imaging.cutout(source)
    reference = imaging.on_background(keyed).convert("RGBA")   # 背景を #00b140 ちょうどに揃えた参照の絵
    intent = f"Mech flow reference picture: candidate {choice}"
    with StageRecorder(store, flow.id, "pick", intent, [source_id]) as rec:
        path = rec.path("reference.png")
        reference.save(path)
        asset = rec.register(
            path, mime_type="image/png", filename="mech-reference.png", operation="mech_flow.pick.reference",
            parameters={"candidate": choice, "chosen_by": stage.data.get("chosen_by"),
                        "score": (design.data.get("scores") or [{}] * (choice + 1))[choice],
                        "background": list(BG)},
            postprocessing=["chroma.key", "chroma.despill", "background.normalize"], intent=intent)
    flow.outputs["picked"] = asset.id
    stage.asset_ids = [asset.id]


# ── frames ─────────────────────────────────────────────────────────────
def run_frames(flow: MechFlow, stage: MechFlowStage, value: MechFlowRequest, store: Store,
               matting: tuple[Path | None, Path | None] = (None, None)) -> None:
    video_id = flow.outputs["video"]
    intent = f"Mech flow frames: {value.system} {value.mech_type} {value.action}"
    with StageRecorder(store, flow.id, "frames", intent, [video_id]) as rec:
        raw = media.extract_frames(store.asset_path(video_id), rec.root)
        if len(raw) < 2:
            raise StageFailed("frames_too_few", f"video has {len(raw)} frame(s)")
        cut, cutout_report = imaging.cutout_frames(raw, rec.root, runtime_python=matting[0], weights=matting[1])
        coverage = [_coverage(frame) for frame in cut]
        if max(coverage) < MIN_COVERAGE:
            raise StageFailed("frames_empty_after_cutout", "the background cutout removed the whole robot")
        archive = rec.path("frames.zip")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for index, frame in enumerate(cut):
                info = zipfile.ZipInfo(f"frame-{index:04d}.png", (2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                bundle.writestr(info, _png(frame))
        asset = rec.register(
            archive, mime_type="application/zip", filename=f"{_slug(value.name)}-frames.zip", operation="mech_flow.frames",
            parameters={"count": len(cut), "size": list(cut[0].size), "action": value.action,
                        "coverage_min": round(min(coverage), 4), "coverage_max": round(max(coverage), 4),
                        "cutout": cutout_report},
            postprocessing=["ffmpeg.extract_frames", *(["matte.birefnet"] if cutout_report["matte"] else []),
                            *(["chroma.key"] if cutout_report["chroma"] else []), "despill"], intent=intent)
    flow.outputs["frames"] = asset.id
    stage.asset_ids = [asset.id]
    stage.data.update(count=len(cut), size=list(cut[0].size), coverage_min=round(min(coverage), 4),
                      coverage_max=round(max(coverage), 4), cutout=cutout_report)


def _coverage(rgba: Image.Image) -> float:
    histogram = rgba.getchannel("A").histogram()
    return sum(histogram[129:]) / max(1, rgba.width * rgba.height)


# ── sheet ──────────────────────────────────────────────────────────────
def _read_frames(path: Path) -> list[Image.Image]:
    """frames の zip を安全に読む（件数・名前・大きさを縛る。zip slip は名前の形で断つ）。"""
    frames: list[Image.Image] = []
    with zipfile.ZipFile(path) as bundle:
        infos = bundle.infolist()
        if not 2 <= len(infos) <= MAX_FRAME_ENTRIES:
            raise StageFailed("frames_archive_invalid", f"{len(infos)} entries")
        if sum(i.file_size for i in infos) > MAX_FRAMES_TOTAL_BYTES or any(i.file_size > MAX_FRAME_BYTES for i in infos):
            raise StageFailed("frames_archive_invalid", "entries are too large")
        for info in sorted(infos, key=lambda i: i.filename):
            if not FRAME_NAME.match(info.filename):
                raise StageFailed("frames_archive_invalid", "unexpected entry name")
            with Image.open(io.BytesIO(bundle.read(info))) as opened:
                opened.load()
                frames.append(opened.convert("RGBA"))
    if len({f.size for f in frames}) != 1:
        raise StageFailed("frames_archive_invalid", "frame sizes differ")
    return frames


def _crop_to_robot(frames: list[Image.Image]) -> list[Image.Image]:
    """全コマの機体を含む最小の箱（余白つき）へ揃えて切る。コマ間の位置関係は保つ。"""
    box = None
    for frame in frames:
        found = frame.getchannel("A").point([0] * 129 + [255] * 127).getbbox()
        if found is not None:
            box = found if box is None else (min(box[0], found[0]), min(box[1], found[1]), max(box[2], found[2]), max(box[3], found[3]))
    if box is None:
        raise StageFailed("frames_empty_after_cutout", "no robot pixels in any frame")
    w, h = frames[0].size
    box = (max(0, box[0] - SHEET_PAD), max(0, box[1] - SHEET_PAD), min(w, box[2] + SHEET_PAD), min(h, box[3] + SHEET_PAD))
    return [f.crop(box) for f in frames]


def run_sheet(flow: MechFlow, stage: MechFlowStage, value: MechFlowRequest, store: Store) -> None:
    frames_id = flow.outputs["frames"]
    frames = _crop_to_robot(_read_frames(store.asset_path(frames_id)))
    cw, ch = frames[0].size
    slug = _slug(value.name)
    duration = round(1000 / FPS)
    sheet, aseprite = build_sheet(
        frames, columns=SHEET_COLUMNS, durations_ms=duration, names=[f"{value.action} {i}" for i in range(len(frames))],
        tags=[Tag(value.action, 0, len(frames) - 1)], pivot={"x": cw / 2, "y": ch - SHEET_PAD}, image_name=f"{slug}-sheet.png")
    intent = f"Mech flow sheet: {value.system} {value.mech_type} {value.action}"
    with StageRecorder(store, flow.id, "sheet", intent, [frames_id]) as rec:
        sheet_path = rec.path(f"{slug}-sheet.png")
        sheet.save(sheet_path)
        json_path = rec.path(f"{slug}-sheet.json")
        json_path.write_text(json.dumps(aseprite, ensure_ascii=False, indent=1), encoding="utf-8")
        apng_path = media.encode_apng(frames, rec.path(f"{slug}.apng"), FPS)
        members: dict[str, Path] = {sheet_path.name: sheet_path, json_path.name: json_path, apng_path.name: apng_path}
        params = {"count": len(frames), "cell": [cw, ch], "columns": SHEET_COLUMNS, "fps": FPS, "action": value.action}
        a_sheet = rec.register(
            sheet_path, mime_type="image/png", filename=sheet_path.name, operation="mech_flow.sheet",
            parameters={**params, "aseprite": aseprite}, postprocessing=["crop.union_bbox", "sheet.grid"], intent=intent)
        transparent, kind = None, "apng"
        if media.has_vp9_alpha():
            webm_path = media.encode_webm_alpha(frames, rec.path(f"{slug}.webm"), rec.root, FPS)
            members[webm_path.name] = webm_path
            transparent = rec.register(
                webm_path, mime_type="video/webm", filename=webm_path.name, operation="mech_flow.transparent_video",
                parameters=params, postprocessing=["crop.union_bbox", "ffmpeg.vp9_alpha"], intent=intent)
            kind = "webm"
        else:
            transparent = rec.register(
                apng_path, mime_type="image/png", filename=apng_path.name, operation="mech_flow.transparent_video",
                parameters=params, postprocessing=["crop.union_bbox", "png.apng"], intent=intent)
        bundle_path = rec.path(f"{slug}-bundle.zip")
        with zipfile.ZipFile(bundle_path, "w", zipfile.ZIP_DEFLATED) as bundle:
            for member, source in sorted(members.items()):
                info = zipfile.ZipInfo(member, (2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                bundle.writestr(info, source.read_bytes())
        a_bundle = rec.register(
            bundle_path, mime_type="application/zip", filename=bundle_path.name, operation="asset.pack",
            parameters={**params, "files": sorted(members)}, postprocessing=["zip.reproducible"], intent=intent,
            parents=[a_sheet.id, transparent.id])
    flow.outputs.update(sheet=a_sheet.id, transparent=transparent.id, bundle=a_bundle.id)
    stage.asset_ids = [a_sheet.id, transparent.id, a_bundle.id]
    stage.data.update(count=len(frames), cell=[cw, ch], transparent_kind=kind)
