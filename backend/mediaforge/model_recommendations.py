"""モデル・LoRA の「おすすめ」。出どころは 2 つで、表示の仕組みは 1 つ。

(a) 製品の「評価」に合格して実測が付いたもの（自動）。reason に実測値を入れる。
(b) 司令塔の比較評価の結果を書いた台帳（config/model-recommendations.json）。
    追加のみ。同じ model_id に複数の行があれば evaluated_on が新しい行が勝つ。
    台帳は (a) より優先する（人が比べた結果のほうが強い根拠）。

返す形（全モデルで同じ。画面・API・agent・CLI が同じものを読む）:
  {"level": "recommended" | "not_recommended" | "none",
   "source": "ledger" | "evaluation" | "",
   "reason": "短い文（何に向くか・根拠）",
   "commercial_use": "allowed" | "not_allowed" | "check"}
commercial_use はおすすめとは別の欄で、非商用を「おすすめ」だけで出さないために必ず付ける。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import REPOSITORY_ROOT

# 配布物（PyInstaller）では _MEIPASS の下にある。__file__ から辿ると見つからず、
# 0.37.2 の本番で台帳が空になっていた。
LEDGER_PATH = REPOSITORY_ROOT / "config" / "model-recommendations.json"
VERDICTS = ("recommended", "not_recommended")
COMMERCIAL = ("allowed", "not_allowed", "check")


class RecommendationLedgerError(ValueError):
    pass


def parse_ledger(document: Any) -> dict[str, dict[str, str]]:
    """台帳を検証して model_id → 行（新しい evaluated_on が勝つ）にする。"""
    if not isinstance(document, dict) or document.get("schema_version") != 1:
        raise RecommendationLedgerError("recommendation ledger schema_version must be 1")
    rows = document.get("entries")
    if not isinstance(rows, list):
        raise RecommendationLedgerError("recommendation ledger entries must be a list")
    best: dict[str, dict[str, str]] = {}
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"model_id", "verdict", "reason", "commercial_use", "evaluated_on"}:
            raise RecommendationLedgerError("recommendation ledger entry fields are invalid")
        if any(not isinstance(value, str) or not value for value in row.values()):
            raise RecommendationLedgerError("recommendation ledger entry values must be non-empty strings")
        if row["verdict"] not in VERDICTS or row["commercial_use"] not in COMMERCIAL:
            raise RecommendationLedgerError("recommendation ledger verdict or commercial_use is invalid")
        key = (row["model_id"], row["evaluated_on"])
        if key in seen:
            raise RecommendationLedgerError("recommendation ledger has a duplicate entry")
        seen.add(key)
        current = best.get(row["model_id"])
        if current is None or row["evaluated_on"] > current["evaluated_on"]:
            best[row["model_id"]] = dict(row)
    return best


@lru_cache(maxsize=1)
def _ledger() -> dict[str, dict[str, str]]:
    try:
        return parse_ledger(json.loads(LEDGER_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        # 台帳が読めなくても製品は止めない（おすすめが無くなるだけ）。
        return {}


def none_recommendation(commercial_use: str = "check") -> dict[str, str]:
    return {"level": "none", "source": "", "reason": "", "commercial_use": commercial_use}


def recommendation_for(
    model_id: str,
    *,
    measured: bool = False,
    measured_vram_bytes: int | None = None,
    measured_runtime_sec: float | None = None,
    imported: bool = False,
    license_commercial_use: str = "check",
    ledger: dict[str, dict[str, str]] | None = None,
) -> dict[str, str]:
    """台帳 → 自動（評価に合格した取り込み）の順。どちらも無ければ level は none。

    imported は利用者が取り込んだ（family=custom）モデル。出荷のモデルは、既存の
    「おすすめ」（実測済み・利用可）の規則を画面が持つので、ここでは自動の印を付けない。
    """
    entries = _ledger() if ledger is None else ledger
    row = entries.get(model_id)
    if row is not None:
        return {
            "level": row["verdict"], "source": "ledger", "reason": row["reason"],
            # 台帳が「要確認」のとき、ライセンス表記から分かる値があればそれを使う。
            "commercial_use": row["commercial_use"] if row["commercial_use"] != "check" else license_commercial_use,
        }
    if imported and measured:
        facts = []
        if measured_vram_bytes:
            facts.append(f"VRAM {measured_vram_bytes / 1024 ** 3:.1f} GiB")
        if measured_runtime_sec:
            facts.append(f"{measured_runtime_sec:.0f} 秒")
        return {
            "level": "recommended", "source": "evaluation",
            "reason": "評価に合格（実測 " + " / ".join(facts) + "）" if facts else "評価に合格",
            "commercial_use": license_commercial_use,
        }
    return none_recommendation(license_commercial_use)


def recommendation_of(model: Any, *, ledger: dict[str, dict[str, str]] | None = None) -> dict[str, str]:
    """ModelDescriptor から。ライセンス文字列から商用可否の既定を読む。"""
    from .custom_models import license_commercial_use

    return recommendation_for(
        model.model_id,
        measured=model.measurement_confidence == "measured" and model.state.value == "available",
        measured_vram_bytes=model.measured_vram_bytes,
        measured_runtime_sec=model.measured_runtime_sec,
        imported=model.family == "custom",
        license_commercial_use=license_commercial_use(model.license),
        ledger=ledger,
    )
