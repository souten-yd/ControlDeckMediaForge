"""取り込んだモデルを「評価」して、生成に使えるようにするコマンド。

  ./mf.sh models evaluate MODEL_ID [MODEL_ID ...] [--url URL] [--data-dir DIR] [--timeout SEC] [--json]
  ./mf.sh models evaluate MODEL_ID --direct --data-dir DIR     （サーバーが動いていない隔離 data dir だけ）

取り込み（`models import`）で入ったモデルは experimental のままで、評価に合格するまで
生成に選ばれない。画面の「評価」（RPC models.evaluate）は ControlDeck のログインが要るので、
CLI は同じ評価の部品（H3ModelEvaluator・image_evaluation）を、次のどちらかで呼ぶ。

* 既定: 稼働中のサーバーへ頼む（POST /local/v1/models/evaluate）。サーバーが自分の評価部品で
  測る。別 process が稼働中の data dir を開くと、Store の起動時の整理が走って実行中の job を
  失敗にしてしまうため、既定ではそうしない。口は loopback 限定で、data dir の secrets/ の
  0600 の鍵（サービスの起動ごとに作り直す）が要る。ControlDeck の認証は触らない。
* --direct: このプロセスで評価する。サーバーが応答する間は断る。隔離 data dir 用。

Host の貸し出し（lease）を要る評価（動画・H3）は、この CLI では受けない。画面から行う。
LoRA は単体では評価しない（載せる土台が評価済みなら使える）。順を案内する。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import Settings
from .local_admin import read_local_admin_token
from .model_recommendations import recommendation_of
from .models_import_cli import Importer, build_settings
from .models.generation_defaults import normalize_base_model

TERMINAL = {"ready", "failed", "canceled"}


class BackendError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class Outcome:
    model_id: str
    status: str  # evaluated / already_evaluated / not_applicable / failed
    code: str = ""
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def document(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id, "status": self.status,
            **({"code": self.code} if self.code else {}),
            **({"message": self.message} if self.message else {}),
            **self.detail,
        }


class ServerBackend:
    """稼働中のサーバーへ頼む。"""

    def __init__(self, url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/"), transport=transport, timeout=30.0,
            headers={"Authorization": f"Bearer {token}"}, follow_redirects=False,
        )

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise BackendError(
                "server_unreachable",
                "稼働中のサーバーへつながりません（起動していない・--url が違う）。"
                "サーバーを止めた隔離 data dir なら --direct を使えます",
            ) from exc
        if response.status_code == 403:
            raise BackendError(
                "local_admin_denied",
                "サーバーが鍵を受け付けません。サーバーと同じ利用者・同じ data dir で実行してください"
                "（鍵はサービス起動のたびに作り直されます）",
            )
        try:
            document = response.json()
        except ValueError:
            document = {}
        if response.status_code >= 400:
            detail = document.get("detail") if isinstance(document, dict) else None
            detail = detail if isinstance(detail, dict) else {}
            raise BackendError(str(detail.get("code") or "request_failed"), str(detail.get("message") or response.status_code)[:300])
        return document["operation"]

    async def evaluate(self, model_id: str) -> dict[str, Any]:
        return await self._call("POST", "/local/v1/models/evaluate", json={"model_id": model_id})

    async def get(self, operation_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/local/v1/models/operations/{operation_id}")

    async def close(self) -> None:
        await self.client.aclose()


class DirectBackend:
    """このプロセスで評価する。サーバーが同じ data dir を使っていないときだけ。"""

    def __init__(self, settings: Settings, importer: Importer):
        from .host.client import ControlDeckHostClient, HostIdentity
        from .image_evaluation import measure_image_model
        from .model_evaluator import H3ModelEvaluator
        from .model_manager import ModelOperationManager  # noqa: F401  (registry を同じ判断で読む)

        if settings.model_catalog_manifest is None:
            raise BackendError("model_runtime_unavailable", "モデルの目録がありません")
        self.store = importer.store
        self.identity = HostIdentity(
            authorization="", addon_id="media-forge", subject="local-cli", expires_at=0,
            granted_capabilities=frozenset({"jobs.write", "resources.acquire"}),
        )
        self.host = ControlDeckHostClient(settings.control_deck_url, timeout_sec=settings.host_request_timeout_sec)
        operations = importer.operations
        self.evaluator = H3ModelEvaluator(
            self.store, self.host,
            model_manifest=settings.model_manifest,
            catalog_manifest=settings.model_catalog_manifest,
            model_store_root=settings.model_store_root,
            hf_home=settings.hf_home,
            runtime_root=settings.native_media_runtime_root,
            lease_renew_sec=settings.host_lease_renew_sec,
            timeout_sec=settings.model_evaluation_timeout_sec,
            registry_loader=lambda: list(operations._registry().all()),
            image_runtime_python=settings.image_runtime_python,
            image_measure=measure_image_model,
            record_measurement=importer.custom.record_measurement,
        )

    async def start(self) -> None:
        await self.evaluator.start()

    async def evaluate(self, model_id: str) -> dict[str, Any]:
        if not self.evaluator.evaluates_without_host_lease(model_id):
            raise BackendError("local_evaluation_unsupported", UNSUPPORTED_TEXT)
        from .models import ModelOperationError
        try:
            return self.evaluator.evaluate(model_id, self.identity).model_dump(mode="json")
        except ModelOperationError as exc:
            raise BackendError(exc.code, str(exc)[:300]) from exc

    async def get(self, operation_id: str) -> dict[str, Any]:
        return self.store.get_model_operation(operation_id).model_dump(mode="json")

    async def close(self) -> None:
        await self.evaluator.stop()
        await self.host.close()


UNSUPPORTED_TEXT = (
    "この評価は ControlDeck の GPU 貸し出しを要る（または評価できない）ため、画面の「評価」から行ってください"
)


def lora_guidance(model: Any, models: list[Any]) -> Outcome:
    """LoRA は単体では評価しない。土台を評価済みにする順を案内する。"""
    family = normalize_base_model(model.base_model) if model.base_model else ""
    bases = [
        item for item in models
        if not item.is_lora and item.installed and item.healthy and item.base_model
        and normalize_base_model(item.base_model) == family
    ] if family else []
    pending = [item.model_id for item in bases if item.measurement_confidence != "measured"]
    detail: dict[str, Any] = {"base_model": model.base_model, "base_installed": [item.model_id for item in bases]}
    if not bases:
        message = (
            f"LoRA は単体では評価しません。載せる土台（{model.base_model or '系統不明'}）が未導入です。"
            "先に `./mf.sh models import <土台>` で取り込み、`./mf.sh models evaluate <土台の id>` で評価してください"
        )
    elif pending:
        detail["base_pending_evaluation"] = pending
        message = (
            "LoRA は単体では評価しません。土台の評価が先です: "
            + " ".join(f"./mf.sh models evaluate {item}" for item in pending)
            + "（土台が合格すると、この LoRA は載せられます）"
        )
    else:
        message = "LoRA は単体では評価しません。土台は評価済みなので、そのまま載せられます"
    return Outcome(model.model_id, "not_applicable", "lora_not_evaluated_alone", message, detail)


async def evaluate_one(
    model_id: str, backend: Any, importer: Importer, *, timeout_sec: float, poll_sec: float, progress: Any,
) -> Outcome:
    models = importer.models()
    model = next((item for item in models if item.model_id == model_id), None)
    if model is None:
        return Outcome(model_id, "failed", "model_not_found", "その id のモデルは一覧にありません（`models import` で取り込む）")
    if not model.installed:
        return Outcome(model_id, "failed", "model_not_installed", "重みが未導入です。先に取り込みを終えてください")
    if model.is_lora:
        return lora_guidance(model, models)
    if model.measurement_confidence == "measured":
        return Outcome(model_id, "already_evaluated", message="評価済みです（測り直しはしません）")
    try:
        operation = await backend.evaluate(model_id)
        deadline = time.monotonic() + timeout_sec
        last = None
        while operation["state"] not in TERMINAL:
            if time.monotonic() > deadline:
                return Outcome(model_id, "failed", "evaluate_wait_timeout",
                               f"{timeout_sec:.0f} 秒待ちましたが終わっていません（サーバー側では続いています）",
                               {"operation_id": operation["id"]})
            if operation["state"] != last:
                progress(f"{model_id} {operation['state']}")
                last = operation["state"]
            await asyncio.sleep(poll_sec)
            operation = await backend.get(operation["id"])
    except BackendError as exc:
        return Outcome(model_id, "failed", exc.code, str(exc))
    detail = {"operation_id": operation["id"]}
    result = operation.get("result")
    if isinstance(result, dict):
        detail["result"] = result
    if operation["state"] != "ready":
        return Outcome(model_id, "failed", str(operation.get("error_code") or "model_evaluation_failed"),
                       str(operation.get("error_message") or "")[:300], detail)
    # 合格後に引き直す（実測が入ったので、自動のおすすめが付くことがある）。
    refreshed = next((item for item in importer.models() if item.model_id == model_id), None)
    if refreshed is not None:
        detail["recommendation"] = recommendation_of(refreshed)
    return Outcome(model_id, "evaluated", detail=detail)


async def run(
    model_ids: list[str], *, settings: Settings, url: str, direct: bool, timeout_sec: float,
    transport: httpx.AsyncBaseTransport | None = None, poll_sec: float = 1.0, progress: Any = None,
) -> list[Outcome]:
    progress = progress or (lambda _text: None)
    importer = Importer(settings)
    if direct:
        # サーバーが同じ data dir を使っているなら、Store を開くこと自体が危険。
        try:
            async with httpx.AsyncClient(timeout=2.0, transport=transport) as probe:
                await probe.get(url.rstrip("/") + "/health")
            alive = True
        except httpx.HTTPError:
            alive = False
        if alive:
            return [Outcome(item, "failed", "server_running",
                            "サーバーが応答しています。--direct は稼働中の data dir に使えません（--direct を外してください）")
                    for item in model_ids]
        backend: Any = DirectBackend(settings, importer)
        await backend.start()
    else:
        token = read_local_admin_token(settings.data_dir)
        if not token:
            return [Outcome(item, "failed", "local_admin_token_missing",
                            "サーバーの鍵ファイルを読めません（サーバーが未起動・別の利用者・別の data dir）")
                    for item in model_ids]
        backend = ServerBackend(url, token, transport=transport)
    results: list[Outcome] = []
    try:
        for model_id in model_ids:
            try:
                results.append(await evaluate_one(
                    model_id, backend, importer, timeout_sec=timeout_sec, poll_sec=poll_sec, progress=progress))
            except Exception as exc:  # noqa: BLE001 - 件ごとの隔離境界
                results.append(Outcome(model_id, "failed", "unexpected", type(exc).__name__))
    finally:
        await backend.close()
    return results


def _text(outcome: Outcome) -> str:
    lines = [f"[{outcome.status}] {outcome.model_id}"]
    result = outcome.detail.get("result")
    if isinstance(result, dict) and isinstance(result.get("measurements"), dict):
        measured = result["measurements"]
        lines.append(
            f"  実測: VRAM {int(measured.get('execution_peak_vram_bytes', 0)) / 1024 ** 3:.2f} GiB"
            f" / {measured.get('measured_runtime_sec')} 秒（{result.get('width')}x{result.get('height')}）"
        )
    recommendation = outcome.detail.get("recommendation")
    if isinstance(recommendation, dict) and recommendation.get("level") == "recommended":
        lines.append(f"  おすすめ: {recommendation.get('reason')}（商用: {recommendation.get('commercial_use')}）")
    if outcome.message:
        lines.append(f"  {outcome.code}: {outcome.message}" if outcome.code else f"  {outcome.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, transport: httpx.AsyncBaseTransport | None = None,
         poll_sec: float = 1.0) -> int:
    parser = argparse.ArgumentParser(prog="mf.sh models evaluate", description="取り込んだモデルを評価して生成に使えるようにする")
    parser.add_argument("model_ids", nargs="+", help="モデルの id（`models import` が表示した repo_id）")
    parser.add_argument("--url", default=f"http://127.0.0.1:{os.environ.get('MEDIA_FORGE_PORT', '9130')}",
                        help="稼働中のサーバー（loopback のみ）")
    parser.add_argument("--data-dir", default=None, help="data dir（既定は serve と同じ解決）")
    parser.add_argument("--direct", action="store_true", help="サーバーを介さず評価する（サーバーが止まっている隔離 data dir 用）")
    parser.add_argument("--timeout", type=float, default=3600.0, help="1 件あたりの待ち時間（秒）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="機械向けの出力")
    args = parser.parse_args(argv)
    host = (httpx.URL(args.url).host or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("--url は loopback（127.0.0.1・localhost）だけです")
    settings = build_settings(args.data_dir)
    progress = (lambda text: None) if args.as_json else (lambda text: print(f"  ... {text}", file=sys.stderr, flush=True))
    results = asyncio.run(run(
        args.model_ids, settings=settings, url=args.url, direct=args.direct, timeout_sec=args.timeout,
        transport=transport, poll_sec=poll_sec, progress=progress,
    ))
    failed = sum(1 for item in results if item.status == "failed")
    skipped = sum(1 for item in results if item.status == "not_applicable")
    succeeded = len(results) - failed - skipped
    if args.as_json:
        print(json.dumps({"results": [item.document() for item in results],
                          "succeeded": succeeded, "skipped": skipped, "failed": failed}, ensure_ascii=False, indent=2))
    else:
        for item in results:
            print(_text(item))
        print(f"\n評価: 成功 {succeeded} / 案内 {skipped} / 失敗 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
