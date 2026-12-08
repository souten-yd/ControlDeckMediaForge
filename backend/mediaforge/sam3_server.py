"""sam3-server（sam3.cpp）を、1 回の検出のあいだだけ子プロセスで起動する。

loopback（127.0.0.1）・空きポート・CPU だけ（`--nogpu`）・起動と寿命の時間上限。使い終わったら（例外でも）止める。
常駐させない: 重みを読んだまま RAM（約 1GB）を占有し続けないため。起動は 10〜15 秒、検出は 1 枚約 17 秒（CPU 4 スレッド）。
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from .sprite_mask import MaskError, detect

STARTUP_TIMEOUT_SEC = 120.0
LIFETIME_SEC = 1800.0  # 1 回の使用の上限。超えたら強制的に止める


class Sam3ServerError(MaskError):
    pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Sam3Server:
    def __init__(self, server: Path, weights: Path, *, threads: int = 4,
                 startup_timeout: float = STARTUP_TIMEOUT_SEC, lifetime: float = LIFETIME_SEC):
        self.server, self.weights, self.threads = server, weights, threads
        self.startup_timeout, self.lifetime = startup_timeout, lifetime
        self.port = 0
        self._process: subprocess.Popen[bytes] | None = None
        self._reaper: threading.Timer | None = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "Sam3Server":
        self.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self.stop()

    def start(self) -> None:
        if not self.server.is_file() or not self.weights.is_file():
            raise Sam3ServerError("sam3_runtime_missing", "SAM 3 が入っていない（./mf.sh sam3 build か画面から入れる）")
        self.port = _free_port()
        try:
            process = self._process = subprocess.Popen(
                [str(self.server), "-m", str(self.weights), "--nogpu", "--no-webui", "--host", "127.0.0.1",
                 "--port", str(self.port), "-t", str(self.threads)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, start_new_session=True,
                preexec_fn=lambda: os.nice(5))
        except OSError as exc:
            raise Sam3ServerError("sam3_start_failed", f"sam3-server を起動できない: {exc}") from exc
        self._reaper = threading.Timer(self.lifetime, self.stop)
        self._reaper.daemon = True
        self._reaper.start()
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:  # 寿命の上限で止められた場合もここへ来る
                self.stop()
                raise Sam3ServerError("sam3_start_failed", "sam3-server が起動の途中で終わった")
            try:
                with urllib.request.urlopen(self.endpoint + "/health", timeout=2) as reply:  # noqa: S310 - loopback
                    if reply.status == 200:
                        return
            except OSError:
                time.sleep(0.5)
        self.stop()
        raise Sam3ServerError("sam3_start_timeout", "sam3-server が時間内に起動しなかった")

    def stop(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)

    def detect(self, image_path: str, text_prompt: str, *, score_threshold: float = 0.3) -> list[dict[str, Any]]:
        return detect(image_path, text_prompt, endpoint=self.endpoint, score_threshold=score_threshold)
