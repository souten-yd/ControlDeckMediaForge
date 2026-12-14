"""メカ工房のコマンド（サーバー・GPU・モデル不要。決定論の部分だけ）。

  ./mf.sh mech catalog [--ids]                         目録の JSON（--ids は id だけの一覧）
  ./mf.sh mech brief --civilization imperial --part arm_heavy [--extra "文"]
  ./mf.sh mech blueprint validate FILE.json [--out NORMALIZED.json]   設計図の検証と正規化（部品が実在するかは見ない）
  ./mf.sh mech rig FILE.json --out RIG.json [--parts PARTS.json]      設計図から Rig v1 の JSON を作る

`rig` の部品は、--parts（{part_id: 部品の記録}）があればそれ、無ければ設計図の part を目録の部品の型の id と読み、目録の初期の継ぎ手で組む
（見本の確認用。実際の部品の継ぎ手は保存した記録にある）。戦車・ホバーは Rig v1 に書けないので書き出さず、終了コード 2。
生成（GPU）は MCP の `media.mech.parts` か画面から呼ぶ。このコマンドは生成しない（艦船工廠・sprite の CLI と同じ方針）。
終了コード: 0 = 成功、2 = 入力の誤り（標準エラーに `error: <code>: <message>`）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import mech


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mf.sh mech", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    cat = sub.add_parser("catalog")
    cat.add_argument("--ids", action="store_true", help="文明・型・枠・系統・部品の型の id だけを出す")
    brief = sub.add_parser("brief")
    brief.add_argument("--civilization", required=True)
    brief.add_argument("--part", required=True, help="部品の型の id（例: arm_heavy）")
    brief.add_argument("--extra", default="")
    blueprint = sub.add_parser("blueprint")
    blueprint.add_argument("action", choices=["validate"])
    blueprint.add_argument("file")
    blueprint.add_argument("--out", help="正規化した JSON の書き先")
    rig = sub.add_parser("rig")
    rig.add_argument("file")
    rig.add_argument("--out", required=True, help="Rig v1 の JSON の書き先")
    rig.add_argument("--parts", help="部品の記録（{part_id: 記録}）の JSON。省くと目録の部品の型で組む")
    return parser


def _read(path: str, code: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise mech.MechError(code, f"cannot read {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "catalog":
            value = mech.catalog()
            if args.ids:
                value = {name: [item["id"] for item in value[name]] for name in ("civilizations", "frames", "slots", "families", "parts")}
            print(json.dumps(value, indent=2, ensure_ascii=False))
            return 0
        if args.command == "brief":
            print(json.dumps(mech.brief(args.civilization, args.part, args.extra), indent=2, ensure_ascii=False))
            return 0
        blueprint, frame = mech.validate_blueprint(_read(args.file, "invalid_blueprint"))
        if args.command == "blueprint":
            if args.out:
                Path(args.out).write_bytes(mech.to_json(blueprint))
            print(json.dumps({"valid": True, "frame": frame["id"], "mounts": sum(1 for item in blueprint["mounts"].values() if item.get("part")), "blueprint": blueprint},
                             indent=2, ensure_ascii=False))
            return 0
        cat = mech.raw_catalog()
        if args.parts:
            parts = _read(args.parts, "invalid_mech_request")
        else:
            parts = {}
            for item in blueprint["mounts"].values():
                if item.get("part") and item["part"] not in parts:
                    parts[item["part"]] = mech.template_record(mech._template(cat, item["part"]), blueprint["civilization"], item["part"])
        assembly = mech.assemble(blueprint, frame, parts)
        exported = mech.to_rig(assembly, frame, blueprint)
        problems = mech.assembly_problems(assembly, exported)
        if not exported["compatible"]:
            print(json.dumps({"compatible": False, "problems": problems}, indent=2, ensure_ascii=False))
            print("error: rig_incompatible: the assembly cannot be written as Rig v1 (see problems)", file=sys.stderr)
            return 2
        Path(args.out).write_bytes(mech.to_json(exported["rig"]))
        print(json.dumps({"compatible": True, "problems": problems, "legs": len(exported["rig"]["legs"]), "arms": len(exported["rig"]["arms"]),
                          "motion": mech.motion_report(exported["rig"], exported["arcs"])}, indent=2, ensure_ascii=False))
        return 0
    except mech.MechError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
