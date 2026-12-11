#!/usr/bin/env python3
"""klein の実出力に、品質の関門（design-game-asset-authoring §8.8）の生の数値をかけ、しきい値が実物に合うかを見る。

`.venv/bin/python scripts/game2d_klein_gates.py <出力の根> [--tag lora]`。GPU は使わない（保存済みの画像を読むだけ）。
JSON（機体ごとの生の数値）を標準出力へ出す。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from mediaforge import pixelart as pa  # noqa: E402
from mediaforge import spritesheet as ss  # noqa: E402
from mediaforge.sprite_recipes import style_conflicts  # noqa: E402


def frames_of(sheet_path: Path, report: dict) -> list[Image.Image]:
    sheet = Image.open(sheet_path).convert("RGBA")
    fw, fh = report["canvas"]
    n = report["frame_count"]
    cols = max(1, sheet.width // fw)
    return [sheet.crop(((i % cols) * fw, (i // cols) * fh, (i % cols) * fw + fw, (i // cols) * fh + fh)) for i in range(n)]


def raw_metrics(frames: list[Image.Image], loop: bool) -> dict:
    opaque = sum(1 for f in frames for p in pa.pixels(f) if p[3] >= pa.ALPHA_THRESHOLD)
    leak = sum(pa.key_leak_pixels(f) for f in frames)
    steps = [ss._differing(frames[i], frames[i + 1]) for i in range(len(frames) - 1)]
    typical = sorted(steps)[len(steps) // 2] if steps else 0
    seam = ss._differing(frames[-1], frames[0]) if len(frames) > 1 else 0
    means = [ss._mean_colour(f) for f in frames]
    overall = tuple(sum(m[i] for m in means) / len(means) for i in range(3))
    import math
    shift = max(math.dist(m, overall) for m in means)
    anchors = [pa.foot_anchor(f) for f in frames]
    boxes = [ss._opaque_box(f) for f in frames]
    return {
        "frames": len(frames), "opaque_px_total": opaque, "leak_px": leak, "leak_ratio": round(leak / max(1, opaque), 5),
        "translucent_px": sum(1 for f in frames for p in pa.pixels(f) if 0 < p[3] < 255),
        "opaque_corner_frames": sum(1 for f in frames if ss._corner_alphas(f) != [0, 0, 0, 0]),
        "colors": len({p[:3] for f in frames for p in pa.pixels(f) if p[3] >= pa.ALPHA_THRESHOLD}),
        "steps": steps, "typical_step": typical, "seam": seam, "seam_limit": typical * 1.5 + 3,
        "seam_ratio": round(seam / max(1, typical), 2), "jump_limit": typical * 3 + 8, "max_step": max(steps) if steps else 0,
        "color_shift": round(shift, 2), "foot_y": [a[1] for a in anchors],
        "bbox_w": [b[2] - b[0] for b in boxes], "bbox_h": [b[3] - b[1] for b in boxes],
        "bbox_centre_x": [round((b[0] + b[2]) / 2, 1) for b in boxes],
        "loop_assumed": loop,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--tag", default="")
    ap.add_argument("--base-url", default="", help="評価用 MediaForge（CPU の後処理だけ使う）。あれば差分の基準を単独で整えて比べる")
    a = ap.parse_args()
    pre = f"{a.tag}_" if a.tag else ""
    out: dict = {}
    for sub in sorted(p for p in Path(a.root).iterdir() if p.is_dir()):
        row: dict = {}
        for stage, loop in (("turnaround", False), ("walk", True), ("attack", False)):
            resp = sub / f"{pre}{stage}.response.json"
            if not resp.exists():
                continue
            r = json.loads(resp.read_text())
            frames = frames_of(sub / f"{pre}{stage}.asset0.png", r["report"])
            m = raw_metrics(frames, loop)
            m["gate_status"] = {c["validator"].split(".")[-1]: c["status"] for c in r["checks"]}
            m["report_scale"] = r["report"].get("scale")
            m["report_grid_pitch"] = r["report"].get("grid_pitch")
            m["elapsed_sec"] = r.get("_elapsed_sec")
            m["vram_peak_mib"] = r.get("_vram_peak_mib")
            src = sub / f"{pre}{stage}.source.png"
            if src.exists():
                g = pa.detect_grid(Image.open(src).convert("RGBA"))
                m["source_grid"] = g.as_dict()
            row[stage] = m
        var = sub / f"{pre}variant.asset0.png"
        base_front = None
        if "turnaround" in row and (sub / f"{pre}turnaround.asset0.png").exists():
            tr = json.loads((sub / f"{pre}turnaround.response.json").read_text())
            base_front = frames_of(sub / f"{pre}turnaround.asset0.png", tr["report"])[0]
        if var.exists() and base_front is not None:
            v = Image.open(var).convert("RGBA")
            row["variant"] = {"inspect": ss.inspect_variants(base_front, [v]),
                              "aligned_shift": ss.align_variant(base_front, v)[1],
                              "offset": ss.variant_offset(base_front, v),
                              "base_bbox": ss._opaque_box(base_front), "variant_bbox": ss._opaque_box(v),
                              "response_checks": json.loads((sub / f"{pre}variant.response.json").read_text()).get("checks")}
        if var.exists() and a.base_url:
            import io
            import urllib.request
            tr = json.loads((sub / f"{pre}turnaround.response.json").read_text())
            vq = json.loads((sub / f"{pre}turnaround.request.json").read_text())
            body = json.dumps({"asset_ids": [tr["source_asset_id"]], "name": "basesolo", "sprite": vq["sprite"], "outputs": ["png"]}).encode()
            rsp = json.load(urllib.request.urlopen(urllib.request.Request(a.base_url + "/api/v1/sprite/postprocess", body, {"Content-Type": "application/json"}), timeout=300))
            solo = Image.open(io.BytesIO(urllib.request.urlopen(f"{a.base_url}/api/v1/assets/{rsp['asset_ids'][0]}/content").read())).convert("RGBA")
            v = Image.open(var).convert("RGBA")
            row["variant"]["vs_solo_base"] = {"inspect": ss.inspect_variants(solo, [v]), "offset": ss.variant_offset(solo, v),
                                              "base_bbox": ss._opaque_box(solo), "variant_bbox": ss._opaque_box(v)}
        req = sub / f"{pre}turnaround.request.json"
        if req.exists():
            row["style_conflicts"] = style_conflicts(json.loads(req.read_text())["prompt"])
        out[sub.name] = row
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1, default=str)


if __name__ == "__main__":
    main()
