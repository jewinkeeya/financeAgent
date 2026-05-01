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
def reporting_owner_review_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_report_owner_review_checklist_is_read_only_and_actionable() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_owner_review_checklist_is_read_only_and_actionable
    老板端复核 checklist 只能展示 checker 明细与处理动作，不能提供绕过 finalize 的能力。
    """
    client = TestClient(create_app())
    generated = client.post(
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
    assert generated.status_code == 200
    artifact_id = generated.json()["artifacts"][0]["id"]

    response = client.get(
        f"/api/reports/{artifact_id}/owner-review-checklist",
        headers=_auth_headers(actor_id="user_finance_1"),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["artifact_id"] == artifact_id
    assert payload["review_state"] in {"pending_review", "review_passed", "marked_undeliverable"}
    assert payload["can_finalize_override"] is False
    assert payload["items"]
    assert {
        "retry_generation",
        "mark_undeliverable",
        "contact_admin",
    } <= set(payload["available_actions"])
    assert all("bypass_finalize" not in item["available_actions"] for item in payload["items"])
