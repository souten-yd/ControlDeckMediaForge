"""配布元の鍵（Civitai・Hugging Face）の保管。

鍵は data dir の下の専用ファイル（secrets/<名前>_token、権限 0600、親 0700）にだけ
置く。DB・preferences・記録・エラー文・API 応答には出さない。画面と API が知って
よいのは「設定済みかどうか」だけで、値は書き込みの入口でしか受け取らない。

環境変数（CIVITAI_TOKEN / HF_TOKEN）があれば、そちらを優先する。運用者が
明示した値を、画面の保存が黙って上書きしないため。

鍵は、その配布元にしか送らない。ここは値を返すだけで、どこへ送るかは
呼び出し側（model_manager・civitai・custom_models）が配布元ごとに決める。
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

# 画面の名前 → 環境変数。ここに無い名前は受け付けない（任意のファイル名を作らせない）。
TOKEN_NAMES: dict[str, str] = {
    "civitai": "CIVITAI_TOKEN",
    "huggingface": "HF_TOKEN",
}
# 実際の鍵は英数字と一部の記号だけ。空白・改行・制御文字は header の
# 注入に使えるので、形の段階で断る。
_TOKEN_SHAPE = re.compile(r"^[A-Za-z0-9._~+/=-]{8,512}$")


class CredentialError(ValueError):
    """理由の符号と固定の文だけを持つ。鍵の値は決して含めない。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class CredentialStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def _path(self, name: str) -> Path:
        if name not in TOKEN_NAMES:
            raise CredentialError("credential_name_invalid", "鍵の種類が正しくありません")
        return self.directory / f"{name}_token"

    def _file_value(self, name: str) -> str:
        try:
            path = self._path(name)
            if path.is_symlink() or not path.is_file():
                return ""
            return path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""

    def get(self, name: str) -> str:
        """送信用の値。env が先、無ければファイル。無ければ空文字。"""
        if name not in TOKEN_NAMES:
            raise CredentialError("credential_name_invalid", "鍵の種類が正しくありません")
        value = os.environ.get(TOKEN_NAMES[name], "").strip()
        return value or self._file_value(name)

    def configured(self, name: str) -> bool:
        return bool(self.get(name))

    def status(self) -> dict[str, dict[str, bool]]:
        """画面・API へ返す形。値も出所も含めない。"""
        return {name: {"configured": self.configured(name)} for name in TOKEN_NAMES}

    def set(self, name: str, value: object) -> None:
        path = self._path(name)
        if not isinstance(value, str) or _TOKEN_SHAPE.fullmatch(value.strip()) is None:
            # 値の一部も文に入れない。
            raise CredentialError("credential_value_invalid", "鍵の形式が正しくありません")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.chmod(0o700)
        descriptor, temporary = tempfile.mkstemp(dir=self.directory, prefix=".tmp-")
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(value.strip())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)


def token_for(store: "CredentialStore | None", name: str) -> str:
    """store が無い構成（試験・単体の部品）でも env の鍵は効く。"""
    if store is not None:
        return store.get(name)
    return os.environ.get(TOKEN_NAMES[name], "").strip()
