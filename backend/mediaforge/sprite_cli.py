"""ドット絵の後処理のコマンド（サーバー・GPU・モデル不要。ファイルを読んでファイルを書く）。

  ./mf.sh sprite postprocess IN.png [IN2.png ...] --out DIR [--name hero] [--size 32]
        [--palette pico8|gameboy|#rrggbb,#rrggbb,...] [--colors 16] [--dither none|floyd|bayer]
        [--outline auto|#rrggbb] [--grid-pitch N] [--fps 8] [--outputs png,sheet,gif,apng,rgb565]
  ./mf.sh sprite vfx --list [--find 火]  /  --preset NAME --out DIR [--size 64x64] [--frames 8] [--outputs sheet,gif]
  ./mf.sh sprite model validate|review|render MODEL.yaml [--dirs s,e] [--anims idle] [--size 64] [--draft]
        [--out DIR] [--outputs sheet,gif,apng,rgb565]      YAML の 3D モデルを 8 方向／横向きのドット絵へ
  ./mf.sh sprite model schema [--topic spec]  /  examples [NAME]     書き方・CC0 の例（./mf.sh env build spritekiln が先に要る）
  ./mf.sh sprite motion IN.png --motion breathe --frames 4 --out DIR   待機などの短いループ（モデル不要）
  ./mf.sh sprite grid IN.png          画像のドットの格子を推定して表示する（何も書かない）
  ./mf.sh sprite palettes             同梱パレットの一覧

生成（文から作る・動作のコマを作る）は GPU と Broker を使うので、MCP の `media.sprite.generate` /
`media.sprite.animate`（ControlDeck 経由）から呼ぶ。このコマンドは決定論の後処理だけを持つ。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

from . import pixelart as pa
from .sprite_outputs import build_outputs
from .sprite_requests import AnimationSettings, SpriteSettings


def _palette(value: str | None):
    if value is None:
        return None
    return [c for c in value.split(",")] if value.startswith("#") else value


def _load(paths: list[str]) -> list[Image.Image]:
    images = []
    for item in paths:
        with Image.open(item) as opened:
            opened.load()
            images.append(opened.convert("RGBA"))
    return images


def _model(args: argparse.Namespace) -> int:
    from . import sprite_model
    from .sprite_outputs import build_model_outputs
    from .sprite_requests import SpriteModelRequest

    try:
        if args.action == "schema":
            print(json.dumps(sprite_model.schema(args.topic), indent=2, ensure_ascii=False))
            return 0
        if args.action == "examples":
            print(json.dumps(sprite_model.examples(args.target), indent=2, ensure_ascii=False))
            return 0
        if not args.target:
            raise ValueError("MODEL.yaml を渡す")
        text = Path(args.target).read_text(encoding="utf-8")
        dirs = args.dirs.split(",") if args.dirs else None
        anims = args.anims.split(",") if args.anims else None
        if args.action == "validate":
            reply = sprite_model.validate(text)
            print(json.dumps(reply, indent=2, ensure_ascii=False))
            return 0 if reply["ok"] else 1
        if args.action == "review":
            reply = sprite_model.review(text, directions=dirs, animations=anims)
            print(reply["text"])
            return 0
        if not args.out:
            raise ValueError("--out が要る")
        request = SpriteModelRequest(op="render", yaml=text, directions=dirs, animations=anims, size=args.size,
                                     draft=args.draft, name=args.name, outputs=args.outputs.split(","))
        built, _, _ = build_model_outputs(request)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / built.primary_name).write_bytes(built.primary)
        for member, data in built.extras.items():
            target = out / member
            target.write_bytes(data)
        print(json.dumps({"files": [built.primary_name, *built.extras], "checks": built.checks,
                          "log": built.report.get("renderer_log")}, indent=2, ensure_ascii=False))
        return 0
    except sprite_model.ModelError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mf.sh sprite", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    post = sub.add_parser("postprocess", help="画像をドット絵（スプライト・アニメ）に整えて書き出す")
    post.add_argument("inputs", nargs="+")
    post.add_argument("--out", required=True)
    post.add_argument("--name", default="sprite")
    post.add_argument("--size", type=int, default=32)
    post.add_argument("--canvas-height", type=int)
    post.add_argument("--margin", type=int, default=1)
    post.add_argument("--grid-pitch", type=float)
    post.add_argument("--palette")
    post.add_argument("--colors", type=int, default=16)
    post.add_argument("--dither", choices=["none", "floyd", "bayer"], default="none")
    post.add_argument("--outline")
    post.add_argument("--anchor", choices=["foot", "center"], default="foot")
    post.add_argument("--no-remove-background", action="store_true")
    post.add_argument("--fps", type=int, default=8)
    post.add_argument("--tag", default="anim")
    post.add_argument("--align", choices=["foot", "none"], default="foot")
    post.add_argument("--no-loop-check", action="store_true")
    post.add_argument("--outputs", help="png,sheet,gif,apng,rgb565（既定: 1 枚=png、複数=sheet,gif）")
    fx = sub.add_parser("vfx", help="手続き型 VFX（Pixelbolt。./mf.sh node build が要る）")
    fx.add_argument("--list", action="store_true", help="preset の一覧を表示する")
    fx.add_argument("--find")
    fx.add_argument("--preset")
    fx.add_argument("--size", help="WxH")
    fx.add_argument("--frames", type=int)
    fx.add_argument("--out")
    fx.add_argument("--name", default="vfx")
    fx.add_argument("--outputs", default="sheet,gif")
    mo = sub.add_parser("motion", help="1 枚のドット絵から待機などの短いループを作る（モデル不要）")
    mo.add_argument("input")
    mo.add_argument("--motion", choices=["bob", "bounce", "breathe", "shake", "flash"], default="breathe")
    mo.add_argument("--frames", type=int, default=4)
    mo.add_argument("--out", required=True)
    mo.add_argument("--name", default="anim")
    mo.add_argument("--size", type=int, default=32)
    mo.add_argument("--palette")
    mo.add_argument("--fps", type=int, default=8)
    mo.add_argument("--outputs", default="sheet,gif")
    md = sub.add_parser("model", help="SpriteKiln: YAML の 3D モデルをドット絵へ（./mf.sh env build spritekiln が要る）")
    md.add_argument("action", choices=["validate", "review", "render", "schema", "examples"])
    md.add_argument("target", nargs="?", help="MODEL.yaml（validate/review/render）、または examples の名前")
    md.add_argument("--topic")
    md.add_argument("--dirs")
    md.add_argument("--anims")
    md.add_argument("--size", type=int)
    md.add_argument("--draft", action="store_true")
    md.add_argument("--out")
    md.add_argument("--name")
    md.add_argument("--outputs", default="sheet,gif")
    grid = sub.add_parser("grid", help="ドットの格子を推定して表示する")
    grid.add_argument("input")
    sub.add_parser("palettes", help="同梱パレットの一覧")
    args = parser.parse_args(argv)
    try:
        if args.command == "palettes":
            print(json.dumps(pa.BUNDLED_PALETTES, indent=2))
            return 0
        if args.command == "vfx":
            from . import vfx
            if args.list:
                print(json.dumps(vfx.list_presets(args.find), indent=2, ensure_ascii=False))
                return 0
            if not args.preset or not args.out:
                raise ValueError("--preset と --out が要る（--list で一覧）")
            import tempfile
            with tempfile.TemporaryDirectory(prefix="mf-vfx-cli-") as tmp:
                size = tuple(int(v) for v in args.size.lower().split("x")) if args.size else None
                result = vfx.render_vfx(out_dir=Path(tmp) / "o", preset=args.preset, size=size, frames=args.frames, gif=False)
                images, durations = vfx.load_frames(result)
            built = build_outputs(images, name=args.name, sprite=SpriteSettings(), animation=AnimationSettings(),
                                  outputs=args.outputs.split(","), already_processed=True, durations_ms=durations)
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / built.primary_name).write_bytes(built.primary)
            for member, data in built.extras.items():
                (out / member).write_bytes(data)
            print(json.dumps({"files": [built.primary_name, *built.extras], "checks": built.checks}, indent=2))
            return 0
        if args.command == "model":
            return _model(args)
        if args.command == "motion":
            from . import spritesheet as ss
            from .sprite_motion import motion_frames
            sprite = SpriteSettings(size=args.size, palette=_palette(args.palette))
            single, _ = ss.process_frames(_load([args.input]), __import__("mediaforge.sprite_outputs", fromlist=["x"]).options_of(sprite))
            frames = motion_frames(single[0], args.motion, args.frames)
            built = build_outputs(frames, name=args.name, sprite=sprite, animation=AnimationSettings(fps=args.fps, tag=args.motion),
                                  outputs=args.outputs.split(","), already_processed=True)
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / built.primary_name).write_bytes(built.primary)
            for member, data in built.extras.items():
                (out / member).write_bytes(data)
            print(json.dumps({"files": [built.primary_name, *built.extras], "checks": built.checks}, indent=2))
            return 0
        if args.command == "grid":
            print(json.dumps(pa.detect_grid(_load([args.input])[0]).as_dict(), indent=2))
            return 0
        images = _load(args.inputs)
        outputs = args.outputs.split(",") if args.outputs else (["png"] if len(images) == 1 else ["sheet", "gif"])
        sprite = SpriteSettings(
            size=args.size, canvas_height=args.canvas_height, margin=args.margin,
            grid_pitch=args.grid_pitch, palette=_palette(args.palette), colors=args.colors,
            dither=args.dither, outline=args.outline, anchor=args.anchor,
            remove_background=not args.no_remove_background,
        )
        animation = AnimationSettings(fps=args.fps, tag=args.tag, align=args.align, loop=not args.no_loop_check)
        built = build_outputs(images, name=args.name, sprite=sprite, animation=animation, outputs=outputs)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / built.primary_name).write_bytes(built.primary)
        for member, data in built.extras.items():
            (out / member).write_bytes(data)
        print(json.dumps({"files": [built.primary_name, *built.extras], "report": built.report,
                          "checks": built.checks}, indent=2, ensure_ascii=False))
        return 0
    except (pa.PixelArtError, ValueError, OSError) as exc:
        print(f"error: {getattr(exc, 'code', type(exc).__name__)}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
