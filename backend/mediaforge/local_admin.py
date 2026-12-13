"""同じ機械の CLI が、稼働中のサーバーへ頼みごとをするための鍵。

`./mf.sh models evaluate` は評価を別 process では行わず、稼働中のサーバーへ頼む。
別 process が本番の data dir を開くと Store の起動時の整理（実行中 job の失敗化・
評価 operation の失敗化）が走り、動いている仕事を壊すため。

頼む口（/local/v1/...）は、ControlDeck の Host 認証とは別の門で守る。ControlDeck の中継も
127.0.0.1 から来るので接続元だけでは見分けられない。data dir の secrets/ に置いた
0600 の鍵ファイルを読めること（= このサービスを動かしている利用者であること）を要る。
鍵はサービスの起動のたびに作り直す。値はログ・API 応答・エラー文に出さない。
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

LOCAL_ADMIN_TOKEN_NAME = "local_admin_token"


class LocalAdminToken:
    def __init__(self, path: Path):
        self.path = path
        self._value = ""

    def ensure(self) -> None:
        """起動時に新しい鍵を書く。親は 0700・ファイルは 0600。symlink は辿らない。"""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        value = secrets.token_urlsafe(32)
        temporary = self.path.with_name(self.path.name + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(value)
        temporary.chmod(0o600)
        temporary.replace(self.path)
        self._value = value

    def matches(self, presented: str) -> bool:
        return bool(self._value) and bool(presented) and hmac.compare_digest(
            presented.encode("utf-8"), self._value.encode("utf-8")
        )


def read_local_admin_token(data_dir: Path) -> str:
    """CLI 側。読めなければ空文字（サービスが動いていないか、別の利用者）。"""
    path = data_dir / "secrets" / LOCAL_ADMIN_TOKEN_NAME
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
