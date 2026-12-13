"""Search and resolve models distributed by Civitai.

Civitai does not distribute diffusers repositories. One model version is one
``.safetensors`` file, and the file does not say which family it belongs to.
The site does say, as ``baseModel`` on the version, and that statement is what
Media Forge records and later hands to the single-file adapter.

Measured against the live API (2026-08-25):

* ``GET /api/v1/models`` needs no authorization
* a version's file carries ``sizeKB``, ``hashes.SHA256`` and ``downloadUrl``
* the download URL answers with a redirect to a signed URL — but only for a
  browser-shaped ``User-Agent``. The default one from an HTTP client is
  refused with 403, which looks like an authorization problem and is not.

Checkpoints and LoRAs are both searchable. A LoRA is not a model — it is
something laid on top of a checkpoint — so it carries its own base family and
its trigger words, and neither is optional: the wrong family will not load, and
a LoRA whose trigger word is missing from the prompt does nothing at all.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from .credentials import CredentialStore, token_for

CIVITAI_ORIGIN = "https://civitai.com"
# 既定の UA は 403 で弾かれる。認証の問題ではないので、鍵を求めない。
USER_AGENT = "MediaForge/1.0 (+https://github.com/souten-yd/ControlDeckMediaForge)"
SEARCH_LIMIT = 30
MAX_METADATA_BYTES = 4_000_000

# Civitai の sort 名。Media Forge 側の並び順から引く。
# Civitai の種別。LoRA は checkpoint と同じ endpoint で引ける。
MODEL_TYPES = {
    "checkpoint": "Checkpoint",
    "lora": "LORA",
    "vae": "VAE",
    "embedding": "TextualInversion",
}
# 版の応答が名乗る type（小文字）→ Media Forge の種別。LoCon / DoRA は LoRA の
# 一種として diffusers が同じ口で読める。表に無いものは "other" で保存し、
# 動かせないと状態で言う（拒否して取れなくしない）。
DECLARED_TYPES = {
    "checkpoint": "checkpoint",
    "lora": "lora", "locon": "lora", "dora": "lora",
    "vae": "vae",
    "textualinversion": "embedding",
}
DEFAULT_MODEL_TYPE = "checkpoint"

SORTS = {
    "downloads": "Most Downloaded",
    "likes": "Most Liked",
    "lastModified": "Newest",
    "createdAt": "Newest",
}


class CivitaiError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CivitaiFile:
    name: str
    size_bytes: int
    sha256: str
    download_url: str


@dataclass(frozen=True)
class CivitaiVersion:
    model_id: int
    version_id: int
    name: str
    base_model: str
    file: CivitaiFile
    model_type: str = DEFAULT_MODEL_TYPE
    trigger_words: tuple[str, ...] = ()
    # 画面に出す名前（版の名前ではなく、モデルの名前）。配布元が返さなければ空。
    model_name: str = ""
    # 生成した画像を商用に使えるか（allowed / not_allowed / check）。
    commercial_use: str = "check"
    nsfw: bool = False


def commercial_use_of(value: Any) -> str:
    """``allowCommercialUse`` から、生成した画像を商用に使えるかを読む。

    値は一覧（``["Image", "RentCivit", "Rent", "Sell"]`` の部分集合）か、古い形の
    1 語。``Image`` が「生成した画像を売ってよい」で、``Sell`` / ``Rent`` はモデル
    そのものの話なので数えない。配布元が何も言っていないときは「要確認」にする
    （許可とも禁止とも決めつけない）。
    """
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return "check"
    names = {str(item).strip().lower() for item in value if isinstance(item, str)}
    return "allowed" if "image" in names else "not_allowed"


PREVIEW_LIMIT = 3


def _preview_images(version: Any) -> list[str]:
    """配布元が返した作例のうち、全年齢の印（nsfwLevel 1）の静止画だけ。

    印が読めないものは出さない。URL は Civitai の https だけ（他所の URL を
    画面に読み込ませない）。
    """
    images = version.get("images") if isinstance(version, dict) else None
    if not isinstance(images, list):
        return []
    found: list[str] = []
    for item in images:
        if not isinstance(item, dict) or str(item.get("type") or "image") != "image":
            continue
        if item.get("nsfwLevel") != 1:
            continue
        url = str(item.get("url") or "")
        try:
            parsed = httpx.URL(url)
        except (httpx.InvalidURL, ValueError):
            continue
        host = parsed.host or ""
        if parsed.scheme != "https" or not (host == "civitai.com" or host.endswith(".civitai.com")):
            continue
        found.append(url)
        if len(found) >= PREVIEW_LIMIT:
            break
    return found


def _trigger_words(value: Any) -> list[str]:
    """``trainedWords``。1 つの文字列に複数まとめて書かれることがある。"""
    if not isinstance(value, list):
        return []
    words: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in words:
                words.append(cleaned[:80])
    return words[:12]


def repo_id_for(model_id: int) -> str:
    """Media Forge 内での識別子。

    Civitai は数字の id しか持たないので、名前は使わない。名前は作者が後から
    変えられるが、id は変わらない。来歴として意味を持つのは id の方である。
    """
    return f"civitai/{int(model_id)}"


def _client(
    transport: httpx.AsyncBaseTransport | None, timeout_sec: float, token: str = ""
) -> httpx.AsyncClient:
    headers = {"User-Agent": USER_AGENT}
    if token:
        # Civitai 自身の API にだけ付ける。この client は他の配布元へ使わない。
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout_sec,
        follow_redirects=True,
        headers=headers,
    )


def _checkpoint_file(files: Any) -> CivitaiFile | None:
    """その version の本体。VAE や設定ファイルは本体ではない。"""
    if not isinstance(files, list):
        return None
    for item in files:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        if str(item.get("type") or "") != "Model":
            continue
        if str(metadata.get("format") or "") != "SafeTensor":
            # pickle は読み込みが任意のコードを実行しうる。取り込まない。
            continue
        digest = str((item.get("hashes") or {}).get("SHA256") or "").lower()
        size_kb = item.get("sizeKB")
        url = str(item.get("downloadUrl") or "")
        if len(digest) != 64 or not isinstance(size_kb, (int, float)) or size_kb <= 0 or not url:
            continue
        return CivitaiFile(
            name=str(item.get("name") or "model.safetensors"),
            size_bytes=int(size_kb * 1024),
            sha256=digest,
            download_url=url,
        )
    return None


def _payload(response: httpx.Response) -> dict[str, Any]:
    if response.status_code in (401, 403):
        raise CivitaiError(
            "custom_model_access_denied",
            "この配布物は Civitai の許可が要ります。配布元で条件を確認してください",
        )
    if response.status_code == 404:
        raise CivitaiError("custom_model_not_found", "その model は見つかりませんでした")
    if response.status_code != 200:
        raise CivitaiError("custom_model_source_unreachable", "配布元に接続できませんでした")
    if len(response.content) > MAX_METADATA_BYTES:
        raise CivitaiError("custom_model_metadata_too_large", "モデル情報が大きすぎます")
    try:
        document = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise CivitaiError("custom_model_metadata_invalid", "応答を読み取れませんでした") from exc
    if not isinstance(document, dict):
        raise CivitaiError("custom_model_metadata_invalid", "応答を読み取れませんでした")
    return document


class CivitaiSource:
    """One distribution site, behind the same two calls as the other one."""

    kind = "civitai"

    def __init__(
        self,
        *,
        origin: str = CIVITAI_ORIGIN,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_sec: float = 20.0,
        credentials: CredentialStore | None = None,
    ):
        self.origin = origin.rstrip("/")
        self.transport = transport
        self.timeout_sec = timeout_sec
        self.credentials = credentials

    def _token(self) -> str:
        return token_for(self.credentials, "civitai")

    async def search(
        self,
        query: str,
        *,
        sort: str = "downloads",
        limit: int = SEARCH_LIMIT,
        model_type: str = DEFAULT_MODEL_TYPE,
        base_model: str = "",
        include_mature: bool = False,
    ) -> list[dict[str, Any]]:
        if model_type not in MODEL_TYPES:
            raise CivitaiError("custom_model_type_invalid", "種別の指定が正しくありません")
        params: dict[str, Any] = {
            "types": MODEL_TYPES[model_type],
            "sort": SORTS.get(sort, "Most Downloaded"),
            "limit": max(1, min(SEARCH_LIMIT, limit)),
            # 成人向けの印のものは、頼まれたときだけ配布元に返させる。
            "nsfw": "true" if include_mature else "false",
        }
        if base_model:
            params["baseModels"] = base_model
        if query.strip():
            params["query"] = query.strip()
        try:
            async with _client(self.transport, self.timeout_sec, self._token()) as client:
                response = await client.get(f"{self.origin}/api/v1/models", params=params)
        except httpx.HTTPError as exc:
            raise CivitaiError(
                "custom_model_source_unreachable", "配布元を検索できませんでした"
            ) from exc
        items = _payload(response).get("items")
        if not isinstance(items, list):
            raise CivitaiError("custom_model_metadata_invalid", "検索結果を読み取れませんでした")

        found: list[dict[str, Any]] = []
        for item in items[:SEARCH_LIMIT]:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, int) or isinstance(model_id, bool) or model_id <= 0:
                continue
            versions = item.get("modelVersions")
            version = versions[0] if isinstance(versions, list) and versions else {}
            if not isinstance(version, dict):
                continue
            checkpoint = _checkpoint_file(version.get("files"))
            if checkpoint is None:
                # SafeTensor の本体が無いものは取り込めない。並べても押せない。
                continue
            statistics = item.get("stats") if isinstance(item.get("stats"), dict) else {}
            tags = item.get("tags") if isinstance(item.get("tags"), list) else []
            found.append({
                "repo_id": repo_id_for(model_id),
                "display_name": str(item.get("name") or "")[:120],
                "author": str((item.get("creator") or {}).get("username") or ""),
                "downloads": int(statistics.get("downloadCount") or 0),
                "likes": int(statistics.get("thumbsUpCount") or 0),
                "last_modified": str(version.get("publishedAt") or ""),
                "pipeline_tag": "text-to-image",
                "library_name": "single-file",
                "gated": bool(item.get("nsfw")),
                "license": "配布元の表記に従う",
                "tags": [str(tag) for tag in tags[:24] if isinstance(tag, str)],
                "weight_bytes": checkpoint.size_bytes,
                "weight_precision": str(
                    ((version.get("files") or [{}])[0].get("metadata") or {}).get("fp") or ""
                ),
                # 取り込むときに要る。version を選び直させないための控え。
                "revision": str(version.get("id") or ""),
                "base_model": str(version.get("baseModel") or ""),
                "model_type": model_type,
                # 起動語を入れない LoRA は何も起こさない。候補の段階で見せる。
                "trigger_words": _trigger_words(version.get("trainedWords")),
                # 以下は画面のカード用（追加のみ）。
                "nsfw": bool(item.get("nsfw")),
                "commercial_use": commercial_use_of(item.get("allowCommercialUse")),
                "preview_images": _preview_images(version),
                "page_url": f"{CIVITAI_ORIGIN}/models/{model_id}",
            })
        return found

    async def version(self, model_id: int, version_id: int | None = None) -> CivitaiVersion:
        """Resolve one version, or the newest one when none is named."""
        declared_type = ""
        parent: Any = {}
        try:
            async with _client(self.transport, self.timeout_sec, self._token()) as client:
                if version_id is not None:
                    document = _payload(
                        await client.get(f"{self.origin}/api/v1/model-versions/{int(version_id)}")
                    )
                    # 版の応答は親を model として抱えている。
                    parent = document.get("model")
                    declared_type = str((parent or {}).get("type") or "")
                else:
                    model = _payload(await client.get(f"{self.origin}/api/v1/models/{int(model_id)}"))
                    # 一覧から取るときは、親の応答そのものが種別を持っている。
                    # 版の側には入っていないので、ここで拾わないと LoRA が
                    # checkpoint として取り込まれる。
                    declared_type = str(model.get("type") or "")
                    parent = model
                    versions = model.get("modelVersions")
                    if not isinstance(versions, list) or not versions:
                        raise CivitaiError("custom_model_not_found", "取り込める版がありません")
                    document = versions[0] if isinstance(versions[0], dict) else {}
        except httpx.HTTPError as exc:
            raise CivitaiError(
                "custom_model_source_unreachable", "モデル情報を取得できませんでした"
            ) from exc
        checkpoint = _checkpoint_file(document.get("files"))
        if checkpoint is None:
            raise CivitaiError(
                "custom_model_digest_missing",
                "SafeTensor 形式の本体と digest が配布元にありません。検証できないものは取り込めません",
            )
        base_model = str(document.get("baseModel") or "")
        resolved_type = DECLARED_TYPES.get(declared_type.lower(), "other" if declared_type else "checkpoint")
        if not base_model and resolved_type in ("checkpoint", "lora"):
            raise CivitaiError(
                "custom_model_family_unknown",
                "配布元がこの checkpoint の系統を示していません。どの pipeline で読むか決められません",
            )
        resolved_id = document.get("id")
        return CivitaiVersion(
            model_id=int(model_id),
            version_id=int(resolved_id) if isinstance(resolved_id, int) else int(version_id or 0),
            name=str(document.get("name") or "")[:120],
            base_model=base_model,
            file=checkpoint,
            model_type=resolved_type,
            trigger_words=tuple(_trigger_words(document.get("trainedWords"))),
            model_name=str((parent or {}).get("name") or "")[:120] if isinstance(parent, dict) else "",
            commercial_use=commercial_use_of(
                parent.get("allowCommercialUse") if isinstance(parent, dict) else None
            ),
            nsfw=bool(parent.get("nsfw")) if isinstance(parent, dict) else False,
        )

    async def model_of_version(self, version_id: int) -> int:
        """版の番号から、親のモデルの番号を引く（版の URL を貼られたとき）。"""
        try:
            async with _client(self.transport, self.timeout_sec, self._token()) as client:
                document = _payload(
                    await client.get(f"{self.origin}/api/v1/model-versions/{int(version_id)}")
                )
        except httpx.HTTPError as exc:
            raise CivitaiError(
                "custom_model_source_unreachable", "モデル情報を取得できませんでした"
            ) from exc
        model_id = document.get("modelId")
        if not isinstance(model_id, int) or isinstance(model_id, bool) or model_id <= 0:
            raise CivitaiError("custom_model_not_found", "その版の model が分かりませんでした")
        return model_id

    async def model_exists(self, model_id: int) -> bool:
        try:
            async with _client(self.transport, self.timeout_sec, self._token()) as client:
                _payload(await client.get(f"{self.origin}/api/v1/models/{int(model_id)}"))
        except CivitaiError as exc:
            if exc.code == "custom_model_not_found":
                return False
            raise
        except httpx.HTTPError as exc:
            raise CivitaiError(
                "custom_model_source_unreachable", "モデル情報を取得できませんでした"
            ) from exc
        return True


    async def base_candidate(self, base_model: str) -> dict[str, Any] | None:
        """その系統で最も使われている checkpoint を 1 つ。

        LoRA だけ落としても絵は作れない。載せる先が手元に無いとき、何を
        一緒に落とすことになるのかを、押す前に見せるために引く。
        """
        rows = await self.search("", limit=1, model_type="checkpoint", base_model=base_model)
        return rows[0] if rows else None
