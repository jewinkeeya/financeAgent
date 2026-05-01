from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from tests.reportTest.test_reporting_api import (
    _auth_headers,
    _seed_reporting_runtime_db,
    _verifier_pass_decision,
)


@pytest.fixture(autouse=True)
def reporting_classification_refresh_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """构造“仅 classification fallback 可用”的报表样本。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=False,
        include_journal=False,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    monkeypatch.setattr(
        "keeya_api.application.classification.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_manual_classification_refreshes_affected_reporting_artifact() -> None:
    """修正分类后，命中期间内的定稿报表应自动生成新版本。"""

    client = TestClient(create_app())
    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )
    assert generate_response.status_code == 200
    original_artifact = generate_response.json()["artifacts"][0]
    assert original_artifact["version_no"] == 1
    assert original_artifact["snapshot_json"]["reports"]["pnl"]["net_income_minor"] == 105_000

    classify_response = client.put(
        "/api/transactions/txn_expense_1/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "706",
            "reasoning": "manual correction for reporting refresh",
            "apply_to_future": False,
        },
    )
    assert classify_response.status_code == 200
    refreshed_ids = classify_response.json()["refreshed_report_artifact_ids"]
    assert len(refreshed_ids) == 1

    list_response = client.get("/api/reports", headers=_auth_headers())
    assert list_response.status_code == 200
    list_payload = list_response.json()
    assert list_payload["total"] == 2
    refreshed_artifact = next(
        item["artifact"]
        for item in list_payload["items"]
        if item["artifact"]["id"] == refreshed_ids[0]
    )
    assert refreshed_artifact["version_no"] == 2
    assert refreshed_artifact["snapshot_json"]["reports"]["pnl"]["net_income_minor"] == 150_000
