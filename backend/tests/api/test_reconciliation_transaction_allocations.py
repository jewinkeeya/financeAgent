from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from keeya_api.auth.dependencies import authorize_secondary_access
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.routers.classification import router as classification_router
from migrations.schema import (
    approval_action_logs,
    approval_tickets,
    invoices,
    reconciliation_allocations,
    source_files,
    transactions,
)
from tests.api.test_wave_b_classification import (
    _auth_headers,
    _owner_auth_headers,
    _seed_wave_b_db,
    _share_auth_headers,
    _verifier_pass_decision,
)

app = FastAPI()
app.include_router(classification_router)


@pytest.fixture(autouse=True)
def reconciliation_transaction_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_b_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    monkeypatch.setattr(
        "keeya_api.application.classification.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_get_transaction_allocation_draft_returns_existing_lines_and_candidates() -> None:
    client = TestClient(app)
    _insert_closed_ticket("approval_closed_ok", terminal_decision="approved")
    _insert_closed_ticket("approval_closed_rejected", terminal_decision="rejected")
    _insert_active_allocation(
        allocation_id="allocation_existing_txn_1",
        allocation_group_id="allocation-group:manual:txn_telecom_1",
        approval_ticket_id="approval_ticket_1",
        bank_transaction_id="txn_telecom_1",
        amount_minor=12050,
    )

    response = client.get(
        "/api/reconciliation/transactions/txn_telecom_1/allocation-draft",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["transaction_id"] == "txn_telecom_1"
    assert payload["allocation_group_id"] == "allocation-group:manual:txn_telecom_1"
    assert [line["source_object_id"] for line in payload["existing_lines"]] == [
        "approval_ticket_1"
    ]
    candidate_ids = {item["approval_ticket_id"] for item in payload["candidates"]}
    assert "approval_ticket_2" in candidate_ids
    assert "approval_closed_ok" in candidate_ids
    assert "approval_ticket_1" not in candidate_ids
    assert "approval_closed_rejected" not in candidate_ids


def test_transaction_allocation_draft_and_save_support_voucher_level_pcg() -> None:
    """
    守护交易详情抽屉的凭证级人工接入：
    - draft 候选必须带审批单下的 voucher_lines；
    - 用户保存时可以逐凭证提交金额与 PCG；
    - 落库后的正式 allocation line 保留 invoice/source_line/allocated_pcg_code。
    """

    client = TestClient(app)
    _insert_approval_with_two_confirmed_vouchers()

    draft_response = client.get(
        "/api/reconciliation/transactions/txn_telecom_1/allocation-draft",
        headers=_auth_headers(),
    )

    assert draft_response.status_code == 200
    candidate = next(
        item
        for item in draft_response.json()["candidates"]
        if item["approval_ticket_id"] == "approval_ticket_manual_vouchers"
    )
    assert [line["invoice_id"] for line in candidate["voucher_lines"]] == [
        "invoice_manual_voucher_a",
        "invoice_manual_voucher_b",
    ]
    assert [line["suggested_pcg_code"] for line in candidate["voucher_lines"]] == [
        "626",
        "627",
    ]

    save_response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Finance split one bank line by OCR voucher evidence.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_manual_vouchers",
                    "bank_transaction_id": "txn_telecom_1",
                    "source_line_id": "invoice_manual_voucher_a",
                    "invoice_id": "invoice_manual_voucher_a",
                    "source_file_id": "source_manual_voucher_a",
                    "allocated_amount_minor": 5000,
                    "allocated_pcg_code": "626",
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                },
                {
                    "approval_ticket_id": "approval_ticket_manual_vouchers",
                    "bank_transaction_id": "txn_telecom_1",
                    "source_line_id": "invoice_manual_voucher_b",
                    "invoice_id": "invoice_manual_voucher_b",
                    "source_file_id": "source_manual_voucher_b",
                    "allocated_amount_minor": 7050,
                    "allocated_pcg_code": "627",
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                },
            ],
        },
    )

    assert save_response.status_code == 200
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(reconciliation_allocations)
                .where(
                    reconciliation_allocations.c.source_object_id
                    == "approval_ticket_manual_vouchers"
                )
                .order_by(reconciliation_allocations.c.source_line_id.asc())
            )
            .mappings()
            .all()
        )

    assert [row["source_line_id"] for row in rows] == [
        "invoice_manual_voucher_a",
        "invoice_manual_voucher_b",
    ]
    assert [row["allocated_pcg_code"] for row in rows] == ["626", "627"]


