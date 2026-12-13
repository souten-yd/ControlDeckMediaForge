"""おすすめの印（台帳 + 評価に合格した取り込み）。

目的: 台帳が追加のみで・形が正しく・商用可否がおすすめとは別の欄で必ず付くこと、
自動の印（評価に合格）が台帳より弱いこと、API の一覧に載ること。
根拠: 非商用のモデルを「おすすめ」だけで出すと、商用に使って規約違反になる。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediaforge.model_recommendations import (
    LEDGER_PATH,
    RecommendationLedgerError,
    parse_ledger,
    recommendation_for,
)

# 初版（2026-12-14）。追加のみ: ここに挙げた行が台帳から消えたり判定が変わったりしたら不合格。
FIRST_EDITION = {
    "black-forest-labs/FLUX.2-klein-4B": ("recommended", "allowed"),
    "civitai/2227157@2507250": ("recommended", "not_allowed"),
    "civitai/2227157": ("recommended", "not_allowed"),
    "civitai/2227157@2620506": ("recommended", "not_allowed"),
    "civitai/65423": ("not_recommended", "check"),
    "civitai/1151398": ("not_recommended", "check"),
    "civitai/1838077": ("not_recommended", "check"),
    "civitai/6888": ("not_recommended", "check"),
    "civitai/264505@2502961": ("not_recommended", "check"),
}


def ledger() -> dict:
    return parse_ledger(json.loads(LEDGER_PATH.read_text(encoding="utf-8")))


def test_the_first_edition_is_still_in_the_ledger_unchanged():
    current = ledger()
    for model_id, (verdict, commercial) in FIRST_EDITION.items():
        assert current[model_id]["verdict"] == verdict, model_id
        assert current[model_id]["commercial_use"] == commercial, model_id
        assert current[model_id]["reason"], model_id


def test_a_non_commercial_recommendation_always_carries_its_commercial_field():
    for model_id in ("civitai/2227157@2507250", "civitai/2227157@2620506"):
        result = recommendation_for(model_id)
        assert result["level"] == "recommended"
        assert result["commercial_use"] == "not_allowed"
        assert "非商用" in result["reason"]


def test_not_recommended_gives_a_reason_and_no_mark():
    result = recommendation_for("civitai/65423")
    assert result["level"] == "not_recommended"
    assert "端で切れる" in result["reason"]


def test_a_ledger_commercial_check_falls_back_to_the_license():
    result = recommendation_for("civitai/6888", license_commercial_use="allowed")
    assert result["commercial_use"] == "allowed"


def test_unknown_model_has_no_mark_but_still_a_commercial_field():
    result = recommendation_for("owner/unknown")
    assert result == {"level": "none", "source": "", "reason": "", "commercial_use": "check"}


def test_an_evaluated_import_is_marked_automatically_with_its_numbers():
    result = recommendation_for(
        "owner/mine", measured=True, imported=True,
        measured_vram_bytes=12 * 1024**3, measured_runtime_sec=20.0,
        license_commercial_use="allowed",
    )
    assert result["level"] == "recommended" and result["source"] == "evaluation"
    assert "12.0 GiB" in result["reason"] and result["commercial_use"] == "allowed"


def test_shipped_models_and_unmeasured_imports_get_no_automatic_mark():
    assert recommendation_for("owner/mine", measured=True, imported=False)["level"] == "none"
    assert recommendation_for("owner/mine", measured=False, imported=True)["level"] == "none"


def test_the_ledger_wins_over_the_automatic_mark():
    rows = {"owner/mine": {
        "model_id": "owner/mine", "verdict": "not_recommended", "reason": "崩れる",
        "commercial_use": "check", "evaluated_on": "2026-12-14",
    }}
    result = recommendation_for("owner/mine", measured=True, imported=True, ledger=rows)
    assert result["level"] == "not_recommended" and result["source"] == "ledger"


def row(**overrides):
    value = {"model_id": "a/b", "verdict": "recommended", "reason": "r", "commercial_use": "allowed",
             "evaluated_on": "2026-12-14"}
    value.update(overrides)
    return value


def test_a_newer_row_for_the_same_model_wins():
    parsed = parse_ledger({"schema_version": 1, "entries": [
        row(verdict="recommended", evaluated_on="2026-12-14"),
        row(verdict="not_recommended", evaluated_on="2027-01-05"),
    ]})
    assert parsed["a/b"]["verdict"] == "not_recommended"


@pytest.mark.parametrize("document", [
    {"schema_version": 2, "entries": []},
    {"schema_version": 1, "entries": [row(verdict="great")]},
    {"schema_version": 1, "entries": [row(commercial_use="yes")]},
    {"schema_version": 1, "entries": [row(extra="x")]},
    {"schema_version": 1, "entries": [row(reason="")]},
    {"schema_version": 1, "entries": [row(), row()]},
    {"schema_version": 1, "entries": "x"},
])
def test_a_bad_ledger_is_refused(document):
    with pytest.raises(RecommendationLedgerError):
        parse_ledger(document)


def test_the_models_api_lists_the_recommendation(client):
    items = client.get("/api/v1/models").json()["items"] if "items" in client.get("/api/v1/models").json() else client.get("/api/v1/models").json()
    rows = items if isinstance(items, list) else items.get("items", [])
    assert rows, "no models listed"
    for item in rows:
        assert set(item["recommendation"]) == {"level", "source", "reason", "commercial_use"}
        assert "usable_unevaluated" in item
