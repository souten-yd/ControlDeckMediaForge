#!/usr/bin/env python3
"""ChaosHead 機体の試作を klein（media.sprite.*）で作る評価ドライバ。

GPU を使うので、必ず `flock /data2tb/sfport-models/gpu0.lock python3 scripts/game2d_klein_eval.py ...` の中で動かす。
使った引数（要求 JSON）・返事・時間・VRAM の最大値を出力フォルダへ残す。段ごとに結果があれば飛ばす（再開できる）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

SUBJECTS = {
    "strider": ("Bipedal walking tank mech, a scout. Bird-legged, squat armoured hull with a glowing amber visor slit "
                "and one long side cannon. Seen from above at a slight angle, small game unit.", "robot"),
    "drone": ("Hovering recon drone mech. A round armoured pod with one big amber sensor eye, a ring of four thrusters "
              "glowing underneath and a pair of small guns under the nose. Seen from above at a slight angle, small game unit.",
              "robot"),
    "bastion": ("Heavy four-legged gun-platform mech. A broad armoured base on short stomping legs, a rotating turret with one "
                "huge cannon, two missile pods and a glowing amber coil. Seen from above at a slight angle, small game unit.",
                "robot"),
    "union_knight": ("Alliance humanoid assault mech with a tower shield and a short rifle, bone-white armor with navy blue "
                     "trim and a single cyan visor. Seen from above at a slight angle, small game unit.", "robot"),
    "rebel_raider": ("Rebel humanoid raider mech with spiked shoulders and a heavy blade, grey-purple armor with deep crimson "
                     "trim and a red visor. Seen from above at a slight angle, small game unit.", "robot"),
}
FACTION = {
    "union": "bone-white armor with navy blue trim",
    "rebel": "grey-purple armor with deep crimson trim",
}
BASE_FACTION = {"strider": "union", "drone": "union", "bastion": "union", "union_knight": "union", "rebel_raider": "rebel"}


def call(base: str, path: str, payload: dict, timeout: int = 7200) -> dict:
    req = urllib.request.Request(base + path, json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return {"http_error": e.code, "body": e.read().decode()[:2000]}


def fetch(base: str, asset_id: str, dest: Path) -> None:
    with urllib.request.urlopen(f"{base}/api/v1/assets/{asset_id}/content", timeout=120) as r:
        dest.write_bytes(r.read())


class Vram:
    def __init__(self) -> None:
        self.peak = 0
        self.stop = False
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self) -> None:
        while not self.stop:
            try:
                out = subprocess.run(["rocm-smi", "--showmeminfo", "vram", "--json"], capture_output=True, text=True, timeout=10).stdout
                used = int(json.loads(out)["card0"]["VRAM Total Used Memory (B)"])
                self.peak = max(self.peak, used)
            except Exception:
                pass
            time.sleep(2)


def stage(base: str, out: Path, key: str, path: str, payload: dict, vram: Vram) -> dict:
    done = out / f"{key}.response.json"
    if done.exists():
        return json.loads(done.read_text())
    (out / f"{key}.request.json").write_text(json.dumps({"path": path, **payload}, ensure_ascii=False, indent=1))
    vram.peak = 0
    t0 = time.time()
    res = call(base, path, payload)
    res["_elapsed_sec"] = round(time.time() - t0, 1)
    res["_vram_peak_mib"] = vram.peak // 2**20
    if "http_error" not in res:
        for i, aid in enumerate(res.get("asset_ids", [])):
            fetch(base, aid, out / f"{key}.asset{i}.{'png' if i == 0 else 'zip'}")
        if res.get("source_asset_id"):
            fetch(base, res["source_asset_id"], out / f"{key}.source.png")
        done.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        (out / f"{key}.error.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(key, res.get("_elapsed_sec"), res.get("http_error", "ok"), flush=True)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("subject", choices=list(SUBJECTS))
    ap.add_argument("--base", default="http://127.0.0.1:9130")
    ap.add_argument("--out-root", default="/data1tb/ChaosHead-mech-samples/klein")
    ap.add_argument("--tag", default="", help="出力の接頭辞（lora など）")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--size", type=int, default=48)
    ap.add_argument("--stages", default="turnaround,walk,attack,variant")
    ap.add_argument("--trigger", action="store_true", help="LoRA の起動語（pixel art sprite, ..., game asset）で最初の文を包む")
    ap.add_argument("--extra", default="{}", help="generate/animate へ足す JSON（loras など）")
    a = ap.parse_args()
    extra = json.loads(a.extra)
    out = Path(a.out_root) / a.subject
    out.mkdir(parents=True, exist_ok=True)
    prompt, region = SUBJECTS[a.subject]
    if a.trigger:
        prompt = f"pixel art sprite, {prompt[0].lower()}{prompt[1:]} game asset"
    sprite = {"size": a.size, "colors": 16, "outline": "auto", "anchor": "center"}
    pre = f"{a.tag}_" if a.tag else ""
    vram = Vram()
    stages = a.stages.split(",")
    ta = None
    if "turnaround" in stages or any(s in stages for s in ("walk", "attack", "variant")):
        ta = stage(a.base, out, pre + "turnaround", "/api/v1/sprite/generate",
                   {"prompt": prompt, "kind": "turnaround", "directions": 8, "seed": a.seed, "name": f"{a.subject}_turn",
                    "sprite": sprite, "outputs": ["png", "sheet", "gif"], **extra}, vram)
    if ta and "source_asset_id" in ta:
        src = ta["source_asset_id"]
        if "walk" in stages:
            stage(a.base, out, pre + "walk", "/api/v1/sprite/animate",
                  {"base_asset_id": src, "action": "walk", "frames": 4, "seed": a.seed, "name": f"{a.subject}_walk",
                   "description": "mech walking cycle, legs or hover thrusters moving, body stays the same", "sprite": sprite,
                   "outputs": ["png", "sheet", "gif"], **extra}, vram)
        if "attack" in stages:
            stage(a.base, out, pre + "attack", "/api/v1/sprite/animate",
                  {"base_asset_id": src, "action": "attack", "frames": 4, "seed": a.seed, "name": f"{a.subject}_attack",
                   "description": "firing its main weapon with a muzzle flash", "sprite": sprite,
                   "outputs": ["png", "sheet", "gif"], **extra}, vram)
        if "variant" in stages:
            other = "rebel" if BASE_FACTION[a.subject] == "union" else "union"
            stage(a.base, out, pre + "variant", "/api/v1/sprite/generate",
                  {"prompt": f"recolor into {FACTION[other]}, keep the shape", "kind": "variant", "base_asset_id": src,
                   "region_prompt": region, "seed": a.seed, "name": f"{a.subject}_{other}", "sprite": sprite,
                   "outputs": ["png"], **extra}, vram)
    vram.stop = True


if __name__ == "__main__":
    main()
