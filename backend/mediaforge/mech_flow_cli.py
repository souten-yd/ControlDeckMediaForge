"""メカの動きの流れ（mech motion flow）を、稼働中のサーバーへ頼むコマンド。

  ./mf.sh mech-flow start --system far_future|clockwork|ancient --type biped|quad|reverse
        [--action walk|idle|attack|walkAttack] [--mode confirm|auto] [--candidates 4] [--seed N]
        [--name NAME] [--prompt 一言] [--url URL] [--data-dir DIR] [--json]
  ./mf.sh mech-flow status FLOW_ID [--watch] [--interval SEC]     見る（進められるなら 1 歩進める）
  ./mf.sh mech-flow pick FLOW_ID (--candidate N | --asset asset_...)   confirm の流れの候補を選ぶ
  ./mf.sh mech-flow cancel FLOW_ID  /  retry FLOW_ID --stage design|animate|...

別 process が稼働中の data dir を開くと、Store の起動時の整理が実行中の job を失敗にしてしまうため（AGENTS.md 13）、
すべて稼働中のサーバーの `/local/v1/mech-flows`（loopback ＋ data dir の鍵）へ頼む。GPU・モデルはサーバー側の job が使う。
confirm の流れは候補が揃うと止まる（status の state が awaiting_pick）。候補は assets の ID で見られる。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from typing import Any

import httpx

from .local_admin import read_local_admin_token
from .local_client import BackendError, LocalServerClient, default_url, is_loopback
from .mech_flow.common import ACTIONS, SYSTEMS, TYPES
from .models_import_cli import build_settings

ENDING = {"succeeded", "failed", "canceled", "awaiting_pick"}


def summary(flow: dict[str, Any]) -> str:
    """人が読む要約: 状態・段ごとの状態と、次にすること・できた物。"""
    lines = [f"{flow['id']}  {flow['name']}  [{flow['state']}]"]
    for stage in flow["stages"]:
        extra = ""
        if stage["state"] == "failed":
            extra = f"  {stage.get('error_code')}: {stage.get('data', {}).get('error_message', '')}"
        elif stage["name"] == "design" and stage["state"] == "succeeded":
            scores = stage["data"].get("scores", [])
            extra = "  " + " ".join(f"#{i}:{s['total']}" for i, s in enumerate(scores)) + f"  (採点の最良 #{stage['data'].get('best')})"
        elif stage["name"] == "pick" and stage["state"] == "succeeded":
            extra = f"  #{stage['data'].get('choice')} ({stage['data'].get('chosen_by')})"
        lines.append(f"  {stage['name']:<8} {stage['state']}{extra}")
    if flow["state"] == "awaiting_pick":
        design = next(s for s in flow["stages"] if s["name"] == "design")
        lines.append("候補（./mf.sh mech-flow pick " + flow["id"] + " --candidate N）:")
        lines += [f"  #{i}  {asset}" for i, asset in enumerate(design["asset_ids"])]
    if flow["outputs"]:
        lines.append("できた物: " + ", ".join(f"{k}={v}" for k, v in flow["outputs"].items()))
    return "\n".join(lines)


async def run(args: argparse.Namespace, *, transport: httpx.AsyncBaseTransport | None = None, sleep=asyncio.sleep) -> dict[str, Any]:
    settings = build_settings(args.data_dir)
    token = read_local_admin_token(settings.data_dir)
    if not token:
        raise BackendError("local_admin_token_missing",
                           "サーバーの鍵ファイルを読めません（サーバーが未起動・別の利用者・別の data dir）")
    server = LocalServerClient(args.url, token, transport=transport)
    try:
        if args.command == "start":
            body: dict[str, Any] = {"name": args.name or f"{args.system}-{args.type}-{args.action}", "system": args.system,
                                    "mech_type": args.type, "action": args.action, "mode": args.mode,
                                    "candidates": args.candidates, "extra_prompt": args.prompt or ""}
            if args.seed is not None:
                body["seed"] = args.seed
            return await server.call("POST", "/local/v1/mech-flows", json=body)
        path = f"/local/v1/mech-flows/{args.flow_id}/action"
        if args.command == "pick":
            payload = {"action": "pick", **({"candidate": args.candidate} if args.candidate is not None else {"candidate_asset_id": args.asset})}
        elif args.command == "retry":
            payload = {"action": "retry", "expected_stage": args.stage}
        else:
            payload = {"action": "cancel" if args.command == "cancel" else "status"}
        flow = await server.call("POST", path, json=payload)
        while args.command == "status" and args.watch and flow["state"] not in ENDING:
            await sleep(args.interval)
            flow = await server.call("POST", path, json={"action": "status"})
        return flow
    finally:
        await server.close()


def main(argv: list[str] | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mf.sh mech-flow", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=default_url(), help="サーバーの URL（loopback だけ）")
    parser.add_argument("--data-dir", default=None, help="data dir（既定は serve と同じ解決）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="機械向けの出力")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="流れを始める")
    start.add_argument("--system", required=True, choices=SYSTEMS)
    start.add_argument("--type", required=True, choices=TYPES)
    start.add_argument("--action", default="walk", choices=ACTIONS)
    start.add_argument("--mode", default="confirm", choices=["confirm", "auto"])
    start.add_argument("--candidates", type=int, default=4, choices=[1, 2, 3, 4])
    start.add_argument("--seed", type=int)
    start.add_argument("--name")
    start.add_argument("--prompt", help="肉付けの文の末尾に足す一言（英語）")
    status = sub.add_parser("status", help="見る（進められるなら 1 歩進める）")
    status.add_argument("flow_id")
    status.add_argument("--watch", action="store_true", help="終わる・選ぶ待ちになるまで繰り返す")
    status.add_argument("--interval", type=float, default=15.0)
    pick = sub.add_parser("pick", help="待っている候補を選ぶ")
    pick.add_argument("flow_id")
    which = pick.add_mutually_exclusive_group(required=True)
    which.add_argument("--candidate", type=int, choices=[0, 1, 2, 3])
    which.add_argument("--asset")
    cancel = sub.add_parser("cancel", help="次の段を始めずに止める")
    cancel.add_argument("flow_id")
    retry = sub.add_parser("retry", help="失敗した段だけやり直す")
    retry.add_argument("flow_id")
    retry.add_argument("--stage", required=True, choices=["proxy", "design", "pick", "animate", "frames", "sheet"])
    args = parser.parse_args(argv)
    if not is_loopback(args.url):
        parser.error("--url は loopback（127.0.0.1・localhost）だけです")
    try:
        flow = asyncio.run(run(args, transport=transport))
    except BackendError as exc:
        print(f"error: {exc.code}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(flow, ensure_ascii=False, indent=2) if args.as_json else summary(flow))
    return 1 if flow["state"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