def test_put_transaction_allocations_requires_pcg_for_voucher_level_line() -> None:
    """
    守护“分摊行 PCG 是最终过账科目”的边界：
    一旦用户提交的是凭证级 allocation line，后端必须要求明确的 `allocated_pcg_code`，
    不能回退到审批单级默认分类或银行流水级 classification 悄悄替代。
    """

    client = TestClient(app)
    _insert_approval_with_two_confirmed_vouchers()

    response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Attempt voucher-level allocation without final PCG.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_manual_vouchers",
                    "bank_transaction_id": "txn_telecom_1",
                    "source_line_id": "invoice_manual_voucher_a",
                    "invoice_id": "invoice_manual_voucher_a",
                    "source_file_id": "source_manual_voucher_a",
                    "allocated_amount_minor": 5000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                }
            ],
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "allocated_pcg_code required for voucher-level allocation"
    )


def test_voucher_pcg_apply_to_future_writes_rule_and_prefills_future_draft(
    tmp_path: Path,
) -> None:
    """
    守护用户刚确认的边界：这里记忆的是“凭证旁手工选择的 PCG 科目”，不是金额分摊方式。
    只有用户逐凭证勾选 `apply_pcg_to_future` 后，后端才把该凭证特征沉淀为 rule memory；
    后续相似凭证 draft 只预填 PCG，金额仍按 OCR/审批金额重新计算。
    """

    client = TestClient(app)
    _insert_approval_with_two_confirmed_vouchers()

    save_response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": (
                "Office connectivity vouchers should post to bank-fee PCG in this company."
            ),
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_manual_vouchers",
                    "bank_transaction_id": "txn_telecom_1",
                    "source_line_id": "invoice_manual_voucher_a",
                    "invoice_id": "invoice_manual_voucher_a",
                    "source_file_id": "source_manual_voucher_a",
                    "allocated_amount_minor": 5000,
                    "allocated_pcg_code": "627",
                    "apply_pcg_to_future": True,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                },
                {
                    "approval_ticket_id": "approval_ticket_manual_vouchers",
                    "bank_transaction_id": "txn_telecom_1",
                    "source_line_id": "invoice_manual_voucher_b",
                    "invoice_id": "invoice_manual_voucher_b",
                    "source_file_id": "source_manual_voucher_b",
                    "allocated_amount_minor": 7050,
                    "allocated_pcg_code": "626",
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                },
            ],
        },
    )

    assert save_response.status_code == 200
    rules_dir = tmp_path / "memory-runtime" / "companies" / "company_demo" / "topics" / "rules"
    rule_files = sorted(rules_dir.glob("*.md"))
    assert len(rule_files) == 1
    rule_contents = rule_files[0].read_text(encoding="utf-8")
    assert "source: manual_allocation_voucher_pcg" in rule_contents
    assert "MANUAL SPLIT SUPPLIER" in rule_contents
    assert "OFFICE CONNECTIVITY PACKAGE" in rule_contents
    assert "pcg_code: 627" in rule_contents
    assert "apply_to_future: true" in rule_contents

    _insert_approval_with_two_confirmed_vouchers(
        ticket_id="approval_ticket_manual_vouchers_future",
        invoice_a_id="invoice_manual_voucher_future_a",
        invoice_b_id="invoice_manual_voucher_future_b",
        source_a_id="source_manual_voucher_future_a",
        source_b_id="source_manual_voucher_future_b",
        external_reference="MANUAL-SPLIT-002",
        suggested_pcg_codes=("626", "626"),
    )

    draft_response = client.get(
        "/api/reconciliation/transactions/txn_telecom_1/allocation-draft",
        headers=_auth_headers(),
    )

    assert draft_response.status_code == 200
    future_candidate = next(
        item
        for item in draft_response.json()["candidates"]
        if item["approval_ticket_id"] == "approval_ticket_manual_vouchers_future"
    )
    suggestions_by_invoice = {
        line["invoice_id"]: line["suggested_pcg_code"]
        for line in future_candidate["voucher_lines"]
    }
    assert suggestions_by_invoice == {
        "invoice_manual_voucher_future_a": "627",
        "invoice_manual_voucher_future_b": "626",
    }


