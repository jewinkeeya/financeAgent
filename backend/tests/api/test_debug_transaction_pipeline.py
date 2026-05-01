from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from keeya_api.app import app
from keeya_api.application.open_item_projection import project_open_items_for_approval
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import (
    accounting_events,
    approval_posting_links,
    approval_tickets,
    classifications,
    journal_entries,
    transactions,
)
from tests.api.test_wave_d_posting import (
    _seed_approved_reimbursement_with_confirmed_voucher_without_bank,
    _seed_customer_collection_for_posting,
    _seed_single_payment_for_multiple_reimbursements,
    _seed_wave_d_runtime_db,
)


@pytest.fixture(autouse=True)
def debug_pipeline_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """复用 posting runtime seed，保证调试入口测的是正式表结构与正式过账模板。"""

    database_url = _seed_wave_d_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def _finance_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:finance-session"}


def _seed_blocked_vendor_transaction_without_allocation() -> None:
    """补一笔“已有关联审批单但没有 confirmed allocation”的阻断样例。"""

    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert().values(
                id="txn_vendor_no_alloc_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 12, tzinfo=UTC),
                amount_minor=-3050,
                currency="EUR",
                counterparty_name="ACME Consulting",
                description="ACME invoice FAC-2026-404",
                bank_reference="FAC-2026-404",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=-3050,
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_no_alloc_1",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=3050,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_employee_1",
                counterparty_name="ACME Consulting",
                expected_date=datetime(2026, 4, 12, tzinfo=UTC),
                external_reference="FAC-2026-404",
                matched_transaction_id="txn_vendor_no_alloc_1",
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_vendor_no_alloc_1",
                company_id="company_demo",
                transaction_id="txn_vendor_no_alloc_1",
                invoice_id=None,
                pcg_code="626",
                pcg_name_fr="Frais postaux et telecommunications",
                pcg_name_en="Telecom and Internet",
                classification_status="auto_classified",
                reconciliation_status="Matched",
                confidence=0.91,
                source="preset_keyword",
                reasoning="seeded blocked posting example",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="auto_classified",
            )
        )


def _attach_seed_transactions_to_source_file(source_file_id: str) -> None:
    """把现有 seed transaction 挂到同一个 source_file，模拟“导入批次触发”场景。"""

    with get_engine().begin() as connection:
        connection.execute(
            transactions.update()
            .where(transactions.c.id.in_(("txn_vendor_1", "txn_bank_fee_1")))
            .values(source_file_id=source_file_id)
        )


def _seed_matching_payment_for_pending_reimbursement() -> None:
    """补一笔用于清账 recognition-only open item 的银行流水与已确认分类。"""

    with get_engine().begin() as connection:
        # 中文说明：
        # 这笔流水刻意在审批 recognition 已 posted 后才插入，覆盖真实流程中的
        # “审批先确认、银行付款后到”路径。分类预先确认，避免本测试把重点偏移到
        # LLM/关键词分类，专注验证后续 pipeline 只生成 settlement 清账分录。
        connection.execute(
            transactions.insert().values(
                id="txn_reimb_pending_payment_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 20, tzinfo=UTC),
                amount_minor=-12000,
                currency="EUR",
                counterparty_name="Employee Pending Payment",
                description="Employee reimbursement payment REIMB-PENDING-PAY",
                bank_reference="REIMB-PENDING-PAY",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-12000,
            )
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_reimb_pending_payment_1",
                company_id="company_demo",
                transaction_id="txn_reimb_pending_payment_1",
                invoice_id=None,
                pcg_code="6251",
                pcg_name_fr="Voyages et deplacements",
                pcg_name_en="Travel expenses",
                classification_status="user_corrected",
                reconciliation_status="Matched",
                confidence=1.0,
                source="manual_correction",
                reasoning="seeded confirmed classification for pending reimbursement payment",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="user_corrected",
            )
        )


