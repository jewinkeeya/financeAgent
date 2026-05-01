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
def reporting_owner_review_e2e_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = _seed_reporting_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    yield
    reset_engine_cache()


@pytest.mark.parametrize("requested_template", ["auto", "base"])
@pytest.mark.parametrize("report_type", ["pnl", "bilan"])
def test_reporting_owner_review_checklist_for_four_real_ledger_samples(
    report_type: str,
    requested_template: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_reporting_owner_review_checklist_for_four_real_ledger_samples
    FR / 法定模板两类 x 真实 ledger 样本要能返回三态老板端复核 checklist。
    """
    client = TestClient(create_app())
    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": report_type,
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": requested_template,
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )
    assert response.status_code == 200
    artifact_id = response.json()["artifacts"][0]["id"]

    checklist = client.get(
        f"/api/reports/{artifact_id}/owner-review-checklist",
        headers=_auth_headers(),
    )

    assert checklist.status_code == 200
    payload = checklist.json()
    assert payload["artifact_id"] == artifact_id
    assert payload["review_state"] in {"pending_review", "review_passed", "marked_undeliverable"}
    assert payload["checker_verdict"] in {"PASS", "WARN", "FAIL"}
    assert payload["items"]