def test_put_transaction_allocations_cancels_removed_current_transaction_line() -> None:
    client = TestClient(app)
    _insert_active_allocation(
        allocation_id="allocation_existing_txn_1",
        allocation_group_id="allocation-group:manual:txn_telecom_1",
        approval_ticket_id="approval_ticket_1",
        bank_transaction_id="txn_telecom_1",
        amount_minor=12050,
    )

    response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Finance replaced the selected approval after review.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_2",
                    "bank_transaction_id": "txn_telecom_1",
                    "allocated_amount_minor": 8800,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                }
            ],
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["allocation_group_id"] == "allocation-group:manual:txn_telecom_1"
    assert {item["source_object_id"] for item in payload["items"]} == {"approval_ticket_2"}

    with get_engine().begin() as connection:
        removed_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.id == "allocation_existing_txn_1"
                )
            )
            .mappings()
            .one()
        )
    assert removed_row["status"] == "cancelled"


def test_put_transaction_allocations_allows_removing_the_last_line() -> None:
    client = TestClient(app)
    _insert_active_allocation(
        allocation_id="allocation_existing_txn_1",
        allocation_group_id="allocation-group:manual:txn_telecom_1",
        approval_ticket_id="approval_ticket_1",
        bank_transaction_id="txn_telecom_1",
        amount_minor=12050,
    )

    response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Finance removed the only selected approval.",
            "lines": [],
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["allocation_group_id"] == "allocation-group:manual:txn_telecom_1"
    assert payload["items"] == []
    assert payload["status"] == "cancelled"

    with get_engine().begin() as connection:
        removed_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.id == "allocation_existing_txn_1"
                )
            )
            .mappings()
            .one()
        )
    assert removed_row["status"] == "cancelled"


def test_put_transaction_allocations_rejects_path_mismatch_and_stale_candidate() -> None:
    client = TestClient(app)
    mismatch_response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Attempt to bind another transaction from this drawer.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_2",
                    "bank_transaction_id": "txn_telecom_2",
                    "allocated_amount_minor": 8800,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                }
            ],
        },
    )

    assert mismatch_response.status_code == 422

    _insert_active_allocation(
        allocation_id="allocation_other_txn_2",
        allocation_group_id="allocation-group:manual:txn_telecom_2",
        approval_ticket_id="approval_ticket_2",
        bank_transaction_id="txn_telecom_2",
        amount_minor=8800,
    )
    stale_response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Candidate was allocated by another review before submit.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_2",
                    "bank_transaction_id": "txn_telecom_1",
                    "allocated_amount_minor": 8800,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                }
            ],
        },
    )

    assert stale_response.status_code == 409


def test_put_transaction_allocations_rejects_wrong_direction_approval_type() -> None:
    client = TestClient(app)
    _insert_approved_ticket(
        "approval_inbound_for_outbound_txn",
        amount_minor=12050,
        ticket_type="customer_collection",
    )

    response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Attempt to allocate an inbound approval to an outbound transaction.",
            "lines": [
                {
                    "approval_ticket_id": "approval_inbound_for_outbound_txn",
                    "bank_transaction_id": "txn_telecom_1",
                    "allocated_amount_minor": 12050,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                }
            ],
        },
    )

    assert response.status_code == 422


def test_get_transaction_allocation_draft_filters_inbound_collection_candidates() -> None:
    client = TestClient(app)
    _insert_approved_ticket(
        "approval_collection_candidate_1",
        amount_minor=215000,
        ticket_type="customer_collection",
    )

    response = client.get(
        "/api/reconciliation/transactions/txn_service_revenue_1/allocation-draft",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    candidate_by_id = {
        item["approval_ticket_id"]: item for item in payload["candidates"]
    }
    assert candidate_by_id["approval_collection_candidate_1"]["ticket_type"] == (
        "customer_collection"
    )
    # AI 编辑注释：入账流水的候选集必须由后端按方向裁剪，避免前端把付款审批误提交到
    # 回款清账链路；这里同时守住 vendor_payment 不能出现在正数流水抽屉里。
    assert "approval_ticket_1" not in candidate_by_id
    assert "approval_ticket_2" not in candidate_by_id


def test_put_transaction_allocations_confirms_inbound_customer_collection_line() -> None:
    client = TestClient(app)
    _insert_approved_ticket(
        "approval_collection_allocation_1",
        amount_minor=215000,
        ticket_type="customer_collection",
    )

    response = client.put(
        "/api/reconciliation/transactions/txn_service_revenue_1/allocations",
        headers=_auth_headers(),
        json={
            "reasoning": "Finance confirmed the inbound collection against the bank credit.",
            "lines": [
                {
                    "approval_ticket_id": "approval_collection_allocation_1",
                    "bank_transaction_id": "txn_service_revenue_1",
                    "allocated_amount_minor": 215000,
                    "currency": "EUR",
                    "allocation_direction": "inbound",
                }
            ],
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "confirmed"
    assert payload["reconciliation_status"] == "Matched"
    assert payload["items"][0]["allocation_direction"] == "inbound"

    with get_engine().begin() as connection:
        allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.source_object_id
                    == "approval_collection_allocation_1"
                )
            )
            .mappings()
            .one()
        )
        approval_row = (
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.id == "approval_collection_allocation_1"
                )
            )
            .mappings()
            .one()
        )

    # AI 编辑注释：confirmed allocation 是后续 posting 的唯一清账真相；审批单侧
    # 只能在这里回写 matched_transaction_id，不能由 approval 审批通过本身推导到账。
    assert allocation_row["status"] == "confirmed"
    assert allocation_row["allocation_direction"] == "inbound"
    assert approval_row["matched_transaction_id"] == "txn_service_revenue_1"
    assert approval_row["reconciliation_status"] == "Matched"