def test_debug_transaction_pipeline_defaults_to_prepare_only() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_transaction_pipeline_defaults_to_prepare_only
    默认 `posting_mode=prepare` 只能暴露 prepare 结果，不能偷偷写正式凭证。
    """

    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "transaction_ids": ["txn_vendor_1"],
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_mode"] == "prepare"
    assert payload["prepared_count"] == 1
    assert payload["posted_count"] == 0
    assert payload["blocked_count"] == 0
    item = payload["items"][0]
    assert item["transaction_id"] == "txn_vendor_1"
    assert item["pipeline_status"] == "prepared"
    assert item["posting_prepare"]["stage_status"] == "prepared"
    assert item["posting_prepare"]["prepared_event_ids"]
    assert item["posting_run"] is None

    with get_engine().begin() as connection:
        entry_ids = connection.execute(select(journal_entries.c.id)).scalars().all()
    assert entry_ids == []


def test_debug_transaction_pipeline_supports_source_file_scope() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_transaction_pipeline_supports_source_file_scope
    导入批次调试是这个接口的主要使用方式之一，因此 source_file_id 选中范围必须稳定可用。
    """

    _attach_seed_transactions_to_source_file("source_invoice_1")
    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "source_file_id": "source_invoice_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["selection_mode"] == "source_file_id"
    assert payload["selected_transaction_ids"] == ["txn_vendor_1", "txn_bank_fee_1"]
    assert payload["total_transactions"] == 2
    assert payload["prepared_count"] == 2
    assert payload["blocked_count"] == 0


def test_debug_approval_posting_run_mode_creates_recognition_open_item() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_approval_posting_run_mode_creates_recognition_open_item
    审批端逐条确认入口应能在尚未匹配银行流水时先写 recognition 分录，
    形成后续由 transaction pipeline 清账的员工往来未清项。
    """

    _seed_approved_reimbursement_with_confirmed_voucher_without_bank()
    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/approval-posting",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_reimb_pending_payment_1",
            "posting_mode": "run",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["pipeline_status"] == "posted"
    assert payload["posting_prepare"]["stage_status"] == "prepared"
    assert payload["posting_prepare"]["prepared_event_ids"]
    assert payload["posting_run"]["stage_status"] == "posted"
    assert payload["posting_run"]["posting_status"] == "partially_posted"
    assert payload["posting_run"]["posted_entry_ids"]

    with get_engine().begin() as connection:
        event_rows = connection.execute(
            select(accounting_events).where(
                accounting_events.c.company_id == "company_demo",
                accounting_events.c.source_id == "invoice_reimb_pending_payment_1",
            )
        ).mappings().all()
        link_row = connection.execute(
            select(approval_posting_links).where(
                approval_posting_links.c.company_id == "company_demo",
                approval_posting_links.c.ticket_id == "approval_reimb_pending_payment_1",
            )
        ).mappings().one()
        entry_ids = connection.execute(select(journal_entries.c.id)).scalars().all()

    assert [row["event_type"] for row in event_rows] == [
        "employee_reimbursement_recognition"
    ]
    assert [row["status"] for row in event_rows] == ["posted"]
    assert link_row["posting_status"] == "partially_posted"
    assert len(entry_ids) == 1


def test_debug_approval_posting_then_transaction_pipeline_only_posts_settlement() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_approval_posting_then_transaction_pipeline_only_posts_settlement
    已通过审批入口确认过 recognition 后，再跑 transaction pipeline 清账时，
    不应重复生成费用 recognition，只应追加 settlement 分录核销未清项。
    """

    _seed_approved_reimbursement_with_confirmed_voucher_without_bank()
    client = TestClient(app)

    approval_response = client.post(
        "/api/debug/transactions/approval-posting",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_reimb_pending_payment_1",
            "posting_mode": "run",
        },
    )
    assert approval_response.status_code == 200

    _seed_matching_payment_for_pending_reimbursement()
    pipeline_response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "transaction_ids": ["txn_reimb_pending_payment_1"],
            "posting_mode": "run",
        },
    )

    assert pipeline_response.status_code == 200
    pipeline_payload = pipeline_response.json()
    assert pipeline_payload["posted_count"] == 1
    assert pipeline_payload["blocked_count"] == 0

    with get_engine().begin() as connection:
        event_rows = list(
            connection.execute(
                select(accounting_events)
                .where(accounting_events.c.company_id == "company_demo")
                .order_by(accounting_events.c.event_type.asc())
            )
            .mappings()
            .all()
        )
        open_items = project_open_items_for_approval(
            connection,
            company_id="company_demo",
            approval_ticket_id="approval_reimb_pending_payment_1",
            as_of_date=datetime(2026, 4, 30, tzinfo=UTC),
        )

    event_types = [row["event_type"] for row in event_rows]
    assert event_types.count("employee_reimbursement_recognition") == 1
    assert event_types.count("employee_reimbursement_settlement") == 1
    assert [
        (item.status, item.original_amount_minor, item.settled_amount_minor)
        for item in open_items
    ] == [("settled", 12000, 12000)]


