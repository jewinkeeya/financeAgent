from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from keeya_api.app import app
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import (
    approval_tickets,
    classifications,
    reconciliation_allocations,
    source_files,
    transactions,
)
from tests.api.test_wave_d_posting import _seed_wave_d_runtime_db


@pytest.fixture(autouse=True)
def posting_readiness_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_d_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def _client() -> TestClient:
    return TestClient(app)


def _finance_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:finance-session"}


def _posting_readiness(payload: Mapping[str, object]) -> dict[str, object]:
    reason_codes = [
        str(code)
        for code in payload.get("skipped_reason_codes", [])
        if str(code).strip()
    ]
    prepared_events = payload.get("prepared_events", [])
    ready = bool(prepared_events) and not reason_codes
    return {
        "ready": ready,
        "blocked": not ready,
        "reason_codes": reason_codes,
    }


def _prepare_for_approval(client: TestClient, approval_ticket_id: str) -> dict[str, object]:
    response = client.post(
        "/api/posting/prepare",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": approval_ticket_id,
        },
    )
    assert response.status_code == 200
    return response.json()


def _seed_bank_batch_two_approval_matches() -> None:
    # 这里直接落库的是 OCR/classification/reconciliation 已确认后的最小真相快照；
    # e2e 的守护点是 posting readiness 只能消费这些既有真相源，不能新增旁路。
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "source_invoice_batch_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/source_invoice_batch_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 2048,
                    "checksum": "checksum-source-invoice-batch-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "source_invoice_batch_2",
                    "company_id": "company_demo",
                    "storage_key": "uploads/source_invoice_batch_2.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 2048,
                    "checksum": "checksum-source-invoice-batch-2",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_batch_vendor_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 12, tzinfo=UTC),
                    "amount_minor": -8000,
                    "currency": "EUR",
                    "counterparty_name": "Cloud SaaS",
                    "description": "Cloud SaaS invoice B-001",
                    "bank_reference": "B-001",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -8000,
                },
                {
                    "id": "txn_batch_vendor_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 13, tzinfo=UTC),
                    "amount_minor": -6400,
                    "currency": "EUR",
                    "counterparty_name": "Office Supply",
                    "description": "Office supply invoice B-002",
                    "bank_reference": "B-002",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -6400,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_batch_1",
                    "company_id": "company_demo",
                    "ticket_type": "vendor_payment",
                    "source_doc_id": "source_invoice_batch_1",
                    "status": "approved",
                    "amount_minor": 8000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Cloud SaaS",
                    "expected_date": datetime(2026, 4, 12, tzinfo=UTC),
                    "due_date": datetime(2026, 4, 30, tzinfo=UTC),
                    "external_reference": "B-001",
                    "matched_transaction_id": "txn_batch_vendor_1",
                    "reconciliation_status": "Matched",
                },
                {
                    "id": "approval_batch_2",
                    "company_id": "company_demo",
                    "ticket_type": "vendor_payment",
                    "source_doc_id": "source_invoice_batch_2",
                    "status": "approved",
                    "amount_minor": 6400,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Office Supply",
                    "expected_date": datetime(2026, 4, 13, tzinfo=UTC),
                    "due_date": datetime(2026, 4, 30, tzinfo=UTC),
                    "external_reference": "B-002",
                    "matched_transaction_id": "txn_batch_vendor_2",
                    "reconciliation_status": "Matched",
                },
            ],
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification:txn_batch_vendor_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_batch_vendor_1",
                    "invoice_id": None,
                    "pcg_code": "626",
                    "pcg_name_fr": "Frais postaux et telecommunications",
                    "pcg_name_en": "Telecom and Internet",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.94,
                    "source": "batch_invoice_inference",
                    "reasoning": "bank batch classification writeback",
                    "matched_rule_id": None,
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification:txn_batch_vendor_2",
                    "company_id": "company_demo",
                    "transaction_id": "txn_batch_vendor_2",
                    "invoice_id": None,
                    "pcg_code": "6063",
                    "pcg_name_fr": "Fournitures d'entretien et de petit equipement",
                    "pcg_name_en": "Office supplies",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.93,
                    "source": "batch_invoice_inference",
                    "reasoning": "bank batch classification writeback",
                    "matched_rule_id": None,
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
            ],
        )
        connection.execute(
            reconciliation_allocations.insert(),
            [
                {
                    "id": "allocation_batch_1",
                    "allocation_group_id": "allocation-group-batch-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_batch_1",
                    "bank_transaction_id": "txn_batch_vendor_1",
                    "allocated_amount_minor": 8000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "auto_1_1",
                    "match_evidence_json": {"payment_execution_ref": "batch-payref-1"},
                    "confidence": 1.0,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 12, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_batch_2",
                    "allocation_group_id": "allocation-group-batch-2",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_batch_2",
                    "bank_transaction_id": "txn_batch_vendor_2",
                    "allocated_amount_minor": 6400,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "manual_multi_approval",
                    "match_evidence_json": {"payment_execution_ref": "batch-payref-2"},
                    "confidence": 1.0,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 13, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )


def test_single_invoice_ocr_to_classification_reconciliation_is_posting_ready() -> None:
    """
    测试说明：
    测试场景标识：
    test_single_invoice_ocr_to_classification_reconciliation_is_posting_ready
    单张发票链路在 OCR intake、分类写回、对账命中后必须进入 posting-ready。
    """

    payload = _prepare_for_approval(_client(), "approval_ticket_1")

    assert [event["event_type"] for event in payload["prepared_events"]] == [
        "expense_recognition",
        "supplier_settlement",
    ]
    assert _posting_readiness(payload) == {
        "ready": True,
        "blocked": False,
        "reason_codes": [],
    }


def test_bank_statement_batch_multi_approval_reconciliation_is_posting_ready() -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_batch_multi_approval_reconciliation_is_posting_ready
    银行流水批量分类后，多个审批单组合对账都必须稳定产出 posting-ready。
    """

    _seed_bank_batch_two_approval_matches()
    client = _client()

    readiness_by_ticket = {
        ticket_id: _posting_readiness(_prepare_for_approval(client, ticket_id))
        for ticket_id in ("approval_batch_1", "approval_batch_2")
    }

    assert readiness_by_ticket == {
        "approval_batch_1": {"ready": True, "blocked": False, "reason_codes": []},
        "approval_batch_2": {"ready": True, "blocked": False, "reason_codes": []},
    }


def test_classification_manual_fix_dispute_blocks_posting_with_reason_code() -> None:
    """
    测试说明：
    测试场景标识：
    test_classification_manual_fix_dispute_blocks_posting_with_reason_code
    分类异议未收口时 readiness 必须阻断 posting，并返回结构化 reason_code。
    """

    with get_engine().begin() as connection:
        connection.execute(
            update(classifications)
            .where(classifications.c.id == "classification:txn_vendor_1")
            .values(
                classification_status="pending",
                status="pending",
                reasoning="manual_fix dispute requires finance confirmation",
            )
        )

    payload = _prepare_for_approval(_client(), "approval_ticket_1")
    readiness = _posting_readiness(payload)

    assert readiness["ready"] is False
    assert readiness["blocked"] is True
    assert readiness["reason_codes"] == ["classification_not_finalized"]
