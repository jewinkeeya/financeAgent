from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.routers.classification import router as classification_router
from migrations.schema import (
    approval_transaction_matches,
    reconciliation_allocations,
    transactions,
)
from tests.api.test_wave_b_classification import (
    _auth_headers,
    _seed_wave_b_db,
    _share_auth_headers,
)

app = FastAPI()
app.include_router(classification_router)


@pytest.fixture(autouse=True)
def reconciliation_workbench_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_b_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_reconciliation_workbench_lists_match_rows_with_linked_objects() -> None:
    """
    守护 Reconciliation 页面对象边界：
    列表行必须以 `approval_transaction_matches` 为主对象，同时只关联展示
    transactions / approval_tickets，不能再把 Reconciliation 做成交易列表筛选页。
    """

    client = TestClient(app)
    _insert_reconciliation_workbench_match()

    response = client.get(
        "/api/reconciliation/workbench?page=1&page_size=20",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["total"] == 1
    assert payload["items"][0]["match_id"] == "match_workbench_manual_1"
    assert payload["items"][0]["match_status"] == "multiple_candidates"
    assert payload["items"][0]["reconciliation_status"] == "Partial_Match"
    assert payload["items"][0]["approval"]["id"] == "approval_ticket_1"
    assert payload["items"][0]["approval"]["status"] == "approved"
    assert payload["items"][0]["transaction"]["id"] == "txn_telecom_1"
    assert payload["items"][0]["transaction"]["reconciliation_status"] == "Partial_Match"
    assert payload["items"][0]["allocation"]["allocation_group_id"] == (
        "allocation-group:manual:txn_telecom_1"
    )
    assert payload["items"][0]["allocation"]["line_count"] == 1
    assert payload["items"][0]["allocation"]["allocated_amount_minor"] == 12050


def test_reconciliation_workbench_summary_ignores_current_status_filter() -> None:
    """
    守护顶部统计卡口径：
    `total` 仍然服务当前筛选列表分页，但 `summary` 必须按整个
    `approval_transaction_matches` 工作台统计，不能随着 tab / page 改变。
    """

    client = TestClient(app)
    _insert_reconciliation_workbench_match()
    _insert_reconciliation_workbench_match(
        match_id="match_workbench_matched_1",
        approval_ticket_id="approval_ticket_2",
        transaction_id="txn_telecom_2",
        reconciliation_status="Matched",
        match_status="unique_match",
        transaction_reconciliation_status="Matched",
        allocation_id="allocation_workbench_matched_1",
        allocation_group_id="allocation-group:manual:txn_telecom_2",
        allocated_amount_minor=8800,
    )

    response = client.get(
        "/api/reconciliation/workbench?page=1&page_size=20&status=Partial_Match",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 1
    assert [item["match_id"] for item in payload["items"]] == ["match_workbench_manual_1"]
    assert payload["summary"] == {
        "matched": 1,
        "missing_approval": 0,
        "needs_action": 1,
        "partial": 1,
        "total": 2,
    }


def test_reconciliation_workbench_denies_share_sessions() -> None:
    client = TestClient(app)
    _insert_reconciliation_workbench_match()

    response = client.get(
        "/api/reconciliation/workbench",
        headers=_share_auth_headers(),
    )

    assert response.status_code == 403


def _insert_reconciliation_workbench_match(
    *,
    match_id: str = "match_workbench_manual_1",
    approval_ticket_id: str = "approval_ticket_1",
    transaction_id: str = "txn_telecom_1",
    reconciliation_status: str = "Partial_Match",
    match_status: str = "multiple_candidates",
    transaction_reconciliation_status: str = "Partial_Match",
    allocation_id: str = "allocation_workbench_manual_1",
    allocation_group_id: str = "allocation-group:manual:txn_telecom_1",
    allocated_amount_minor: int = 12050,
) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            transactions.update()
            .where(transactions.c.id == transaction_id)
            .values(reconciliation_status=transaction_reconciliation_status)
        )
        connection.execute(
            approval_transaction_matches.insert().values(
                id=match_id,
                company_id="company_demo",
                approval_ticket_id=approval_ticket_id,
                transaction_id=transaction_id,
                batch_id="batch_workbench_manual",
                match_status=match_status,
                reconciliation_status=reconciliation_status,
                score=72.5,
                match_confidence="medium",
                match_source="scoring_engine",
                candidate_rank=1,
                collision_group_key=f"collision:{transaction_id}",
                notes="Finance must confirm the approval-ticket and bank-line pairing.",
                created_at=datetime(2026, 4, 20, tzinfo=UTC),
                updated_at=datetime(2026, 4, 20, tzinfo=UTC),
            )
        )
        connection.execute(
            reconciliation_allocations.insert().values(
                id=allocation_id,
                allocation_group_id=allocation_group_id,
                company_id="company_demo",
                source_object_type="approval_ticket",
                source_object_id=approval_ticket_id,
                approval_ticket_id=approval_ticket_id,
                bank_transaction_id=transaction_id,
                allocated_amount_minor=allocated_amount_minor,
                currency="EUR",
                allocation_direction="outbound",
                allocated_pcg_code="626",
                allocation_basis="manual_review",
                match_mode="manual",
                match_evidence_json={"source": "workbench_test"},
                confidence=0.72,
                confirmed_by="user_finance_1",
                confirmed_at=datetime(2026, 4, 20, tzinfo=UTC),
                status="confirmed",
            )
        )
