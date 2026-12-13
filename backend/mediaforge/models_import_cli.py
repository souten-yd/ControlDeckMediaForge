"""Civitai / Hugging Face のモデル・LoRA を取り込むコマンド（サーバー不要）。

  ./mf.sh models import REF [REF ...] [--accept-license] [--data-dir DIR] [--json] [--name NAME] [--url URL] [--direct]

REF は次のどれか。
  civitai/<model_id>             最新の版            civitai/<model_id>@<version_id>   版を指定
  https://civitai.com/models/<id>[/<slug>][?modelVersionId=<v>]
  <owner>/<repo>[@<rev>]         Hugging Face（https://huggingface.co/<owner>/<repo> も可）

既定は dry-run（解決した名前・系統・ライセンス・大きさを表示するだけで何も書かない）。
`--accept-license` を付けたときだけ、表示したライセンス文字列をそのまま承諾として渡して、
一覧へ登録して重みを取得する。取り込みは稼働中のサーバーへ頼む（POST /local/v1/models/import。別 process が
data dir の Store を開くと、起動時の整理が稼働中の job を失敗にするため）。サーバーが応答しない隔離 data dir
だけ --direct で別 process に取り込める（応答するなら断る）。手順は画面の RPC（models.custom.resolve → add → models.install）と
同じ部品を使う。鍵は CredentialStore（環境変数が先・無ければ secrets/）から読み、値は出力しない。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from functools import cached_property
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from .config import Settings
from .credentials import CredentialStore
from .local_admin import read_local_admin_token
from .local_client import BackendError, LocalServerClient, default_url, is_loopback, server_is_alive
from .custom_models import MAX_CUSTOM_MODELS, MAX_DOWNLOAD_BYTES, CustomModelCatalog, CustomModelError, CustomModelResolution
from .model_manager import ModelOperationManager
from .models import (
    TERMINAL_MODEL_OPERATION_STATES,
    ModelOperationError,
    ModelRegistry,
    ModelRegistryError,
)
from .model_recommendations import recommendation_for
from .models.generation_defaults import normalize_base_model
from .store import Store

_HF_REF = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95})(?:@([A-Za-z0-9._/-]{1,128}))?$")
_CIVITAI_REF = re.compile(r"^civitai/([0-9]{1,12})(?:@([0-9]{1,12}))?$")
_CIVITAI_HOSTS = {"civitai.com", "www.civitai.com"}
_HF_HOSTS = {"huggingface.co", "www.huggingface.co"}


class RefError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Ref:
    source: str  # civitai / huggingface
    repo_id: str
    revision: str  # civitai は版の番号（無ければ main）


def parse_ref(text: str) -> Ref:
    """参照の文字列を (配布元, repo_id, revision) にする。形が合わなければ RefError。"""
    value = (text or "").strip()
    if not value:
        raise RefError("参照が空です")
    if "://" in value:
        url = urlparse(value)
        host = (url.hostname or "").lower()
        parts = [part for part in url.path.split("/") if part]
        if host in _CIVITAI_HOSTS:
            if len(parts) >= 2 and parts[0] == "models" and parts[1].isdigit():
                versions = parse_qs(url.query).get("modelVersionId", [])
                version = versions[0] if versions and versions[0].isdigit() else ""
                return Ref("civitai", f"civitai/{int(parts[1])}", version or "main")
            raise RefError("Civitai の URL は /models/<id> の形で指定してください")
        if host in _HF_HOSTS:
            if len(parts) >= 2:
                revision = parts[3] if len(parts) >= 4 and parts[2] in {"tree", "blob", "resolve"} else "main"
                return Ref("huggingface", f"{parts[0]}/{parts[1]}", revision)
            raise RefError("Hugging Face の URL は /<owner>/<repo> の形で指定してください")
        raise RefError("対応していない配布元の URL です")
    matched = _CIVITAI_REF.fullmatch(value)
    if matched:
        return Ref("civitai", f"civitai/{int(matched.group(1))}", matched.group(2) or "main")
    matched = _HF_REF.fullmatch(value)
    if matched and matched.group(1).split("/")[0] != "civitai":
        return Ref("huggingface", matched.group(1), matched.group(2) or "main")
    raise RefError("参照の形が正しくありません（civitai/<id>[@<version>]・URL・<owner>/<repo>[@<rev>]）")


@dataclass(slots=True)
class Outcome:
    ref: str
    status: str  # previewed / imported / already_installed / skipped / failed
    repo_id: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    code: str = ""
    message: str = ""

    def document(self) -> dict[str, Any]:
        return {
            "ref": self.ref, "status": self.status, "repo_id": self.repo_id,
            **({"code": self.code} if self.code else {}),
            **({"message": self.message} if self.message else {}),
            **self.detail,
        }


def _summary(resolution: CustomModelResolution) -> dict[str, Any]:
    base = str(resolution.runtime_options.get("base_model", ""))
    return {
        "asset_kind": resolution.asset_kind,
        "base_model": base,
        "family": normalize_base_model(base) if base else "",
        "license": resolution.license,
        "license_notice": resolution.license_notice,
        "gated": resolution.gated,
        "total_bytes": resolution.total_bytes,
        "revision": resolution.revision,
        "within_download_cap": resolution.within_download_cap,
        "usable_for_generation": resolution.usable_for_generation,
        "warnings": list(resolution.warnings),
        # おすすめの印（台帳）。商用可否は別の欄として必ず付ける。
        "recommendation": recommendation_for(
            resolution.repo_id, license_commercial_use=str(resolution.commercial_use or "check")
        ),
        "commercial_use": str(resolution.commercial_use or "check"),
    }


class Importer:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        poll_sec: float = 0.5,
        progress: Any = None,
        custom: CustomModelCatalog | None = None,
        store: Store | None = None,
        operations: ModelOperationManager | None = None,
    ):
        """custom / store / operations は、稼働中のサーバーが自分の部品を渡すときだけ使う。
        サーバーの中で動かすと、別 process で Store を開かずに済む（起動時の整理が走らない）。"""
        self.settings = settings
        self.poll_sec = poll_sec
        self.progress = progress or (lambda _text: None)
        self.credentials = CredentialStore(settings.data_dir / "secrets")
        self.custom = custom or CustomModelCatalog(
            settings.data_dir / "custom-models.json",
            transport=transport,
            max_download_bytes=MAX_DOWNLOAD_BYTES,
            credentials=self.credentials,
        )
        self.transport = transport
        if store is not None:
            self.__dict__["store"] = store
        if operations is not None:
            self.__dict__["operations"] = operations

    # 取り込むときだけ作る（dry-run は data dir に何も書かない）。
    @cached_property
    def store(self) -> Store:
        store = Store(self.settings.data_dir)
        store.initialize()
        return store

    @cached_property
    def operations(self) -> ModelOperationManager:
        return ModelOperationManager(
            self.store,
            model_manifest=self.settings.model_manifest,
            catalog_manifest=self.settings.model_catalog_manifest,
            model_store_root=self.settings.model_store_root,
            hf_home=self.settings.hf_home,
            transport=self.transport,
            custom_models=self.custom,
            credentials=self.credentials,
        )

    # 画面の installed_families と同じ判断（導入済みで壊れていない checkpoint の系統）。
    def _models(self) -> list[Any]:
        extra_models, extra_catalog, measurements = self.custom.overlay()
        return list(ModelRegistry.load(
            self.settings.model_manifest,
            hf_home=self.settings.hf_home,
            catalog_manifest=self.settings.model_catalog_manifest,
            model_store_root=self.settings.model_store_root,
            extra_models=extra_models, extra_catalog=extra_catalog, measurements=measurements,
        ).all())

    def models(self) -> list[Any]:
        """導入状態を含む一覧（読むだけ。`models evaluate` も同じ判断を使う）。"""
        return self._models()

    def installed_families(self) -> set[str]:
        try:
            models = self._models()
        except ModelRegistryError:
            return set()
        return {
            normalize_base_model(item.base_model)
            for item in models
            if item.installed and item.selectable and not item.is_lora and item.base_model
        } - {""}

    def is_installed(self, model_id: str) -> bool:
        try:
            return any(item.model_id == model_id and item.installed for item in self._models())
        except ModelRegistryError:
            return False

    async def import_one(self, text: str, *, accept: bool, name: str = "") -> Outcome:
        return await self._guarded(text, accept=accept, name=name, wait=True)

    async def begin_one(self, text: str, *, accept: bool, name: str = "") -> Outcome:
        """取得を始めるところまで。終わりは待たない（status=started の detail.operation_id を呼び側が追う）。"""
        return await self._guarded(text, accept=accept, name=name, wait=False)

    async def _guarded(self, text: str, *, accept: bool, name: str, wait: bool) -> Outcome:
        try:
            ref = parse_ref(text)
        except RefError as exc:
            return Outcome(text, "failed", code="ref_invalid", message=str(exc))
        try:
            return await self._import(text, ref, accept=accept, name=name, wait=wait)
        except (CustomModelError, ModelOperationError) as exc:
            return Outcome(text, "failed", ref.repo_id, code=getattr(exc, "code", "error"), message=str(exc)[:300])
        except (httpx.HTTPError, OSError, ValueError, ModelRegistryError) as exc:
            # 例外の文には鍵が入り得る経路が無いが、長さは切る。
            return Outcome(text, "failed", ref.repo_id, code="import_failed", message=str(exc)[:300])

    async def _import(self, text: str, ref: Ref, *, accept: bool, name: str, wait: bool = True) -> Outcome:
        resolution = await self.custom.resolve_source(ref.source, ref.repo_id, ref.revision)
        detail = _summary(resolution)
        if resolution.runtime_adapter == "lora.diffusers":
            report = await self.custom.lora_base_requirement(
                str(resolution.runtime_options.get("base_model", "")), self.installed_families()
            )
            detail["base_satisfied"] = bool(report["satisfied"])
            if report.get("no_base_yet") or report.get("manual_base"):
                detail["base_note"] = str(report.get("message") or "")
            elif not report["satisfied"]:
                candidate = report.get("candidate") if isinstance(report.get("candidate"), dict) else None
                detail["base_required"] = str((candidate or {}).get("repo_id") or "")
                return Outcome(
                    text, "skipped", resolution.repo_id, detail, "lora_base_required",
                    f"この LoRA の土台（{detail['base_model']}）が未導入です。"
                    "先に土台を取り込んでから、もう一度実行してください"
                    + (f"（候補 {detail['base_required']}）" if detail["base_required"] else ""),
                )
        if not resolution.within_download_cap:
            return Outcome(text, "failed", resolution.repo_id, detail, "custom_model_too_large",
                           "取り込み上限を超えています")
        if not accept:
            return Outcome(text, "previewed", resolution.repo_id, detail)
        legacy_id = resolution.repo_id.partition("@")[0] if "@" in resolution.repo_id else ""
        legacy_same = bool(legacy_id) and any(
            item.get("registry", {}).get("model_id") == legacy_id
            and item.get("registry", {}).get("revision") == resolution.revision
            for item in self.custom.entries()
        ) and self.is_installed(legacy_id)
        if self.is_installed(resolution.repo_id) or legacy_same:
            return Outcome(text, "already_installed", resolution.repo_id, detail)
        if len(self.custom.entries()) >= MAX_CUSTOM_MODELS and not any(
            item.get("registry", {}).get("model_id") == resolution.repo_id for item in self.custom.entries()
        ):
            return Outcome(text, "failed", resolution.repo_id, detail, "custom_model_limit",
                           "追加できるモデルの数を超えています")
        # 表示したライセンス文字列をそのまま承諾として渡す。
        entries = self.custom.add_bundle(((resolution, name, resolution.license),))
        model_id = entries[0]["registry"]["model_id"]
        try:
            catalog = self.operations.catalog()
        except ModelRegistryError:
            self.custom.remove(model_id)
            raise
        item = next((row for row in catalog["items"] if row["model_id"] == model_id), None)
        acceptance = item.get("license_acceptance_id") if isinstance(item, dict) else None
        try:
            operation = self.operations.install(model_id, license_acceptance=acceptance)
        except ModelOperationError as exc:
            if exc.code == "model_already_installed":
                return Outcome(text, "already_installed", resolution.repo_id, detail)
            raise
        if not wait:
            detail["operation_id"] = operation.id
            return Outcome(text, "started", resolution.repo_id, detail)
        last = None
        while True:
            current = self.store.get_model_operation(operation.id)
            observed = (current.state, current.bytes_done)
            if observed != last:
                self.progress(f"{resolution.repo_id} {current.state.value} {current.bytes_done}/{current.bytes_total}")
                last = observed
            if current.state in TERMINAL_MODEL_OPERATION_STATES:
                break
            await asyncio.sleep(self.poll_sec)
        detail["operation_state"] = current.state.value
        if current.state.value != "ready":
            return Outcome(text, "failed", resolution.repo_id, detail,
                           current.error_code or "model_download_failed", (current.error_message or "")[:300])
        return Outcome(text, "imported", resolution.repo_id, detail)


def build_settings(data_dir: str | None) -> Settings:
    """--data-dir が無ければ、serve と同じ解決（MEDIA_FORGE_DATA_DIR → 既定）。
    --data-dir を指定したときは、モデルの置き場も その下の models にする（隔離のため）。"""
    if data_dir:
        previous = {key: os.environ.get(key) for key in ("MEDIA_FORGE_DATA_DIR", "MEDIA_FORGE_MODEL_STORE_ROOT")}
        os.environ["MEDIA_FORGE_DATA_DIR"] = str(Path(data_dir).expanduser())
        os.environ.pop("MEDIA_FORGE_MODEL_STORE_ROOT", None)
        try:
            return Settings.from_env()
        finally:
            for key, old in previous.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
    return Settings.from_env()


async def run(
    refs: list[str], *, accept: bool, settings: Settings, name: str = "",
    transport: httpx.AsyncBaseTransport | None = None, poll_sec: float = 0.5, progress: Any = None,
    url: str | None = None, direct: bool = False,
    server_transport: httpx.AsyncBaseTransport | None = None, timeout_sec: float = 3600.0,
) -> list[Outcome]:
    """dry-run は data dir を開かずに調べるだけ。取り込み（accept）は、稼働中のサーバーへ頼む
    （別 process が Store を開くと、起動時の整理が稼働中の job を失敗にするため）。
    --direct は、サーバーが応答しない隔離 data dir 専用（応答するなら断る）。"""
    if accept and not direct:
        return await _run_on_server(
            refs, settings=settings, name=name, url=url or default_url(), poll_sec=poll_sec,
            progress=progress or (lambda _text: None), transport=server_transport, timeout_sec=timeout_sec,
        )
    if accept and direct and await server_is_alive(url or default_url(), server_transport):
        return [Outcome(text, "failed", code="server_running",
                        message="サーバーが応答しています。--direct は稼働中の data dir に使えません（--direct を外してください）")
                for text in refs]
    importer = Importer(settings, transport=transport, poll_sec=poll_sec, progress=progress)
    results: list[Outcome] = []
    for text in refs:
        # 1 件の失敗で残りを止めない。
        try:
            results.append(await importer.import_one(text, accept=accept, name=name))
        except Exception as exc:  # noqa: BLE001 - 件ごとの隔離境界
            results.append(Outcome(text, "failed", code="unexpected", message=type(exc).__name__))
    return results


_OUTCOME_KEYS = {"ref", "status", "repo_id", "code", "message"}


def _outcome_from(document: dict[str, Any]) -> Outcome:
    return Outcome(
        str(document.get("ref", "")), str(document.get("status", "failed")), str(document.get("repo_id", "")),
        {key: value for key, value in document.items() if key not in _OUTCOME_KEYS},
        str(document.get("code", "")), str(document.get("message", "")),
    )


async def _run_on_server(
    refs: list[str], *, settings: Settings, name: str, url: str, poll_sec: float, progress: Any,
    transport: httpx.AsyncBaseTransport | None, timeout_sec: float,
) -> list[Outcome]:
    token = read_local_admin_token(settings.data_dir)
    if not token:
        return [Outcome(text, "failed", code="local_admin_token_missing",
                        message="サーバーの鍵ファイルを読めません（サーバーが未起動・別の利用者・別の data dir）。"
                                "サーバーを止めた隔離 data dir なら --direct を使えます")
                for text in refs]
    server = LocalServerClient(url, token, transport=transport)
    results: list[Outcome] = []
    try:
        for text in refs:
            try:
                answer = await server.call("POST", "/local/v1/models/import", json={"ref": text, "name": name})
                outcome = _outcome_from(answer["outcome"])
                if outcome.status == "started":
                    outcome = await _follow(server, outcome, poll_sec=poll_sec, progress=progress, timeout_sec=timeout_sec)
                results.append(outcome)
            except BackendError as exc:
                results.append(Outcome(text, "failed", code=exc.code, message=str(exc)))
                if exc.code in {"server_unreachable", "local_admin_denied"}:
                    # 残りも同じ理由で落ちる。
                    results.extend(Outcome(rest, "failed", code=exc.code, message=str(exc))
                                   for rest in refs[len(results):])
                    break
    finally:
        await server.close()
    return results


async def _follow(server: LocalServerClient, outcome: Outcome, *, poll_sec: float, progress: Any,
                  timeout_sec: float) -> Outcome:
    operation_id = str(outcome.detail.get("operation_id", ""))
    deadline = time.monotonic() + timeout_sec
    last = None
    while True:
        current = (await server.call("GET", f"/local/v1/models/operations/{operation_id}"))["operation"]
        observed = (current["state"], current["bytes_done"])
        if observed != last:
            progress(f"{outcome.repo_id} {current['state']} {current['bytes_done']}/{current['bytes_total']}")
            last = observed
        if current["state"] in {"ready", "failed", "canceled"}:
            break
        if time.monotonic() > deadline:
            return Outcome(outcome.ref, "failed", outcome.repo_id, outcome.detail, "import_wait_timeout",
                           f"{timeout_sec:.0f} 秒待ちましたが終わっていません（サーバー側では続いています）")
        await asyncio.sleep(poll_sec)
    outcome.detail["operation_state"] = current["state"]
    if current["state"] != "ready":
        return Outcome(outcome.ref, "failed", outcome.repo_id, outcome.detail,
                       str(current.get("error_code") or "model_download_failed"),
                       str(current.get("error_message") or "")[:300])
    return Outcome(outcome.ref, "imported", outcome.repo_id, outcome.detail)


_COMMERCIAL_TEXT = {"allowed": "生成画像の商用可", "not_allowed": "非商用", "check": "要確認（配布元の条件を確かめる）"}


def _gib(size: int) -> str:
    return f"{size / 1024 ** 3:.2f} GiB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.1f} MiB"


def _text(outcome: Outcome) -> str:
    detail = outcome.detail
    head = f"[{outcome.status}] {outcome.ref}"
    lines = [head]
    if outcome.repo_id:
        lines.append(f"  id: {outcome.repo_id}")
    if detail:
        lines.append(
            f"  種類: {detail.get('asset_kind')}  系統: {detail.get('base_model') or '-'}"
            f"  大きさ: {_gib(int(detail.get('total_bytes', 0)))}"
        )
        lines.append(f"  ライセンス: {detail.get('license')}")
        recommendation = detail.get("recommendation") or {}
        if recommendation.get("level") in {"recommended", "not_recommended"}:
            mark = "おすすめ" if recommendation["level"] == "recommended" else "おすすめしない"
            lines.append(f"  {mark}: {recommendation.get('reason')}")
        lines.append(f"  商用: {_COMMERCIAL_TEXT.get(detail.get('commercial_use'), '要確認')}")
        lines.append(f"  {detail.get('license_notice')}")
        for warning in detail.get("warnings", []):
            lines.append(f"  注意: {warning}")
        if detail.get("base_note"):
            lines.append(f"  土台: {detail['base_note']}")
    if outcome.status == "previewed":
        lines.append("  取り込むには --accept-license を付けて実行してください（何も書いていません）")
    if outcome.message:
        lines.append(f"  {outcome.code}: {outcome.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, transport: httpx.AsyncBaseTransport | None = None,
         poll_sec: float = 0.5, server_transport: httpx.AsyncBaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mf.sh models import", description="Civitai / Hugging Face のモデル・LoRA を取り込む")
    parser.add_argument("refs", nargs="+", help="civitai/<id>[@<version>]・URL・<owner>/<repo>[@<rev>]")
    parser.add_argument("--accept-license", action="store_true",
                        help="表示したライセンスを承諾して取り込む（無ければ表示だけの dry-run）")
    parser.add_argument("--data-dir", default=None, help="data dir（既定は serve と同じ解決）")
    parser.add_argument("--json", action="store_true", dest="as_json", help="機械向けの出力")
    parser.add_argument("--name", default="", help="表示名（参照が 1 件のときだけ）")
    parser.add_argument("--url", default=default_url(), help="稼働中のサーバー（loopback のみ。取り込みはここへ頼む）")
    parser.add_argument("--direct", action="store_true",
                        help="サーバーを介さず別 process で取り込む（サーバーが止まっている隔離 data dir 用）")
    parser.add_argument("--timeout", type=float, default=3600.0, help="1 件あたりの待ち時間（秒）")
    args = parser.parse_args(argv)
    if not is_loopback(args.url):
        parser.error("--url は loopback（127.0.0.1・localhost）だけです")
    if args.name and len(args.refs) != 1:
        parser.error("--name は参照が 1 件のときだけ使えます")
    settings = build_settings(args.data_dir)
    progress = (lambda text: None) if args.as_json else (lambda text: print(f"  ... {text}", file=sys.stderr, flush=True))
    results = asyncio.run(run(
        args.refs, accept=args.accept_license, settings=settings, name=args.name,
        transport=transport, poll_sec=poll_sec, progress=progress,
        url=args.url, direct=args.direct, server_transport=server_transport, timeout_sec=args.timeout,
    ))
    failed = sum(1 for item in results if item.status == "failed")
    skipped = sum(1 for item in results if item.status == "skipped")
    succeeded = len(results) - failed - skipped
    if args.as_json:
        print(json.dumps({
            "dry_run": not args.accept_license,
            "results": [item.document() for item in results],
            "succeeded": succeeded, "skipped": skipped, "failed": failed,
        }, ensure_ascii=False, indent=2))
    else:
        for item in results:
            print(_text(item))
        mode = "dry-run" if not args.accept_license else "取り込み"
        print(f"\n{mode}: 成功 {succeeded} / 飛ばし {skipped} / 失敗 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
