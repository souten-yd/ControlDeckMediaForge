"""艦船工廠のコマンド（サーバー・GPU・モデル不要。決定論の部分だけ）。

  ./mf.sh starship catalog [--ids]            カタログの JSON（--ids は id だけの一覧）
  ./mf.sh starship brief --faction imperial [--type lander] --class battleship --view top_down [--extra "文"]
  ./mf.sh starship hardpoints validate FILE.json --width 1344 --height 768 [--out NORMALIZED.json]

生成（GPU）は MCP の `media.starship.fleet` か画面から呼ぶ。このコマンドは生成しない（sprite の CLI と同じ方針）。
終了コード: 0 = 成功、2 = 入力の誤り（標準エラーに `error: <code>: <message>`）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import starship


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mf.sh starship", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    cat = sub.add_parser("catalog")
    cat.add_argument("--ids", action="store_true", help="勢力・艦級・視点の id だけを出す")
    brief = sub.add_parser("brief")
    brief.add_argument("--faction", required=True)
    brief.add_argument("--type", default="space_warship", help="艦の種類（省略は space_warship）")
    brief.add_argument("--class", dest="ship_class", required=True)
    brief.add_argument("--view", required=True)
    brief.add_argument("--extra", default="")
    hp = sub.add_parser("hardpoints")
    hp.add_argument("action", choices=["validate"])
    hp.add_argument("file")
    hp.add_argument("--width", type=int, required=True)
    hp.add_argument("--height", type=int, required=True)
    hp.add_argument("--out", help="正規化した JSON の書き先")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "catalog":
            value = starship.catalog()
            if args.ids:
                value = {name: [item["id"] for item in value[name]] for name in ("factions", "types", "classes", "views")}
            print(json.dumps(value, indent=2, ensure_ascii=False))
            return 0
        if args.command == "brief":
            print(json.dumps(starship.brief(args.faction, args.ship_class, args.view, args.extra, args.type), indent=2, ensure_ascii=False))
            return 0
        try:
            doc = json.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise starship.StarshipError("invalid_hardpoints", f"cannot read {args.file}: {exc}") from exc
        normalized = starship.validate_hardpoints(doc, args.width, args.height)
        if args.out:
            Path(args.out).write_bytes(starship.hardpoints_json(normalized))
        print(json.dumps({"valid": True, "points": len(normalized["points"]), "hardpoints": normalized}, indent=2, ensure_ascii=False))
        return 0
    except starship.StarshipError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