def test_debug_transaction_pipeline_run_mode_mixes_posted_and_blocked_results() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_transaction_pipeline_run_mode_mixes_posted_and_blocked_results
    同一批 transaction 中既要允许 direct bank expense 正常 posted，
    也要把缺少 allocation 的审批单场景明确阻断并返回 reason code。
    """

    _seed_blocked_vendor_transaction_without_allocation()
    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "transaction_ids": ["txn_bank_fee_1", "txn_vendor_no_alloc_1"],
            "posting_mode": "run",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_mode"] == "run"
    assert payload["total_transactions"] == 2
    assert payload["prepared_count"] == 1
    assert payload["posted_count"] == 1
    assert payload["blocked_count"] == 1

    items_by_id = {item["transaction_id"]: item for item in payload["items"]}
    direct_expense_item = items_by_id["txn_bank_fee_1"]
    blocked_item = items_by_id["txn_vendor_no_alloc_1"]

    assert direct_expense_item["pipeline_status"] == "posted"
    assert direct_expense_item["posting_prepare"]["stage_status"] == "prepared"
    assert direct_expense_item["posting_run"]["stage_status"] == "posted"
    assert direct_expense_item["posting_run"]["posted_entry_ids"]

    assert blocked_item["pipeline_status"] == "blocked"
    assert blocked_item["posting_prepare"]["stage_status"] == "blocked"
    assert blocked_item["posting_prepare"]["skipped_reason_codes"] == [
        "confirmed_allocation_required"
    ]
    assert blocked_item["posting_run"]["stage_status"] == "blocked"
    assert blocked_item["posting_run"]["skipped_reason_codes"] == [
        "confirmed_allocation_required"
    ]

    with get_engine().begin() as connection:
        entry_ids = connection.execute(select(journal_entries.c.id)).scalars().all()
    assert len(entry_ids) == 1


def test_debug_transaction_pipeline_supports_grouped_reimbursement_allocation() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_transaction_pipeline_supports_grouped_reimbursement_allocation
    调试入口按 transaction 触发时，也必须支持一笔银行付款清多张报销审批单，
    不能在 posting prepare 阶段因为多张 matched approval 触发 500。
    """

    _seed_single_payment_for_multiple_reimbursements()
    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "transaction_ids": ["txn_reimb_batch_1"],
            "posting_mode": "prepare",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_transactions"] == 1
    assert payload["prepared_count"] == 1
    assert payload["blocked_count"] == 0
    item = payload["items"][0]
    assert item["transaction_id"] == "txn_reimb_batch_1"
    assert item["pipeline_status"] == "prepared"
    assert item["posting_prepare"]["stage_status"] == "prepared"
    assert len(item["posting_prepare"]["prepared_event_ids"]) == 3


def test_debug_transaction_pipeline_run_mode_supports_customer_collection() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_transaction_pipeline_run_mode_supports_customer_collection
    调试流水 pipeline 必须支持 customer_collection 审批单进入客户回款清账，
    不应在 prepare 阶段误报 unsupported approval ticket_type。
    """

    _seed_customer_collection_for_posting()
    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "transaction_ids": ["txn_customer_collection_1"],
            "posting_mode": "run",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posted_count"] == 1
    assert payload["blocked_count"] == 0
    assert payload["items"][0]["pipeline_status"] == "posted"
    assert payload["items"][0]["posting_prepare"]["stage_status"] == "prepared"
    assert payload["items"][0]["posting_run"]["stage_status"] == "posted"


def test_debug_transaction_pipeline_rejects_ambiguous_selection_scope() -> None:
    """
    测试说明：
    测试场景标识：
    test_debug_transaction_pipeline_rejects_ambiguous_selection_scope
    调试入口必须拒绝多选范围同时出现，避免 source_file / transaction_ids / period
    产生隐式优先级。
    """

    client = TestClient(app)

    response = client.post(
        "/api/debug/transactions/pipeline",
        headers=_finance_headers(),
        json={
            "company_id": "company_demo",
            "source_file_id": "source_invoice_1",
            "transaction_ids": ["txn_vendor_1"],
        },
    )

    assert response.status_code == 422
    assert "exactly one of source_file_id" in response.text