def test_post_reconciliation_match_confirms_customer_collection_inbound_allocation() -> None:
    client = TestClient(app)
    _insert_approved_ticket(
        "approval_collection_auto_match_1",
        amount_minor=215000,
        ticket_type="customer_collection",
    )

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_collection_auto_match_1",
            "batch_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["matched_count"] == 1
    assert payload["unmatched_count"] == 0
    assert payload["items"][0]["transaction_id"] == "txn_service_revenue_1"
    assert payload["items"][0]["reconciliation_status"] == "Matched"
    assert payload["items"][0]["allocation_status"] == "confirmed"

    with get_engine().begin() as connection:
        allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.source_object_id
                    == "approval_collection_auto_match_1"
                )
            )
            .mappings()
            .one()
        )
        transaction_row = (
            connection.execute(
                select(transactions).where(transactions.c.id == "txn_service_revenue_1")
            )
            .mappings()
            .one()
        )

    # AI 编辑注释：自动匹配也必须把回款分摊落到同一张 allocation 真相表，
    # 并且方向来自银行流水金额正负号，而不是 ticket_type 文案或前端选择。
    assert allocation_row["allocation_direction"] == "inbound"
    assert allocation_row["allocated_amount_minor"] == 215000
    assert allocation_row["status"] == "confirmed"
    assert transaction_row["reconciliation_status"] == "Matched"


def test_transaction_allocation_routes_require_transaction_write_access() -> None:
    client = TestClient(app)

    owner_response = client.put(
        "/api/reconciliation/transactions/txn_telecom_1/allocations",
        headers=_owner_auth_headers(),
        json={
            "reasoning": "Owner should not write reconciliation allocation.",
            "lines": [],
        },
    )
    share_response = client.get(
        "/api/reconciliation/transactions/txn_telecom_1/allocation-draft",
        headers=_share_auth_headers(),
    )

    assert owner_response.status_code == 403
    assert share_response.status_code == 403


def test_generic_reconciliation_allocations_keeps_multi_transaction_group_behavior() -> None:
    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.update()
            .where(approval_tickets.c.id == "approval_ticket_1")
            .values(amount_minor=20850)
        )

    with patch(
        "keeya_api.routers.classification.authorize_secondary_access",
        wraps=authorize_secondary_access,
    ) as authorize_access:
        response = client.put(
            "/api/reconciliation/allocations",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "allocation_group_id": "allocation-group:manual-telecom-1",
                "reasoning": "Finance manually split one approval across two payments.",
                "lines": [
                    {
                        "approval_ticket_id": "approval_ticket_1",
                        "bank_transaction_id": "txn_telecom_1",
                        "allocated_amount_minor": 12050,
                        "currency": "EUR",
                        "allocation_direction": "outbound",
                    },
                    {
                        "approval_ticket_id": "approval_ticket_1",
                        "bank_transaction_id": "txn_telecom_2",
                        "allocated_amount_minor": 8800,
                        "currency": "EUR",
                        "allocation_direction": "outbound",
                    },
                ],
            },
        )

    assert response.status_code == 200
    assert authorize_access.call_count >= 2


