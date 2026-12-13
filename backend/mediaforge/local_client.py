"""稼働中のサーバーの /local/v1 を呼ぶ側（`models import` / `models evaluate` の CLI が共有）。

別 process で data dir を開かず、サーバーに頼むための部品。鍵は data dir の secrets/ から読む
（local_admin.py）。接続先は loopback だけ。
"""

from __future__ import annotations

import os
from typing import Any

import httpx


class BackendError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def default_url() -> str:
    return f"http://127.0.0.1:{os.environ.get('MEDIA_FORGE_PORT', '9130')}"


def is_loopback(url: str) -> bool:
    return (httpx.URL(url).host or "").lower() in {"127.0.0.1", "localhost", "::1"}


class LocalServerClient:
    def __init__(self, url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/"), transport=transport, timeout=60.0,
            headers={"Authorization": f"Bearer {token}"}, follow_redirects=False,
        )

    async def call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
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
            raise BackendError(
                str(detail.get("code") or "request_failed"),
                str(detail.get("message") or response.status_code)[:300],
            )
        return document

    async def close(self) -> None:
        await self.client.aclose()


async def server_is_alive(url: str, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """このサーバーが応答するか。応答するなら、同じ data dir を別 process で開いてはいけない。"""
    try:
        async with httpx.AsyncClient(timeout=2.0, transport=transport) as probe:
            await probe.get(url.rstrip("/") + "/health")
        return True
    except httpx.HTTPError:
        return False
