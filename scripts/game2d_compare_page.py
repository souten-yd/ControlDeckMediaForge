#!/usr/bin/env python3
"""ChaosHead 機体の比較ページ（静的 HTML・相対パス）を作り、参照が全部実在することを確かめる。

`python3 scripts/game2d_compare_page.py [--root /data1tb/ChaosHead-mech-samples]`。GPU は使わない。
klein の zip から GIF を取り出して並べ、SpriteKiln・klein（LoRA 無し）・klein（LoRA 有り）を同じ題材で見比べる。
"""
from __future__ import annotations

import argparse
import html
import re
import sys
import zipfile
from pathlib import Path

SUBJECTS = [
    ("strider", "strider（二脚の偵察機）"), ("drone", "drone（浮遊する小型機）"), ("bastion", "bastion（重装の砲台機）"),
    ("union_knight", "連合の機体（骨白×紺）"), ("rebel_raider", "叛軍の機体（灰紫×深紅）"),
]
CSS = """
body{font-family:system-ui,"Hiragino Sans","Noto Sans CJK JP",sans-serif;margin:0;background:#15171c;color:#e8e8ee;line-height:1.5}
header,section{padding:12px 16px;max-width:1500px;margin:auto}h1{font-size:1.3rem}h2{font-size:1.1rem;border-bottom:1px solid #444;padding-bottom:4px;margin-top:28px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}.col{background:#1f2229;border-radius:8px;padding:8px 10px}
.col h3{font-size:.95rem;margin:2px 0 6px;color:#9cc4ff}.item{margin:8px 0}.item span{display:block;font-size:.78rem;color:#aab}
img{image-rendering:pixelated;background:#3a3d46;max-width:100%;height:auto;display:block}.big{width:100%}.none{color:#888;font-size:.85rem;padding:12px 0}
p.note{font-size:.85rem;color:#b8bcc8}
"""


def gif_from_zip(zip_path: Path, dest: Path) -> bool:
    if not zip_path.exists():
        return False
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if name.endswith(".gif"):
                dest.write_bytes(z.read(name))
                return True
    return False


def img(src: str, label: str, cls: str = "") -> str:
    return f'<div class="item"><span>{html.escape(label)}</span><img class="{cls}" src="{src}" alt="{html.escape(label)}" loading="lazy"></div>'


def klein_col(root: Path, name: str, pre: str, title: str) -> str:
    d = root / "klein" / name
    parts = [f"<h3>{title}</h3>"]
    got = False
    for key, label, scale in (("turnaround", "8 方向（後処理後・シート）", "big"), ("walk", "歩き（GIF）", ""), ("attack", "攻撃（GIF）", ""),
                              ("variant", "差分（勢力違い）", "")):
        stem = f"{pre}{key}"
        png = d / f"{stem}.asset0.png"
        if key in ("walk", "attack") and gif_from_zip(d / f"{stem}.asset1.zip", d / f"{stem}.gif"):
            parts.append(img(f"../klein/{name}/{stem}.gif", label, "big")); got = True
        elif key == "turnaround" and gif_from_zip(d / f"{stem}.asset1.zip", d / f"{stem}.gif"):
            parts.append(img(f"../klein/{name}/{stem}.png".replace(f"{stem}.png", f"{stem}.asset0.png"), label, "big"))
            parts.append(img(f"../klein/{name}/{stem}.gif", "8 方向（GIF）", "big")); got = True
        elif key == "variant" and png.exists():
            parts.append(img(f"../klein/{name}/{stem}.asset0.png", label, "")); got = True
    src = d / f"{pre}turnaround.source.png"
    if src.exists():
        parts.append(img(f"../klein/{name}/{pre}turnaround.source.png", "後処理の前（モデルの元画像・1024px）")); got = True
    if not got:
        parts.append('<div class="none">（まだありません）</div>')
    return '<div class="col">' + "".join(parts) + "</div>"


def kiln_col(root: Path, name: str) -> str:
    d = root / "spritekiln" / name / "out"
    parts = ["<h3>SpriteKiln（3D → ドット絵・64px）</h3>"]
    if not d.exists():
        parts.append('<div class="none">（この題材の SpriteKiln 版はありません）</div>')
    else:
        for f, label in ((f"{name}.png", "シート（動作×方向）"), (f"{name}_move_8dir.gif", "歩き（8 方向 GIF）"),
                         (f"{name}_attack_8dir.gif", "攻撃（8 方向 GIF）")):
            if (d / f).exists():
                parts.append(img(f"../spritekiln/{name}/out/{f}", label, "big" if f.endswith(".png") else ""))
    return '<div class="col">' + "".join(parts) + "</div>"


def build(root: Path) -> Path:
    out = root / "compare"
    out.mkdir(exist_ok=True)
    body = []
    for name, title in SUBJECTS:
        body.append(f'<section id="{name}"><h2>{html.escape(title)}</h2><div class="cols">'
                    + kiln_col(root, name) + klein_col(root, name, "", "klein（LoRA 無し）")
                    + klein_col(root, name, "lora_", "klein（pixel art LoRA 有り）") + "</div></section>")
    page = f"""<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ChaosHead 機体の試作の比較（SpriteKiln と klein）</title><style>{CSS}</style></head><body>
<header><h1>ChaosHead 機体の試作の比較</h1>
<p class="note">同じ題材を SpriteKiln（3D から描く・64px）と FLUX.2 klein 4B（絵から描く・48px、LoRA 無し／有り・同じ seed）で作った。
klein は後処理（格子に合わせる・16 色・輪郭）の後の画像と、後処理の前の元画像を並べている。画像は拡大しても輪郭が崩れない表示にしてある。</p>
<p class="note">{" ・ ".join(f'<a style="color:#9cc4ff" href="#{n}">{html.escape(t)}</a>' for n, t in SUBJECTS)}</p></header>
{''.join(body)}</body></html>"""
    path = out / "index.html"
    path.write_text(page, encoding="utf-8")
    return path


def verify(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    missing = []
    refs = re.findall(r'(?:src|href)="([^"#][^"]*)"', text)
    for ref in refs:
        if ref.startswith(("http://", "https://")):
            missing.append(f"外部参照: {ref}")
        elif not (path.parent / ref).resolve().exists():
            missing.append(ref)
    print(f"参照 {len(refs)} 件、不足 {len(missing)} 件")
    return missing


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/data1tb/ChaosHead-mech-samples")
    root = Path(ap.parse_args().root)
    page = build(root)
    bad = verify(page)
    for b in bad:
        print("NG", b)
    sys.exit(1 if bad else 0)