def _insert_closed_ticket(ticket_id: str, *, terminal_decision: str) -> None:
    action_by_decision = {
        "approved": "approval.approve",
        "rejected": "approval.reject",
    }
    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id=f"invoice_{ticket_id}",
                status="closed",
                amount_minor=4500,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=[],
                counterparty_name="Orange Business",
                expected_date=datetime(2026, 4, 15, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference=f"REF-{ticket_id}",
            )
        )
        connection.execute(
            approval_action_logs.insert().values(
                id=f"log_{ticket_id}_{terminal_decision}",
                company_id="company_demo",
                ticket_id=ticket_id,
                node_code="finance_review",
                approver_id="user_finance_1",
                action=action_by_decision[terminal_decision],
                comment=f"closed as {terminal_decision}",
                acted_at=datetime(2026, 4, 16, tzinfo=UTC),
            )
        )


def _insert_approved_ticket(
    ticket_id: str,
    *,
    amount_minor: int,
    ticket_type: str,
) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                company_id="company_demo",
                ticket_type=ticket_type,
                source_doc_id=f"source_{ticket_id}",
                status="approved",
                amount_minor=amount_minor,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=[],
                counterparty_name="Customer Alpha",
                expected_date=datetime(2026, 4, 15, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference=f"REF-{ticket_id}",
            )
        )


def _insert_approval_with_two_confirmed_vouchers(
    *,
    ticket_id: str = "approval_ticket_manual_vouchers",
    invoice_a_id: str = "invoice_manual_voucher_a",
    invoice_b_id: str = "invoice_manual_voucher_b",
    source_a_id: str = "source_manual_voucher_a",
    source_b_id: str = "source_manual_voucher_b",
    external_reference: str = "MANUAL-SPLIT-001",
    supplier_name: str = "Manual Split Supplier",
    suggested_pcg_codes: tuple[str, str] = ("626", "627"),
) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": source_a_id,
                    "company_id": "company_demo",
                    "storage_key": f"uploads/{source_a_id}.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": f"checksum-{source_a_id}",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": source_b_id,
                    "company_id": "company_demo",
                    "storage_key": f"uploads/{source_b_id}.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": f"checksum-{source_b_id}",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
        connection.execute(
            invoices.insert(),
            [
                {
                    "id": invoice_a_id,
                    "company_id": "company_demo",
                    "source_file_id": source_a_id,
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": supplier_name,
                    "invoice_number": "MAN-A",
                    "invoice_date": datetime(2026, 4, 12, tzinfo=UTC),
                    "invoice_amount_minor": 5000,
                    "currency": "EUR",
                    "suggested_pcg_code": suggested_pcg_codes[0],
                    "line_items_json": [
                        {
                            "description": "Office connectivity package",
                            "amount_minor": 5000,
                        }
                    ],
                    "ocr_confidence": 0.96,
                    "invoice_status": "confirmed",
                },
                {
                    "id": invoice_b_id,
                    "company_id": "company_demo",
                    "source_file_id": source_b_id,
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": supplier_name,
                    "invoice_number": "MAN-B",
                    "invoice_date": datetime(2026, 4, 12, tzinfo=UTC),
                    "invoice_amount_minor": 7050,
                    "currency": "EUR",
                    "suggested_pcg_code": suggested_pcg_codes[1],
                    "line_items_json": [
                        {
                            "description": "Stationery restocking",
                            "amount_minor": 7050,
                        }
                    ],
                    "ocr_confidence": 0.94,
                    "invoice_status": "confirmed",
                },
            ],
        )
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id=invoice_a_id,
                status="approved",
                amount_minor=12050,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=[
                    source_a_id,
                    source_b_id,
                ],
                counterparty_name=supplier_name,
                expected_date=datetime(2026, 4, 12, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference=external_reference,
            )
        )


def _insert_active_allocation(
    *,
    allocation_id: str,
    allocation_group_id: str,
    approval_ticket_id: str,
    bank_transaction_id: str,
    amount_minor: int,
) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            reconciliation_allocations.insert().values(
                id=allocation_id,
                allocation_group_id=allocation_group_id,
                company_id="company_demo",
                source_object_type="approval_ticket",
                source_object_id=approval_ticket_id,
                bank_transaction_id=bank_transaction_id,
                allocated_amount_minor=amount_minor,
                currency="EUR",
                allocation_direction="outbound",
                match_mode="manual",
                match_evidence_json={"reasoning": "test fixture"},
                confidence=1.0,
                confirmed_by="user_finance_1",
                confirmed_at=datetime(2026, 4, 16, tzinfo=UTC),
                status="confirmed",
            )
        )
