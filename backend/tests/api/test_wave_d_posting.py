from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Connection

from keeya_api.app import app
from keeya_api.application.open_item_projection import project_open_items_for_approval
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import (
    accounting_events,
    accounting_periods,
    approval_posting_links,
    approval_tickets,
    audit_logs,
    bank_accounts,
    classifications,
    collection_revenue_links,
    companies,
    company_accounting_profiles,
    invoices,
    journal_entries,
    journal_lines,
    ledger_account_balances,
    metadata,
    posting_batches,
    posting_rule_templates,
    reconciliation_allocations,
    sessions,
    source_files,
    transactions,
    user_company_access,
    users,
)


def _seed_wave_d_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'wave_d_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "share:report:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                },
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime="base",
                industry_type="generic",
                functional_currency="EUR",
                fiscal_year_start="2026-01-01",
                is_active=True,
            )
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            source_files.insert().values(
                id="source_invoice_1",
                company_id="company_demo",
                storage_key="uploads/source_invoice_1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-source-invoice-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_vendor_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 10, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-001",
                    "bank_reference": "FAC-2026-001",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                },
                {
                    "id": "txn_bank_fee_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 11, tzinfo=UTC),
                    "amount_minor": -1599,
                    "currency": "EUR",
                    "counterparty_name": "BNP PARIBAS",
                    "description": "BANK CHARGE APRIL",
                    "bank_reference": "COMM & CHARGES",
                    "reconciliation_status": "Missing_Approval",
                    "original_currency": "EUR",
                    "original_amount_minor": -1599,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_1",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=12050,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_employee_1",
                counterparty_name="Orange Business",
                expected_date=datetime(2026, 4, 10, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference="FAC-2026-001",
                matched_transaction_id="txn_vendor_1",
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification:txn_vendor_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_vendor_1",
                    "invoice_id": None,
                    "pcg_code": "626",
                    "pcg_name_fr": "Frais postaux et telecommunications",
                    "pcg_name_en": "Telecom and Internet",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "invoice_inference",
                    "reasoning": "deterministic invoice inference",
                    "matched_rule_id": None,
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification:txn_bank_fee_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_bank_fee_1",
                    "invoice_id": None,
                    "pcg_code": "627",
                    "pcg_name_fr": "Services bancaires et assimiles",
                    "pcg_name_en": "Bank Fees",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Missing_Approval",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic keyword rule",
                    "matched_rule_id": "rule_bank_fee",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
            ],
        )
        connection.execute(
            reconciliation_allocations.insert().values(
                id="allocation_vendor_1",
                allocation_group_id="allocation-group-vendor-1",
                company_id="company_demo",
                source_object_type="payment",
                source_object_id="approval_ticket_1",
                bank_transaction_id="txn_vendor_1",
                allocated_amount_minor=12050,
                currency="EUR",
                allocation_direction="outbound",
                match_mode="auto_1_1",
                match_evidence_json={
                    "payment_execution_ref": "payref-1",
                    "payment_export_batch_no": "export-batch-1",
                },
                confidence=1.0,
                confirmed_by="user_finance_1",
                confirmed_at=datetime(2026, 4, 10, tzinfo=UTC),
                status="confirmed",
            )
        )
        connection.execute(
            posting_rule_templates.insert(),
            [
                # AI 编辑注释：报销 1:N / N:1 场景会走 employee reimbursement
                # recognition + settlement 两类事件；这里把模板补进基线 seed，
                # 让新增测试验证真实过账矩阵，而不是停在模板缺失的前置错误。
                {
                    "id": "tpl_employee_reimbursement_recognition_v1",
                    "company_id": "company_demo",
                    "template_code": "tpl_employee_reimbursement_recognition_v1",
                    "event_type": "employee_reimbursement_recognition",
                    "scenario_code": "default",
                    "entry_mode": "recognition",
                    "line_matrix_json": [
                        {
                            "line_no": 1,
                            "side": "debit",
                            "pcg_selector": "classification_pcg",
                            "amount_source": "amount_minor",
                        },
                        {
                            "line_no": 2,
                            "side": "credit",
                            "pcg_selector": "4671",
                            "amount_source": "amount_minor",
                        },
                    ],
                    "dimension_policy_json": {
                        "requires_ticket": True,
                    },
                    "active_version": 1,
                    "is_active": True,
                },
                {
                    "id": "tpl_employee_reimbursement_settlement_v1",
                    "company_id": "company_demo",
                    "template_code": "tpl_employee_reimbursement_settlement_v1",
                    "event_type": "employee_reimbursement_settlement",
                    "scenario_code": "default",
                    "entry_mode": "settlement",
                    "line_matrix_json": [
                        {
                            "line_no": 1,
                            "side": "debit",
                            "pcg_selector": "4671",
                            "amount_source": "amount_minor",
                        },
                        {
                            "line_no": 2,
                            "side": "credit",
                            "pcg_selector": "512",
                            "amount_source": "amount_minor",
                        },
                    ],
                    "dimension_policy_json": {
                        "requires_allocation_group": True,
                    },
                    "active_version": 1,
                    "is_active": True,
                },
                {
                    "id": "tpl_expense_recognition_v1",
                    "company_id": "company_demo",
                    "template_code": "tpl_expense_recognition_v1",
                    "event_type": "expense_recognition",
                    "scenario_code": "default",
                    "entry_mode": "recognition",
                    "line_matrix_json": [
                        {
                            "line_no": 1,
                            "side": "debit",
                            "pcg_selector": "classification_pcg",
                            "amount_source": "amount_minor",
                        },
                        {
                            "line_no": 2,
                            "side": "credit",
                            "pcg_selector": "401",
                            "amount_source": "amount_minor",
                        },
                    ],
                    "dimension_policy_json": {
                        "requires_ticket": True,
                    },
                    "active_version": 1,
                    "is_active": True,
                },
                {
                    "id": "tpl_supplier_settlement_v1",
                    "company_id": "company_demo",
                    "template_code": "tpl_supplier_settlement_v1",
                    "event_type": "supplier_settlement",
                    "scenario_code": "default",
                    "entry_mode": "settlement",
                    "line_matrix_json": [
                        {
                            "line_no": 1,
                            "side": "debit",
                            "pcg_selector": "401",
                            "amount_source": "amount_minor",
                        },
                        {
                            "line_no": 2,
                            "side": "credit",
                            "pcg_selector": "512",
                            "amount_source": "amount_minor",
                        },
                    ],
                    "dimension_policy_json": {
                        "requires_allocation_group": True,
                    },
                    "active_version": 1,
                    "is_active": True,
                },
                {
                    "id": "tpl_direct_bank_expense_v1",
                    "company_id": "company_demo",
                    "template_code": "tpl_direct_bank_expense_v1",
                    "event_type": "direct_bank_expense",
                    "scenario_code": "default",
                    "entry_mode": "recognition",
                    "line_matrix_json": [
                        {
                            "line_no": 1,
                            "side": "debit",
                            "pcg_selector": "classification_pcg",
                            "amount_source": "amount_minor",
                        },
                        {
                            "line_no": 2,
                            "side": "credit",
                            "pcg_selector": "512",
                            "amount_source": "amount_minor",
                        },
                    ],
                    "dimension_policy_json": {
                        "requires_transaction": True,
                    },
                    "active_version": 1,
                    "is_active": True,
                },
            ],
        )

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def wave_d_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_d_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def _seed_single_payment_for_multiple_reimbursements() -> None:
    """补一笔银行付款清多张报销单的 confirmed allocation 样本。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：这个样本专门覆盖 `transaction -> 多 approval_tickets`。
        # 旧实现会按 matched_transaction_id 调用 one_or_none，因此这里必须让两张
        # approval 共享同一笔 transaction，确保测试能捕获 500 回归。
        connection.execute(
            transactions.insert().values(
                id="txn_reimb_batch_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 15, tzinfo=UTC),
                amount_minor=-10000,
                currency="EUR",
                counterparty_name="Employee Batch",
                description="Grouped employee reimbursement payout",
                bank_reference="GROUP-REIMB-APR",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=-10000,
            )
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_reimb_batch_a",
                    "company_id": "company_demo",
                    "ticket_type": "reimbursement",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 4300,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Employee Batch",
                    "expected_date": datetime(2026, 4, 15, tzinfo=UTC),
                    "external_reference": "REIMB-A",
                    "matched_transaction_id": "txn_reimb_batch_1",
                    "reconciliation_status": "Matched",
                },
                {
                    "id": "approval_reimb_batch_b",
                    "company_id": "company_demo",
                    "ticket_type": "reimbursement",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 5700,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Employee Batch",
                    "expected_date": datetime(2026, 4, 15, tzinfo=UTC),
                    "external_reference": "REIMB-B",
                    "matched_transaction_id": "txn_reimb_batch_1",
                    "reconciliation_status": "Matched",
                },
            ],
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_reimb_batch_1",
                company_id="company_demo",
                transaction_id="txn_reimb_batch_1",
                invoice_id=None,
                pcg_code="6251",
                pcg_name_fr="Voyages et deplacements",
                pcg_name_en="Travel expenses",
                classification_status="auto_classified",
                reconciliation_status="Matched",
                confidence=0.96,
                source="approval_ticket_inference",
                reasoning="seeded grouped reimbursement",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="auto_classified",
            )
        )
        connection.execute(
            reconciliation_allocations.insert(),
            [
                {
                    "id": "allocation_reimb_batch_a",
                    "allocation_group_id": "allocation-group-reimb-batch-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_batch_a",
                    "bank_transaction_id": "txn_reimb_batch_1",
                    "allocated_amount_minor": 4300,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "auto_1_n",
                    "match_evidence_json": {"payment_execution_ref": "payref-reimb-batch"},
                    "confidence": 0.98,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 15, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_reimb_batch_b",
                    "allocation_group_id": "allocation-group-reimb-batch-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_batch_b",
                    "bank_transaction_id": "txn_reimb_batch_1",
                    "allocated_amount_minor": 5700,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "auto_1_n",
                    "match_evidence_json": {"payment_execution_ref": "payref-reimb-batch"},
                    "confidence": 0.98,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 15, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )


def _seed_single_reimbursement_with_voucher_level_allocations() -> None:
    """补一张审批单多凭证且多科目的 confirmed allocation 样本。"""

    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "source_reimb_voucher_a",
                    "company_id": "company_demo",
                    "storage_key": "uploads/source_reimb_voucher_a.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-reimb-voucher-a",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "source_reimb_voucher_b",
                    "company_id": "company_demo",
                    "storage_key": "uploads/source_reimb_voucher_b.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-reimb-voucher-b",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
        connection.execute(
            invoices.insert(),
            [
                {
                    "id": "invoice_reimb_voucher_a",
                    "company_id": "company_demo",
                    "source_file_id": "source_reimb_voucher_a",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Employee Mixed Expense",
                    "invoice_number": "VR-A",
                    "invoice_date": datetime(2026, 4, 16, tzinfo=UTC),
                    "invoice_amount_minor": 6000,
                    "currency": "EUR",
                    "suggested_pcg_code": "626",
                    "ocr_confidence": 0.95,
                    "invoice_status": "confirmed",
                },
                {
                    "id": "invoice_reimb_voucher_b",
                    "company_id": "company_demo",
                    "source_file_id": "source_reimb_voucher_b",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Employee Mixed Expense",
                    "invoice_number": "VR-B",
                    "invoice_date": datetime(2026, 4, 16, tzinfo=UTC),
                    "invoice_amount_minor": 9000,
                    "currency": "EUR",
                    "suggested_pcg_code": "627",
                    "ocr_confidence": 0.94,
                    "invoice_status": "confirmed",
                },
            ],
        )
        connection.execute(
            transactions.insert().values(
                id="txn_reimb_voucher_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 16, tzinfo=UTC),
                amount_minor=-10000,
                currency="EUR",
                counterparty_name="Employee Mixed Expense",
                description="Mixed reimbursement vouchers",
                bank_reference="REIMB-VOUCHER",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=-10000,
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_reimb_voucher_1",
                company_id="company_demo",
                ticket_type="reimbursement",
                source_doc_id="invoice_reimb_voucher_a",
                status="approved",
                amount_minor=10000,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_employee_1",
                counterparty_name="Employee Mixed Expense",
                expected_date=datetime(2026, 4, 16, tzinfo=UTC),
                external_reference="REIMB-VOUCHER",
                evidence_source_file_ids=[
                    "source_reimb_voucher_a",
                    "source_reimb_voucher_b",
                ],
                matched_transaction_id="txn_reimb_voucher_1",
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_reimb_voucher_1",
                company_id="company_demo",
                transaction_id="txn_reimb_voucher_1",
                invoice_id=None,
                pcg_code="6251",
                pcg_name_fr="Voyages et deplacements",
                pcg_name_en="Travel expenses",
                classification_status="auto_classified",
                reconciliation_status="Matched",
                confidence=0.96,
                source="approval_ticket_inference",
                reasoning="seeded voucher reimbursement",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="auto_classified",
            )
        )
        connection.execute(
            reconciliation_allocations.insert(),
            [
                {
                    "id": "allocation_reimb_voucher_a",
                    "allocation_group_id": "allocation-group-reimb-voucher-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_voucher_1",
                    "source_line_id": "invoice_reimb_voucher_a",
                    "approval_ticket_id": "approval_reimb_voucher_1",
                    "invoice_id": "invoice_reimb_voucher_a",
                    "source_file_id": "source_reimb_voucher_a",
                    "bank_transaction_id": "txn_reimb_voucher_1",
                    "allocated_amount_minor": 4000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "allocated_pcg_code": "626",
                    "allocation_basis": "proportional_ocr_invoice_amount",
                    "match_mode": "auto_1_1",
                    "match_evidence_json": {"source_line_id": "invoice_reimb_voucher_a"},
                    "confidence": 0.98,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 16, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_reimb_voucher_b",
                    "allocation_group_id": "allocation-group-reimb-voucher-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_voucher_1",
                    "source_line_id": "invoice_reimb_voucher_b",
                    "approval_ticket_id": "approval_reimb_voucher_1",
                    "invoice_id": "invoice_reimb_voucher_b",
                    "source_file_id": "source_reimb_voucher_b",
                    "bank_transaction_id": "txn_reimb_voucher_1",
                    "allocated_amount_minor": 6000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "allocated_pcg_code": "627",
                    "allocation_basis": "proportional_ocr_invoice_amount",
                    "match_mode": "auto_1_1",
                    "match_evidence_json": {"source_line_id": "invoice_reimb_voucher_b"},
                    "confidence": 0.98,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 16, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )


def _seed_approved_reimbursement_with_confirmed_voucher_without_bank() -> None:
    """补一张已审批但未匹配银行流水的 confirmed voucher 样本。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：09.05 要求审批 approved 后先确认费用与员工往来。
        # 这个样本故意不写 transaction/classification/allocation，确保测试只依赖
        # 审批单 + confirmed voucher + voucher suggested PCG 这条可信边界。
        connection.execute(
            source_files.insert().values(
                id="source_reimb_pending_payment_1",
                company_id="company_demo",
                storage_key="uploads/source_reimb_pending_payment_1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-reimb-pending-payment-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_reimb_pending_payment_1",
                company_id="company_demo",
                source_file_id="source_reimb_pending_payment_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Employee Pending Payment",
                invoice_number="PENDING-PAY-1",
                invoice_date=datetime(2026, 4, 18, tzinfo=UTC),
                invoice_amount_minor=12000,
                currency="EUR",
                suggested_pcg_code="6251",
                ocr_confidence=0.97,
                invoice_status="confirmed",
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_reimb_pending_payment_1",
                company_id="company_demo",
                ticket_type="reimbursement",
                source_doc_id="invoice_reimb_pending_payment_1",
                status="approved",
                amount_minor=12000,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_employee_1",
                counterparty_name="Employee Pending Payment",
                expected_date=datetime(2026, 4, 18, tzinfo=UTC),
                external_reference="REIMB-PENDING-PAY",
                evidence_source_file_ids=["source_reimb_pending_payment_1"],
                matched_transaction_id=None,
                reconciliation_status="Missing_Receipt",
            )
        )


def _seed_single_reimbursement_split_across_multiple_payments() -> None:
    """补一张审批单被两笔银行流水分批清账的 confirmed allocation 样本。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：这个样本故意不写 matched_transaction_id。
        # 多笔流水清同一张审批单时，审批表上的单值字段无法表达完整关系，
        # 下游 posting 必须改从 reconciliation_allocations 读取金额真相。
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_reimb_split_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 16, tzinfo=UTC),
                    "amount_minor": -4000,
                    "currency": "EUR",
                    "counterparty_name": "Employee Split",
                    "description": "Partial employee reimbursement payment 1",
                    "bank_reference": "REIMB-SPLIT-1",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -4000,
                },
                {
                    "id": "txn_reimb_split_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 17, tzinfo=UTC),
                    "amount_minor": -6000,
                    "currency": "EUR",
                    "counterparty_name": "Employee Split",
                    "description": "Partial employee reimbursement payment 2",
                    "bank_reference": "REIMB-SPLIT-2",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -6000,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_reimb_split_1",
                company_id="company_demo",
                ticket_type="reimbursement",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=10000,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_employee_1",
                counterparty_name="Employee Split",
                expected_date=datetime(2026, 4, 16, tzinfo=UTC),
                external_reference="REIMB-SPLIT",
                matched_transaction_id=None,
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification:txn_reimb_split_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_reimb_split_1",
                    "invoice_id": None,
                    "pcg_code": "6251",
                    "pcg_name_fr": "Voyages et deplacements",
                    "pcg_name_en": "Travel expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "approval_ticket_inference",
                    "reasoning": "seeded split reimbursement",
                    "matched_rule_id": None,
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification:txn_reimb_split_2",
                    "company_id": "company_demo",
                    "transaction_id": "txn_reimb_split_2",
                    "invoice_id": None,
                    "pcg_code": "6251",
                    "pcg_name_fr": "Voyages et deplacements",
                    "pcg_name_en": "Travel expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "approval_ticket_inference",
                    "reasoning": "seeded split reimbursement",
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
                    "id": "allocation_reimb_split_1",
                    "allocation_group_id": "allocation-group-reimb-split-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_split_1",
                    "bank_transaction_id": "txn_reimb_split_1",
                    "allocated_amount_minor": 4000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "auto_n_1",
                    "match_evidence_json": {"payment_execution_ref": "payref-reimb-split-1"},
                    "confidence": 0.97,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 16, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_reimb_split_2",
                    "allocation_group_id": "allocation-group-reimb-split-2",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_split_1",
                    "bank_transaction_id": "txn_reimb_split_2",
                    "allocated_amount_minor": 6000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "auto_n_1",
                    "match_evidence_json": {"payment_execution_ref": "payref-reimb-split-2"},
                    "confidence": 0.97,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 17, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )


def _seed_customer_collection_for_posting() -> None:
    """补一张收款审批单与到账流水的 confirmed allocation 样本。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：`customer_collection` 表达“客户实际回款清账”，不是收入确认。
        # 这个样本刻意只准备收款审批单和到账流水，用来守住 posting prepare/run 不应强制
        # 为 collection ticket 生成 revenue recognition 的业务边界。
        connection.execute(
            transactions.insert().values(
                id="txn_customer_collection_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 18, tzinfo=UTC),
                amount_minor=8800,
                currency="EUR",
                counterparty_name="Client Alpha SAS",
                description="Customer remittance INV-COL-001",
                bank_reference="COL-001",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=8800,
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_collection_posting_1",
                company_id="company_demo",
                ticket_type="customer_collection",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=8800,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_finance_1",
                counterparty_name="Client Alpha SAS",
                expected_date=datetime(2026, 4, 18, tzinfo=UTC),
                external_reference="COL-001",
                matched_transaction_id="txn_customer_collection_1",
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_customer_collection_1",
                company_id="company_demo",
                transaction_id="txn_customer_collection_1",
                invoice_id=None,
                pcg_code="706",
                pcg_name_fr="Prestations de services",
                pcg_name_en="Service revenue",
                classification_status="auto_classified",
                reconciliation_status="Matched",
                confidence=0.94,
                source="customer_collection_seed",
                reasoning="seeded customer collection posting example",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="auto_classified",
            )
        )
        connection.execute(
            reconciliation_allocations.insert().values(
                id="allocation_customer_collection_1",
                allocation_group_id="allocation-group-customer-collection-1",
                company_id="company_demo",
                source_object_type="approval_ticket",
                source_object_id="approval_collection_posting_1",
                bank_transaction_id="txn_customer_collection_1",
                allocated_amount_minor=8800,
                currency="EUR",
                allocation_direction="inbound",
                match_mode="auto_1_1",
                match_evidence_json={"collection_reference": "COL-001"},
                confidence=0.99,
                confirmed_by="user_finance_1",
                confirmed_at=datetime(2026, 4, 18, tzinfo=UTC),
                status="confirmed",
            )
        )
        _insert_customer_collection_posting_template(connection)


def _seed_unallocated_customer_collection_for_posting() -> None:
    """补一张未形成 confirmed allocation 的回款审批单。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：该样本有 matched_transaction_id，但故意不写 reconciliation_allocations，
        # 用来证明 posting 前置条件只相信 confirmed allocation，不把审批单字段当作清账真相。
        connection.execute(
            transactions.insert().values(
                id="txn_customer_collection_unallocated_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 19, tzinfo=UTC),
                amount_minor=6400,
                currency="EUR",
                counterparty_name="Client Beta SAS",
                description="Customer remittance COL-UNALLOCATED-001",
                bank_reference="COL-UNALLOCATED-001",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=6400,
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_collection_unallocated_1",
                company_id="company_demo",
                ticket_type="customer_collection",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=6400,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_finance_1",
                counterparty_name="Client Beta SAS",
                expected_date=datetime(2026, 4, 19, tzinfo=UTC),
                external_reference="COL-UNALLOCATED-001",
                matched_transaction_id="txn_customer_collection_unallocated_1",
                reconciliation_status="Matched",
            )
        )
        _insert_customer_collection_posting_template(connection)


def _seed_single_collection_payment_for_multiple_tickets() -> None:
    """补一笔到账流水清两张回款审批单的 confirmed allocation 样本。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：这个样本覆盖 `transaction -> 多 customer_collection tickets`。
        # settlement 金额必须来自两条 allocation 合计，并且只生成一个清账事件。
        connection.execute(
            transactions.insert().values(
                id="txn_customer_collection_batch_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 20, tzinfo=UTC),
                amount_minor=20850,
                currency="EUR",
                counterparty_name="Client Batch SAS",
                description="Customer remittance COL-BATCH-APR",
                bank_reference="COL-BATCH-APR",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=20850,
            )
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_collection_batch_a",
                    "company_id": "company_demo",
                    "ticket_type": "customer_collection",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 12050,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_finance_1",
                    "counterparty_name": "Client Batch SAS",
                    "expected_date": datetime(2026, 4, 20, tzinfo=UTC),
                    "external_reference": "COL-BATCH-A",
                    "matched_transaction_id": "txn_customer_collection_batch_1",
                    "reconciliation_status": "Matched",
                },
                {
                    "id": "approval_collection_batch_b",
                    "company_id": "company_demo",
                    "ticket_type": "customer_collection",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 8800,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_finance_1",
                    "counterparty_name": "Client Batch SAS",
                    "expected_date": datetime(2026, 4, 20, tzinfo=UTC),
                    "external_reference": "COL-BATCH-B",
                    "matched_transaction_id": "txn_customer_collection_batch_1",
                    "reconciliation_status": "Matched",
                },
            ],
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_customer_collection_batch_1",
                company_id="company_demo",
                transaction_id="txn_customer_collection_batch_1",
                invoice_id=None,
                pcg_code="411",
                pcg_name_fr="Clients",
                pcg_name_en="Customers",
                classification_status="auto_classified",
                reconciliation_status="Matched",
                confidence=0.96,
                source="customer_collection_seed",
                reasoning="seeded customer collection batch posting example",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="auto_classified",
            )
        )
        connection.execute(
            reconciliation_allocations.insert(),
            [
                {
                    "id": "allocation_customer_collection_batch_a",
                    "allocation_group_id": "allocation-group-customer-collection-batch-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_collection_batch_a",
                    "bank_transaction_id": "txn_customer_collection_batch_1",
                    "allocated_amount_minor": 12050,
                    "currency": "EUR",
                    "allocation_direction": "inbound",
                    "match_mode": "auto_n_1",
                    "match_evidence_json": {"collection_reference": "COL-BATCH-A"},
                    "confidence": 0.98,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 20, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_customer_collection_batch_b",
                    "allocation_group_id": "allocation-group-customer-collection-batch-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_collection_batch_b",
                    "bank_transaction_id": "txn_customer_collection_batch_1",
                    "allocated_amount_minor": 8800,
                    "currency": "EUR",
                    "allocation_direction": "inbound",
                    "match_mode": "auto_n_1",
                    "match_evidence_json": {"collection_reference": "COL-BATCH-B"},
                    "confidence": 0.98,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 20, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )
        _insert_customer_collection_posting_template(connection)


def _seed_single_collection_ticket_split_across_payments() -> None:
    """补一张回款审批单被两笔到账流水分批清账的 confirmed allocation 样本。"""

    with get_engine().begin() as connection:
        # AI 编辑注释：这个样本覆盖 `customer_collection ticket -> 多 transactions`。
        # 审批单 matched_transaction_id 故意留空，强制 posting 从 allocation truth 展开。
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_customer_collection_split_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 21, tzinfo=UTC),
                    "amount_minor": 12050,
                    "currency": "EUR",
                    "counterparty_name": "Client Split SAS",
                    "description": "Partial customer remittance 1",
                    "bank_reference": "COL-SPLIT-1",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": 12050,
                },
                {
                    "id": "txn_customer_collection_split_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 22, tzinfo=UTC),
                    "amount_minor": 8800,
                    "currency": "EUR",
                    "counterparty_name": "Client Split SAS",
                    "description": "Partial customer remittance 2",
                    "bank_reference": "COL-SPLIT-2",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": 8800,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_collection_split_1",
                company_id="company_demo",
                ticket_type="customer_collection",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=20850,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_finance_1",
                counterparty_name="Client Split SAS",
                expected_date=datetime(2026, 4, 21, tzinfo=UTC),
                external_reference="COL-SPLIT",
                matched_transaction_id=None,
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification:txn_customer_collection_split_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_customer_collection_split_1",
                    "invoice_id": None,
                    "pcg_code": "411",
                    "pcg_name_fr": "Clients",
                    "pcg_name_en": "Customers",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "customer_collection_seed",
                    "reasoning": "seeded split customer collection",
                    "matched_rule_id": None,
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification:txn_customer_collection_split_2",
                    "company_id": "company_demo",
                    "transaction_id": "txn_customer_collection_split_2",
                    "invoice_id": None,
                    "pcg_code": "411",
                    "pcg_name_fr": "Clients",
                    "pcg_name_en": "Customers",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "customer_collection_seed",
                    "reasoning": "seeded split customer collection",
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
                    "id": "allocation_customer_collection_split_1",
                    "allocation_group_id": "allocation-group-customer-collection-split-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_collection_split_1",
                    "bank_transaction_id": "txn_customer_collection_split_1",
                    "allocated_amount_minor": 12050,
                    "currency": "EUR",
                    "allocation_direction": "inbound",
                    "match_mode": "auto_1_n",
                    "match_evidence_json": {"collection_reference": "COL-SPLIT-1"},
                    "confidence": 0.97,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 21, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_customer_collection_split_2",
                    "allocation_group_id": "allocation-group-customer-collection-split-2",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_collection_split_1",
                    "bank_transaction_id": "txn_customer_collection_split_2",
                    "allocated_amount_minor": 8800,
                    "currency": "EUR",
                    "allocation_direction": "inbound",
                    "match_mode": "auto_1_n",
                    "match_evidence_json": {"collection_reference": "COL-SPLIT-2"},
                    "confidence": 0.97,
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 22, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )
        _insert_customer_collection_posting_template(connection)


def _insert_customer_collection_posting_template(connection: Connection) -> None:
    """插入 customer_collection 清账模板。"""

    connection.execute(
        posting_rule_templates.insert().values(
            id="tpl_customer_collection_v1",
            company_id="company_demo",
            template_code="tpl_customer_collection_v1",
            event_type="customer_collection",
            scenario_code="default",
            entry_mode="settlement",
            line_matrix_json=[
                {
                    "line_no": 1,
                    "side": "debit",
                    "pcg_selector": "512",
                    "amount_source": "amount_minor",
                },
                {
                    "line_no": 2,
                    "side": "credit",
                    "pcg_selector": "411",
                    "amount_source": "amount_minor",
                },
            ],
            dimension_policy_json={
                "requires_allocation_group": True,
                "requires_bank_match": True,
            },
            active_version=1,
            is_active=True,
        )
    )


def _extract_posting_task_events(
    caplog: pytest.LogCaptureFixture,
    *,
    tool_name: str,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "posting_telemetry %s" or not record.args:
            continue
        event = record.args[0] if isinstance(record.args, tuple) else record.args
        if not isinstance(event, dict):
            continue
        if event.get("event_type") not in {"task.created", "task.state_changed"}:
            continue
        if event.get("tool_name") != tool_name:
            continue
        events.append(event)
    return events


def _assert_posting_task_contract(
    events: list[dict[str, object]],
    *,
    expected_business_ref_type: str,
    expected_business_ref_id: str,
) -> None:
    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "task.state_changed",
    ]
    assert all(event["module"] == "reporting" for event in events)
    assert all(event["company_ref"] == "company_demo" for event in events)
    assert all(event["role"] == "finance" for event in events)
    assert all(event["channel"] == "desktop" for event in events)
    assert all(event["verification_status"] == "pending" for event in events)
    assert all(event["business_ref_type"] == expected_business_ref_type for event in events)
    assert all(event["business_ref_id"] == expected_business_ref_id for event in events)
    assert events[2]["next_task_state"] == "succeeded"


def _seed_collection_revenue_traceability_rows() -> None:
    """补充 collection/revenue traceability 只需要的最小测试数据。

    这里故意直接插入 `approval_tickets`、`approval_posting_links` 和
    `collection_revenue_links`，原因是本包只验证 posting detail 读模型如何外显
    bridge traceability，不需要把 prepare/run 写链路一并扩展成 collection/revenue
    正式过账流。这样可以把测试守护点收敛到“读取不猜测业务归属、只读 bridge 真相源”。
    """

    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_collection_1",
                    "company_id": "company_demo",
                    "ticket_type": "customer_collection",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 18000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Client A",
                },
                {
                    "id": "approval_collection_2",
                    "company_id": "company_demo",
                    "ticket_type": "customer_collection",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 9000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Client B",
                },
                {
                    "id": "approval_collection_missing",
                    "company_id": "company_demo",
                    "ticket_type": "customer_collection",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 5000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Client Missing",
                },
                {
                    "id": "approval_revenue_1",
                    "company_id": "company_demo",
                    "ticket_type": "revenue",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 12000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Revenue A",
                },
                {
                    "id": "approval_revenue_2",
                    "company_id": "company_demo",
                    "ticket_type": "revenue",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 15000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Revenue B",
                },
            ],
        )
        connection.execute(
            approval_posting_links.insert(),
            [
                {
                    "id": "plink_collection_1",
                    "company_id": "company_demo",
                    "ticket_id": "approval_collection_1",
                    "ticket_type": "customer_collection",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
                {
                    "id": "plink_collection_2",
                    "company_id": "company_demo",
                    "ticket_id": "approval_collection_2",
                    "ticket_type": "customer_collection",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
                {
                    "id": "plink_collection_missing",
                    "company_id": "company_demo",
                    "ticket_id": "approval_collection_missing",
                    "ticket_type": "customer_collection",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
                {
                    "id": "plink_revenue_1",
                    "company_id": "company_demo",
                    "ticket_id": "approval_revenue_1",
                    "ticket_type": "revenue",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
                {
                    "id": "plink_revenue_2",
                    "company_id": "company_demo",
                    "ticket_id": "approval_revenue_2",
                    "ticket_type": "revenue",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
            ],
        )
        connection.execute(
            collection_revenue_links.insert(),
            [
                {
                    "id": "bridge_collection_revenue_1",
                    "company_id": "company_demo",
                    "collection_ticket_id": "approval_collection_1",
                    "revenue_ticket_id": "approval_revenue_1",
                    "link_type": "settlement",
                    "linked_by": "user_finance_1",
                    "notes": "primary bridge",
                },
                {
                    "id": "bridge_collection_revenue_2",
                    "company_id": "company_demo",
                    "collection_ticket_id": "approval_collection_1",
                    "revenue_ticket_id": "approval_revenue_2",
                    "link_type": "settlement",
                    "linked_by": "user_finance_1",
                    "notes": "one collection to many revenue",
                },
                {
                    "id": "bridge_collection_revenue_3",
                    "company_id": "company_demo",
                    "collection_ticket_id": "approval_collection_2",
                    "revenue_ticket_id": "approval_revenue_1",
                    "link_type": "settlement",
                    "linked_by": "user_finance_1",
                    "notes": "many collection to one revenue",
                },
            ],
        )


def _seed_collection_revenue_link_write_candidates() -> None:
    """准备 collection/revenue bridge 写入口的最小真相数据。"""

    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_collection_write_1",
                    "company_id": "company_demo",
                    "ticket_type": "customer_collection",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 18000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Client Write A",
                },
                {
                    "id": "approval_revenue_write_1",
                    "company_id": "company_demo",
                    "ticket_type": "revenue",
                    "source_doc_id": "source_invoice_1",
                    "status": "approved",
                    "amount_minor": 18000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Revenue Write A",
                },
            ],
        )
        connection.execute(
            approval_posting_links.insert(),
            [
                {
                    "id": "plink_collection_write_1",
                    "company_id": "company_demo",
                    "ticket_id": "approval_collection_write_1",
                    "ticket_type": "customer_collection",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
                {
                    "id": "plink_revenue_write_1",
                    "company_id": "company_demo",
                    "ticket_id": "approval_revenue_write_1",
                    "ticket_type": "revenue",
                    "posting_status": "pending_posting",
                    "posting_refs_json": {},
                },
            ],
        )


def _seed_reversal_traceability_entry() -> None:
    """补一条带 reversal_of_entry_id 的凭证，守护 journal detail 的审计追溯外显。"""

    with get_engine().begin() as connection:
        connection.execute(
            accounting_events.insert().values(
                event_id="evt_reversal_trace_1",
                company_id="company_demo",
                event_type="reversal_or_adjustment",
                # AI 编辑注释：source_type 六值收敛后，journal_entry 来源统一归入
                # manual_adjustment；真实写路径里 posting_store 也会做同样命名收敛。
                source_type="manual_adjustment",
                source_id="jentry_original_1",
                source_version=1,
                scenario_code="generic",
                accounting_date=datetime(2026, 4, 12, tzinfo=UTC),
                amount_minor=12050,
                currency="EUR",
                idempotency_key="reversal-trace-1",
                status="posted",
                payload_json={"ticket_id": "approval_ticket_1"},
                created_by="user_finance_1",
            )
        )
        connection.execute(
            journal_entries.insert().values(
                id="jentry_reversal_1",
                company_id="company_demo",
                source_event_id="evt_reversal_trace_1",
                entry_no="REV-2026-0001",
                entry_date=datetime(2026, 4, 12, tzinfo=UTC),
                entry_type="reversal",
                status="posted",
                currency="EUR",
                description="reverse vendor settlement",
                reversal_of_entry_id="jentry_original_1",
                total_debit_minor=12050,
                total_credit_minor=12050,
                is_balanced=True,
                posted_at=datetime(2026, 4, 12, tzinfo=UTC),
                created_at=datetime(2026, 4, 12, tzinfo=UTC),
                updated_at=datetime(2026, 4, 12, tzinfo=UTC),
            )
        )
        connection.execute(
            journal_lines.insert(),
            [
                {
                    "id": "jline_reversal_1",
                    "entry_id": "jentry_reversal_1",
                    "line_no": 1,
                    "pcg_code": "401",
                    "debit_amount_minor": 0,
                    "credit_amount_minor": 12050,
                },
                {
                    "id": "jline_reversal_2",
                    "entry_id": "jentry_reversal_1",
                    "line_no": 2,
                    "pcg_code": "512",
                    "debit_amount_minor": 12050,
                    "credit_amount_minor": 0,
                },
            ],
        )


def test_posting_prepare_and_run_vendor_payment_flow(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_prepare_and_run_vendor_payment_flow
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    caplog.set_level(logging.INFO)

    prepared = client.post(
        "/api/posting/prepare",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )

    assert prepared.status_code == 200
    prepared_payload = prepared.json()
    assert prepared_payload["posting_status"] == "pending_posting"
    assert [item["event_type"] for item in prepared_payload["prepared_events"]] == [
        "expense_recognition",
        "supplier_settlement",
    ]
    assert _extract_posting_task_events(caplog, tool_name="run_posting") == []

    caplog.clear()
    posted = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )

    assert posted.status_code == 200
    payload = posted.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 2
    _assert_posting_task_contract(
        _extract_posting_task_events(caplog, tool_name="run_posting"),
        expected_business_ref_type="approval_ticket",
        expected_business_ref_id="approval_ticket_1",
    )

    link_response = client.get(
        "/api/posting/links/approval_ticket_1",
        headers=headers,
    )
    assert link_response.status_code == 200
    link_payload = link_response.json()
    assert link_payload["posting_status"] == "posted"
    assert len(link_payload["posting_refs"]["recognition_entry_ids"]) == 1
    assert len(link_payload["posting_refs"]["settlement_entry_ids"]) == 1

    entry_response = client.get(
        f"/api/journal-entries/{payload['posted_entry_ids'][0]}",
        headers=headers,
    )
    assert entry_response.status_code == 200
    assert entry_response.json()["status"] == "posted"

    caplog.clear()
    rerun = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert rerun.status_code == 200
    assert rerun.json()["posted_entry_ids"] == payload["posted_entry_ids"]
    _assert_posting_task_contract(
        _extract_posting_task_events(caplog, tool_name="run_posting"),
        expected_business_ref_type="approval_ticket",
        expected_business_ref_id="approval_ticket_1",
    )


def test_posting_link_detail_keeps_non_collection_chain_bridge_free() -> None:
    """非 collection/revenue 票据不应被强行挂上 bridge 依赖。"""

    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    posted = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert posted.status_code == 200

    link_response = client.get(
        "/api/posting/links/approval_ticket_1",
        headers=headers,
    )
    assert link_response.status_code == 200
    assert link_response.json()["payment_export_batch_no"] == "export-batch-1"
    assert link_response.json()["collection_revenue_bridge"] is None


def test_upsert_collection_revenue_link_persists_pair_and_surfaces_in_detail() -> None:
    """财务人工补链后，detail 读模型应直接外显正式 bridge row。"""

    _seed_collection_revenue_link_write_candidates()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/collection-revenue-links",
        headers=headers,
        json={
            "company_id": "company_demo",
            "collection_ticket_id": "approval_collection_write_1",
            "revenue_ticket_id": "approval_revenue_write_1",
            "link_type": "manual",
            "notes": "linked by finance review",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["collection_ticket_id"] == "approval_collection_write_1"
    assert payload["revenue_ticket_id"] == "approval_revenue_write_1"
    assert payload["link_type"] == "manual"
    assert payload["linked_by"] == "user_finance_1"
    assert payload["notes"] == "linked by finance review"

    with get_engine().begin() as connection:
        link_rows = list(
            connection.execute(select(collection_revenue_links)).mappings().all()
        )

    assert len(link_rows) == 1

    detail = client.get(
        "/api/posting/links/approval_revenue_write_1",
        headers=headers,
    )

    assert detail.status_code == 200
    bridge_payload = detail.json()["collection_revenue_bridge"]
    assert bridge_payload["status"] == "linked"
    assert bridge_payload["warning_codes"] == []
    assert bridge_payload["links"] == [payload]


def test_upsert_collection_revenue_link_is_idempotent_for_same_pair() -> None:
    """同一对 collection/revenue ticket 重复提交时不能生成重复 bridge row。"""

    _seed_collection_revenue_link_write_candidates()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    request_payload = {
        "company_id": "company_demo",
        "collection_ticket_id": "approval_collection_write_1",
        "revenue_ticket_id": "approval_revenue_write_1",
        "link_type": "manual",
        "notes": "linked by finance review",
    }

    first_response = client.post(
        "/api/posting/collection-revenue-links",
        headers=headers,
        json=request_payload,
    )
    second_response = client.post(
        "/api/posting/collection-revenue-links",
        headers=headers,
        json=request_payload,
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert second_response.json()["link_id"] == first_response.json()["link_id"]

    with get_engine().begin() as connection:
        link_rows = list(
            connection.execute(select(collection_revenue_links)).mappings().all()
        )

    assert len(link_rows) == 1


def test_upsert_collection_revenue_link_rejects_non_collection_ticket() -> None:
    """bridge 写入口不能把 vendor payment 之类的票据误写成 collection 侧。"""

    _seed_collection_revenue_link_write_candidates()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/collection-revenue-links",
        headers=headers,
        json={
            "company_id": "company_demo",
            "collection_ticket_id": "approval_ticket_1",
            "revenue_ticket_id": "approval_revenue_write_1",
            "link_type": "manual",
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "collection ticket must use customer_collection ticket_type"

    with get_engine().begin() as connection:
        link_rows = list(
            connection.execute(select(collection_revenue_links)).mappings().all()
        )

    assert link_rows == []


def test_journal_entry_detail_surfaces_reversal_reference() -> None:
    """journal detail 必须把 reversal_of_entry_id 对外返回，供审计链追溯。"""

    _seed_reversal_traceability_entry()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.get(
        "/api/journal-entries/jentry_reversal_1",
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["entry_type"] == "reversal"
    assert payload["reversal_of_entry_id"] == "jentry_original_1"
    assert payload["source_event_id"] == "evt_reversal_trace_1"


def test_posting_link_detail_surfaces_missing_collection_revenue_bridge() -> None:
    """collection/revenue traceability 缺 bridge 时必须显式返回 missing，而不是猜测归属。"""

    _seed_collection_revenue_traceability_rows()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.get(
        "/api/posting/links/approval_collection_missing",
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["collection_revenue_bridge"] == {
        "applicable": True,
        "ticket_role": "collection",
        "status": "missing",
        "warning_codes": ["collection_revenue_bridge_missing"],
        "links": [],
    }


def test_posting_link_detail_surfaces_one_collection_to_many_revenue_bridge() -> None:
    """一笔收款覆盖多笔收入时，读模型应直接返回 bridge rows，而不是复用 posting refs。"""

    _seed_collection_revenue_traceability_rows()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.get(
        "/api/posting/links/approval_collection_1",
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.json()
    bridge_payload = payload["collection_revenue_bridge"]
    assert bridge_payload["applicable"] is True
    assert bridge_payload["ticket_role"] == "collection"
    assert bridge_payload["status"] == "linked"
    assert bridge_payload["warning_codes"] == []
    assert {item["revenue_ticket_id"] for item in bridge_payload["links"]} == {
        "approval_revenue_1",
        "approval_revenue_2",
    }
    assert {item["collection_ticket_id"] for item in bridge_payload["links"]} == {
        "approval_collection_1",
    }


def test_posting_link_detail_surfaces_many_collection_to_one_revenue_bridge() -> None:
    """多笔收款结清同一收入时，revenue 侧读模型也必须直接显示 bridge rows。"""

    _seed_collection_revenue_traceability_rows()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.get(
        "/api/posting/links/approval_revenue_1",
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.json()
    bridge_payload = payload["collection_revenue_bridge"]
    assert bridge_payload["applicable"] is True
    assert bridge_payload["ticket_role"] == "revenue"
    assert bridge_payload["status"] == "linked"
    assert bridge_payload["warning_codes"] == []
    assert {item["collection_ticket_id"] for item in bridge_payload["links"]} == {
        "approval_collection_1",
        "approval_collection_2",
    }
    assert {item["revenue_ticket_id"] for item in bridge_payload["links"]} == {
        "approval_revenue_1",
    }


def test_posting_run_direct_bank_expense_flow(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_direct_bank_expense_flow
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "transaction_id": "txn_bank_fee_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 1
    _assert_posting_task_contract(
        _extract_posting_task_events(caplog, tool_name="run_posting"),
        expected_business_ref_type="transaction",
        expected_business_ref_id="txn_bank_fee_1",
    )


def test_posting_run_supports_single_payment_for_multiple_reimbursements() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_supports_single_payment_for_multiple_reimbursements
    一笔银行付款可以通过同一 allocation_group 清多张报销审批单；
    posting 不能再按 matched_transaction_id 假设最多只有一张审批单。
    """

    _seed_single_payment_for_multiple_reimbursements()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "transaction_id": "txn_reimb_batch_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 3

    with get_engine().begin() as connection:
        event_rows = list(
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type.in_(
                        (
                            "employee_reimbursement_recognition",
                            "employee_reimbursement_settlement",
                        )
                    ),
                )
                .order_by(
                    accounting_events.c.event_type.asc(),
                    accounting_events.c.amount_minor.asc(),
                )
            )
            .mappings()
            .all()
        )
        link_rows = list(
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id.in_(
                        ("approval_reimb_batch_a", "approval_reimb_batch_b")
                    )
                )
            )
            .mappings()
            .all()
        )

    assert [row["event_type"] for row in event_rows] == [
        "employee_reimbursement_recognition",
        "employee_reimbursement_recognition",
        "employee_reimbursement_settlement",
    ]
    assert {row["amount_minor"] for row in event_rows if "recognition" in row["event_type"]} == {
        4300,
        5700,
    }
    assert {
        row["amount_minor"]
        for row in event_rows
        if row["event_type"] == "employee_reimbursement_settlement"
    } == {10000}
    assert {row["posting_status"] for row in link_rows} == {"posted"}
    assert {
        tuple(row["posting_refs_json"]["allocation_group_ids"])
        for row in link_rows
    } == {("allocation-group-reimb-batch-1",)}


def test_posting_run_keeps_shared_group_partial_status_per_approval() -> None:
    """共享清账组不能把整组 settlement 金额都算给单张审批单。"""

    _seed_single_payment_for_multiple_reimbursements()
    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.update()
            .where(
                approval_tickets.c.id.in_(
                    ("approval_reimb_batch_a", "approval_reimb_batch_b")
                )
            )
            .values(amount_minor=10000)
        )

    client = TestClient(app)
    response = client.post(
        "/api/posting/run",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        json={"company_id": "company_demo", "transaction_id": "txn_reimb_batch_1"},
    )

    assert response.status_code == 200
    assert response.json()["posting_status"] == "partially_posted"
    with get_engine().begin() as connection:
        link_rows = list(
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id.in_(
                        ("approval_reimb_batch_a", "approval_reimb_batch_b")
                    )
                )
            )
            .mappings()
            .all()
        )
    assert {row["posting_status"] for row in link_rows} == {"partially_posted"}


def test_posting_run_from_single_approval_in_shared_group_uses_own_amount() -> None:
    """从单张审批入口触发 shared group 时，只按该审批自己的余额判断状态。"""

    _seed_single_payment_for_multiple_reimbursements()
    client = TestClient(app)
    response = client.post(
        "/api/posting/run",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        json={"company_id": "company_demo", "approval_ticket_id": "approval_reimb_batch_a"},
    )

    assert response.status_code == 200
    assert response.json()["posting_status"] == "posted"
    with get_engine().begin() as connection:
        link_rows = list(
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id.in_(
                        ("approval_reimb_batch_a", "approval_reimb_batch_b")
                    )
                )
            )
            .mappings()
            .all()
        )
    assert {row["posting_status"] for row in link_rows} == {"posted"}


def test_posting_run_uses_voucher_level_allocation_pcg_for_recognition() -> None:
    """
    同一审批单下多张凭证可以有不同 PCG；posting recognition 必须读取
    allocation line 的凭证级科目，而不是整张审批单或流水分类上的单一 PCG。
    """

    _seed_single_reimbursement_with_voucher_level_allocations()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "transaction_id": "txn_reimb_voucher_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 3

    with get_engine().begin() as connection:
        recognition_events = list(
            connection.execute(
                select(accounting_events)
                .where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type == "employee_reimbursement_recognition",
                )
                .order_by(accounting_events.c.amount_minor.asc())
            )
            .mappings()
            .all()
        )
        recognition_entry_ids = [
            row["id"]
            for row in connection.execute(
                select(journal_entries).where(
                    journal_entries.c.source_event_id.in_(
                        [row["event_id"] for row in recognition_events]
                    )
                )
            )
            .mappings()
            .all()
        ]
        recognition_debit_lines = list(
            connection.execute(
                select(journal_lines)
                .where(
                    journal_lines.c.entry_id.in_(recognition_entry_ids),
                    journal_lines.c.debit_amount_minor > 0,
                )
                .order_by(journal_lines.c.debit_amount_minor.asc())
            )
            .mappings()
            .all()
        )

    assert [
        (
            row["payload_json"]["source_line_id"],
            row["payload_json"]["pcg_code"],
            row["amount_minor"],
        )
        for row in recognition_events
    ] == [
        ("invoice_reimb_voucher_a", "626", 4000),
        ("invoice_reimb_voucher_b", "627", 6000),
    ]
    assert [
        (row["pcg_code"], row["debit_amount_minor"])
        for row in recognition_debit_lines
    ] == [("626", 4000), ("627", 6000)]


def test_posting_run_recognizes_approved_reimbursement_without_bank_transaction() -> None:
    """
    审批通过后的 recognition 不应等待银行流水。
    只要审批单绑定 confirmed voucher 且该凭证有可信 PCG，系统就应先确认
    费用与员工往来；后续银行流水只负责 settlement 清账。
    """

    _seed_approved_reimbursement_with_confirmed_voucher_without_bank()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_reimb_pending_payment_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "partially_posted"
    assert len(payload["posted_entry_ids"]) == 1

    with get_engine().begin() as connection:
        recognition_event = (
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type == "employee_reimbursement_recognition",
                    accounting_events.c.source_id == "invoice_reimb_pending_payment_1",
                )
            )
            .mappings()
            .one()
        )
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == "approval_reimb_pending_payment_1"
                )
            )
            .mappings()
            .one()
        )
        entry_row = (
            connection.execute(
                select(journal_entries).where(
                    journal_entries.c.source_event_id == recognition_event["event_id"]
                )
            )
            .mappings()
            .one()
        )
        debit_lines = list(
            connection.execute(
                select(journal_lines)
                .where(
                    journal_lines.c.entry_id == entry_row["id"],
                    journal_lines.c.debit_amount_minor > 0,
                )
                .order_by(journal_lines.c.line_no.asc())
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

    assert recognition_event["source_type"] == "approval_voucher"
    assert recognition_event["amount_minor"] == 12000
    assert recognition_event["payload_json"]["pcg_code"] == "6251"
    assert recognition_event["payload_json"]["transaction_id"] is None
    assert link_row["posting_status"] == "partially_posted"
    assert link_row["posting_refs_json"]["recognition_event_ids"] == [
        str(recognition_event["event_id"])
    ]
    assert link_row["posting_refs_json"]["settlement_event_ids"] == []
    assert [(row["pcg_code"], row["debit_amount_minor"]) for row in debit_lines] == [
        ("6251", 12000)
    ]
    assert [
        (item.status, item.original_amount_minor, item.remaining_amount_minor)
        for item in open_items
    ] == [("open", 12000, 12000)]


def test_posting_run_keeps_voucher_recognition_amount_when_split_paid() -> None:
    """同一凭证分多笔清账时，recognition 金额仍取凭证原始确认金额。"""

    _seed_approved_reimbursement_with_confirmed_voucher_without_bank()
    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_reimb_voucher_split_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 19, tzinfo=UTC),
                    "amount_minor": -4000,
                    "currency": "EUR",
                    "counterparty_name": "Employee Pending Payment",
                    "description": "Voucher split payment 1",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -4000,
                },
                {
                    "id": "txn_reimb_voucher_split_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 20, tzinfo=UTC),
                    "amount_minor": -8000,
                    "currency": "EUR",
                    "counterparty_name": "Employee Pending Payment",
                    "description": "Voucher split payment 2",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -8000,
                },
            ],
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification:txn_reimb_voucher_split_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_reimb_voucher_split_1",
                    "pcg_code": "6251",
                    "pcg_name_fr": "Voyages et deplacements",
                    "pcg_name_en": "Travel expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "approval_ticket_inference",
                    "reasoning": "seeded voucher split reimbursement",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification:txn_reimb_voucher_split_2",
                    "company_id": "company_demo",
                    "transaction_id": "txn_reimb_voucher_split_2",
                    "pcg_code": "6251",
                    "pcg_name_fr": "Voyages et deplacements",
                    "pcg_name_en": "Travel expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.95,
                    "source": "approval_ticket_inference",
                    "reasoning": "seeded voucher split reimbursement",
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
                    "id": "allocation_reimb_voucher_split_1",
                    "allocation_group_id": "allocation-group-reimb-voucher-split-1",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_pending_payment_1",
                    "source_line_id": "invoice_reimb_pending_payment_1",
                    "approval_ticket_id": "approval_reimb_pending_payment_1",
                    "invoice_id": "invoice_reimb_pending_payment_1",
                    "source_file_id": "source_reimb_pending_payment_1",
                    "bank_transaction_id": "txn_reimb_voucher_split_1",
                    "allocated_amount_minor": 4000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "allocated_pcg_code": "6251",
                    "allocation_basis": "manual_voucher",
                    "match_mode": "manual",
                    "match_evidence_json": {"source_line_id": "invoice_reimb_pending_payment_1"},
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 19, tzinfo=UTC),
                    "status": "confirmed",
                },
                {
                    "id": "allocation_reimb_voucher_split_2",
                    "allocation_group_id": "allocation-group-reimb-voucher-split-2",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "approval_reimb_pending_payment_1",
                    "source_line_id": "invoice_reimb_pending_payment_1",
                    "approval_ticket_id": "approval_reimb_pending_payment_1",
                    "invoice_id": "invoice_reimb_pending_payment_1",
                    "source_file_id": "source_reimb_pending_payment_1",
                    "bank_transaction_id": "txn_reimb_voucher_split_2",
                    "allocated_amount_minor": 8000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "allocated_pcg_code": "6251",
                    "allocation_basis": "manual_voucher",
                    "match_mode": "manual",
                    "match_evidence_json": {"source_line_id": "invoice_reimb_pending_payment_1"},
                    "confirmed_by": "user_finance_1",
                    "confirmed_at": datetime(2026, 4, 20, tzinfo=UTC),
                    "status": "confirmed",
                },
            ],
        )

    client = TestClient(app)
    response = client.post(
        "/api/posting/run",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_reimb_pending_payment_1",
        },
    )

    assert response.status_code == 200
    assert response.json()["posting_status"] == "posted"
    with get_engine().begin() as connection:
        recognition_events = list(
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.source_id == "invoice_reimb_pending_payment_1",
                    accounting_events.c.event_type == "employee_reimbursement_recognition",
                )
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
    assert [row["amount_minor"] for row in recognition_events] == [12000]
    assert [
        (item.status, item.original_amount_minor, item.settled_amount_minor)
        for item in open_items
    ] == [("settled", 12000, 12000)]


def test_posting_run_supports_single_reimbursement_split_across_multiple_payments() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_supports_single_reimbursement_split_across_multiple_payments
    一张审批单可以被多笔银行流水逐次清账；审批单上的 matched_transaction_id
    为空时，posting 也必须从 confirmed allocations 找到清账关系。
    """

    _seed_single_reimbursement_split_across_multiple_payments()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_reimb_split_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 3

    with get_engine().begin() as connection:
        event_rows = list(
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type.in_(
                        (
                            "employee_reimbursement_recognition",
                            "employee_reimbursement_settlement",
                        )
                    ),
                )
                .order_by(
                    accounting_events.c.event_type.asc(),
                    accounting_events.c.amount_minor.asc(),
                )
            )
            .mappings()
            .all()
        )
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == "approval_reimb_split_1"
                )
            )
            .mappings()
            .one()
        )
        open_items = project_open_items_for_approval(
            connection,
            company_id="company_demo",
            approval_ticket_id="approval_reimb_split_1",
            as_of_date=datetime(2026, 4, 30, tzinfo=UTC),
        )

    assert [row["event_type"] for row in event_rows] == [
        "employee_reimbursement_recognition",
        "employee_reimbursement_settlement",
        "employee_reimbursement_settlement",
    ]
    assert {
        row["amount_minor"]
        for row in event_rows
        if row["event_type"] == "employee_reimbursement_recognition"
    } == {10000}
    assert {
        row["amount_minor"]
        for row in event_rows
        if row["event_type"] == "employee_reimbursement_settlement"
    } == {4000, 6000}
    assert link_row["posting_status"] == "posted"
    assert set(link_row["posting_refs_json"]["allocation_group_ids"]) == {
        "allocation-group-reimb-split-1",
        "allocation-group-reimb-split-2",
    }
    assert [
        (item.status, item.original_amount_minor, item.settled_amount_minor)
        for item in open_items
    ] == [("settled", 10000, 10000)]


def test_posting_run_marks_partial_reimbursement_settlement_partially_posted() -> None:
    """
    一张审批单只清掉部分金额时，posting link 不能因为本轮 recognition 和
    settlement 都已 posted 就标成 fully posted；必须保留 partially_posted，
    直到 open item remaining 为 0。
    """

    _seed_single_reimbursement_split_across_multiple_payments()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "transaction_id": "txn_reimb_split_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "partially_posted"

    with get_engine().begin() as connection:
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == "approval_reimb_split_1"
                )
            )
            .mappings()
            .one()
        )
        open_items = project_open_items_for_approval(
            connection,
            company_id="company_demo",
            approval_ticket_id="approval_reimb_split_1",
            as_of_date=datetime(2026, 4, 30, tzinfo=UTC),
        )

    assert link_row["posting_status"] == "partially_posted"
    assert [
        (item.status, item.original_amount_minor, item.settled_amount_minor)
        for item in open_items
    ] == [("partially_settled", 10000, 4000)]


def test_posting_run_supports_customer_collection_without_revenue_recognition() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_supports_customer_collection_without_revenue_recognition
    收款审批单只表达客户到账清账；如果没有独立 revenue 审批单，posting 应只生成
    customer_collection settlement，不能为了满足统一流程而伪造 revenue recognition。
    """

    _seed_customer_collection_for_posting()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "transaction_id": "txn_customer_collection_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 1

    with get_engine().begin() as connection:
        event_rows = list(
            connection.execute(
                select(accounting_events)
                .where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type == "customer_collection",
                )
                .order_by(accounting_events.c.event_type.asc())
            )
            .mappings()
            .all()
        )
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == "approval_collection_posting_1"
                )
            )
            .mappings()
            .one()
        )
        line_rows = list(
            connection.execute(
                select(journal_lines)
                .where(journal_lines.c.entry_id == payload["posted_entry_ids"][0])
                .order_by(journal_lines.c.line_no.asc())
            )
            .mappings()
            .all()
        )

    assert [row["event_type"] for row in event_rows] == ["customer_collection"]
    assert link_row["posting_refs_json"]["recognition_event_ids"] == []
    assert link_row["posting_refs_json"]["settlement_event_ids"] == [
        event_rows[0]["event_id"]
    ]
    assert [
        (row["pcg_code"], row["debit_amount_minor"], row["credit_amount_minor"])
        for row in line_rows
    ] == [
        ("512", 8800, 0),
        ("411", 0, 8800),
    ]


def test_posting_prepare_requires_confirmed_allocation_for_customer_collection() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_prepare_requires_confirmed_allocation_for_customer_collection
    回款审批通过不等于银行到账清账；没有 confirmed allocation 时，prepare 只能返回
    skipped reason，不能提前准备 customer_collection 会计事件。
    """

    _seed_unallocated_customer_collection_for_posting()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/prepare",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_collection_unallocated_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["prepared_events"] == []
    assert payload["skipped_reason_codes"] == ["confirmed_allocation_required"]

    with get_engine().begin() as connection:
        event_rows = list(
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type == "customer_collection",
                )
            )
            .mappings()
            .all()
        )

    # AI 编辑注释：这里守住“审批状态”和“到账分摊”两条真相边界；没有分摊确认时，
    # 系统不能为了让 posting 链路继续前进而写入 draft accounting event。
    assert event_rows == []


def test_posting_run_supports_single_collection_payment_for_multiple_tickets() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_supports_single_collection_payment_for_multiple_tickets
    一笔客户到账可以清多张回款审批单；posting 应按 allocation_group 生成单个
    customer_collection settlement，而不是为每张审批单重复确认收入或重复落账。
    """

    _seed_single_collection_payment_for_multiple_tickets()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "transaction_id": "txn_customer_collection_batch_1",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["posting_status"] == "posted"
    assert len(payload["posted_entry_ids"]) == 1

    with get_engine().begin() as connection:
        event_row = (
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type == "customer_collection",
                )
            )
            .mappings()
            .one()
        )
        link_rows = list(
            connection.execute(
                select(approval_posting_links)
                .where(
                    approval_posting_links.c.ticket_id.in_(
                        (
                            "approval_collection_batch_a",
                            "approval_collection_batch_b",
                        )
                    )
                )
                .order_by(approval_posting_links.c.ticket_id.asc())
            )
            .mappings()
            .all()
        )
        line_rows = list(
            connection.execute(
                select(journal_lines)
                .where(journal_lines.c.entry_id == payload["posted_entry_ids"][0])
                .order_by(journal_lines.c.line_no.asc())
            )
            .mappings()
            .all()
        )

    assert event_row["amount_minor"] == 20850
    assert event_row["payload_json"]["ticket_ids"] == [
        "approval_collection_batch_a",
        "approval_collection_batch_b",
    ]
    assert {
        tuple(row["posting_refs_json"]["recognition_event_ids"]) for row in link_rows
    } == {()}
    assert {
        tuple(row["posting_refs_json"]["settlement_event_ids"]) for row in link_rows
    } == {(event_row["event_id"],)}
    assert [
        (row["pcg_code"], row["debit_amount_minor"], row["credit_amount_minor"])
        for row in line_rows
    ] == [
        ("512", 20850, 0),
        ("411", 0, 20850),
    ]


def test_posting_run_supports_single_collection_ticket_split_across_payments_idempotently() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_supports_single_collection_ticket_split_across_payments_idempotently
    一张回款审批单可以由多笔银行到账逐次清账；retry 必须复用既有
    accounting_events / journal_entries / journal_lines，不能重复生成正式凭证。
    """

    _seed_single_collection_ticket_split_across_payments()
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    request_json = {
        "company_id": "company_demo",
        "approval_ticket_id": "approval_collection_split_1",
    }

    first_response = client.post("/api/posting/run", headers=headers, json=request_json)

    assert first_response.status_code == 200
    first_payload = first_response.json()
    assert first_payload["posting_status"] == "posted"
    assert len(first_payload["posted_entry_ids"]) == 2

    with get_engine().begin() as connection:
        first_event_rows = list(
            connection.execute(
                select(accounting_events)
                .where(
                    accounting_events.c.company_id == "company_demo",
                    accounting_events.c.event_type == "customer_collection",
                )
                .order_by(accounting_events.c.amount_minor.asc())
            )
            .mappings()
            .all()
        )
        first_entry_rows = list(connection.execute(select(journal_entries)).mappings().all())
        first_line_rows = list(connection.execute(select(journal_lines)).mappings().all())
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == "approval_collection_split_1"
                )
            )
            .mappings()
            .one()
        )

    assert [row["amount_minor"] for row in first_event_rows] == [8800, 12050]
    assert set(link_row["posting_refs_json"]["allocation_group_ids"]) == {
        "allocation-group-customer-collection-split-1",
        "allocation-group-customer-collection-split-2",
    }
    assert set(link_row["posting_refs_json"]["bank_transaction_ids"]) == {
        "txn_customer_collection_split_1",
        "txn_customer_collection_split_2",
    }
    assert len(first_entry_rows) == 2
    assert len(first_line_rows) == 4
    debit_512_minor = sum(
        row["debit_amount_minor"] for row in first_line_rows if row["pcg_code"] == "512"
    )
    credit_411_minor = sum(
        row["credit_amount_minor"] for row in first_line_rows if row["pcg_code"] == "411"
    )
    assert debit_512_minor == 20850
    assert credit_411_minor == 20850

    second_response = client.post("/api/posting/run", headers=headers, json=request_json)

    assert second_response.status_code == 200
    second_payload = second_response.json()
    assert set(second_payload["posted_entry_ids"]) == set(first_payload["posted_entry_ids"])

    with get_engine().begin() as connection:
        event_count = connection.execute(select(accounting_events)).mappings().all()
        entry_count = connection.execute(select(journal_entries)).mappings().all()
        line_count = connection.execute(select(journal_lines)).mappings().all()

    # AI 编辑注释：重复 run 只能复用已 posted 的 settlement event 与 journal entry；
    # 这里用总行数约束避免幂等键退化时静默产生重复凭证。
    assert len(event_count) == 2
    assert len(entry_count) == 2
    assert len(line_count) == 4


@pytest.mark.parametrize("route_path", ["/api/posting/prepare", "/api/posting/run"])
def test_posting_write_routes_emit_canonical_share_deny(
    route_path: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """写入口改走 secondary guard 后，share deny 必须带上 canonical log 证据。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            route_path,
            headers={"X-Keeya-Session-Id": "share:report:reviewer-session"},
            json={
                "company_id": "company_demo",
                "approval_ticket_id": "approval_ticket_1",
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"
    assert _extract_posting_task_events(caplog, tool_name="run_posting") == []
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.share_scope_denied"
    )
    assert deny_event["object_type"] == "approval_ticket"
    assert deny_event["object_id"] == "approval_ticket_1"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.share_scope_denied")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


@pytest.mark.parametrize("route_path", ["/api/posting/prepare", "/api/posting/run"])
def test_posting_write_routes_reject_owner_outside_finance_path(
    route_path: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """owner 在当前阶段不应通过这两个写入口触发正式 posting 写链路。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            route_path,
            headers={"X-Keeya-Session-Id": "web:desktop:owner-session"},
            json={
                "company_id": "company_demo",
                "approval_ticket_id": "approval_ticket_1",
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "write access is restricted for this target"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_write_denied"
    )
    assert deny_event["object_type"] == "approval_ticket"
    assert deny_event["object_id"] == "approval_ticket_1"
    assert deny_event["reason_code"] == "write_scope_restricted"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_write_denied")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is not None
    assert audit_row["actor_id"] == "user_owner_1"
    assert audit_row["company_id"] == "company_demo"


@pytest.mark.parametrize(
    ("route_path", "payload", "expected_object_type", "expected_object_id"),
    [
        (
            "/api/posting/prepare",
            {"company_id": "company_demo", "approval_ticket_id": "missing-ticket"},
            "approval_ticket",
            "missing-ticket",
        ),
        (
            "/api/posting/run",
            {"company_id": "company_demo", "transaction_id": "missing-transaction"},
            "transaction",
            "missing-transaction",
        ),
    ],
)
def test_posting_write_routes_surface_unresolved_target_from_secondary_guard(
    route_path: str,
    payload: dict[str, str],
    expected_object_type: str,
    expected_object_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """缺少稳定对象时，应先走 canonical unresolved deny，而不是落到业务层 404。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            route_path,
            headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
            json=payload,
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == expected_object_type
    assert deny_event["object_id"] == expected_object_id
    assert deny_event["reason_code"] == "object_target_unresolved"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_target_unresolved")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


@pytest.mark.parametrize(
    ("route_path", "payload", "expected_object_type", "expected_object_id"),
    [
        (
            "/api/posting/prepare",
            {"company_id": "company_other", "approval_ticket_id": "approval_ticket_1"},
            "approval_ticket",
            "approval_ticket_1",
        ),
        (
            "/api/posting/run",
            {"company_id": "company_other", "transaction_id": "txn_vendor_1"},
            "transaction",
            "txn_vendor_1",
        ),
    ],
)
def test_posting_write_routes_reject_company_mismatch_before_unresolved(
    route_path: str,
    payload: dict[str, str],
    expected_object_type: str,
    expected_object_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """请求 company_id 与 auth context 不匹配时，应优先产出 canonical scope mismatch deny。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            route_path,
            headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
            json=payload,
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "target company_id does not match auth context"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.scope_mismatch_denied"
    )
    assert deny_event["object_type"] == expected_object_type
    assert deny_event["object_id"] == expected_object_id
    assert deny_event["reason_code"] == "target_company_mismatch"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.scope_mismatch_denied")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


@pytest.mark.parametrize("route_path", ["/api/posting/prepare", "/api/posting/run"])
def test_posting_write_routes_require_exactly_one_target(route_path: str) -> None:
    """posting 写入口必须共享同一条 XOR 目标约束，避免 auth 与业务层各自漂移。"""
    client = TestClient(app)

    response = client.post(
        route_path,
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "transaction_id": "txn_vendor_1",
        },
    )

    assert response.status_code == 400
    assert (
        response.json()["detail"]
        == "exactly one of approval_ticket_id or transaction_id is required"
    )


def test_posting_detail_routes_reject_owner_outside_approval_context(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_detail_routes_reject_owner_outside_approval_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}

    posted = client.post(
        "/api/posting/run",
        headers=finance_headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert posted.status_code == 200
    entry_id = posted.json()["posted_entry_ids"][0]

    with caplog.at_level(logging.INFO):
        link_response = client.get(
            "/api/posting/links/approval_ticket_1",
            headers=owner_headers,
        )
        entry_response = client.get(
            f"/api/journal-entries/{entry_id}",
            headers=owner_headers,
        )

    assert link_response.status_code == 403
    assert entry_response.status_code == 403
    deny_events = [
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.owner_summary_only_denied"
    ]
    assert {event["object_type"] for event in deny_events} == {
        "approval_ticket",
        "journal_entry",
    }


def test_journal_entry_missing_entry_hits_unresolved_deny_without_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_journal_entry_missing_entry_hits_unresolved_deny_without_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.get(
            "/api/journal-entries/missing-entry",
            headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == "journal_entry"
    assert deny_event["object_id"] == "missing-entry"
    assert deny_event["reason_code"] == "object_target_unresolved"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_target_unresolved")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


def test_posting_run_persists_expected_truth_rows() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_persists_expected_truth_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert response.status_code == 200

    with get_engine().begin() as connection:
        event_rows = list(connection.execute(select(accounting_events)).mappings().all())
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == "approval_ticket_1"
                )
            )
            .mappings()
            .one()
        )
        entry_rows = list(connection.execute(select(journal_entries)).mappings().all())
        line_rows = list(connection.execute(select(journal_lines)).mappings().all())
        balance_rows = list(connection.execute(select(ledger_account_balances)).mappings().all())

    assert len(event_rows) == 2
    assert all(row["status"] == "posted" for row in event_rows)
    assert link_row["posting_status"] == "posted"
    assert link_row["payment_export_batch_no"] == "export-batch-1"
    assert len(entry_rows) == 2
    assert len(line_rows) == 4
    assert {row["pcg_code"] for row in balance_rows} == {"401", "512", "626"}


def test_posting_run_carries_forward_opening_balances_across_periods() -> None:
    """
    测试说明：
    测试场景标识：
    test_posting_run_carries_forward_opening_balances_across_periods
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    first_response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert first_response.status_code == 200

    _seed_follow_up_vendor_payment()

    second_response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_2",
        },
    )
    assert second_response.status_code == 200

    with get_engine().begin() as connection:
        april_telecom_balance = (
            connection.execute(
                select(ledger_account_balances).where(
                    ledger_account_balances.c.company_id == "company_demo",
                    ledger_account_balances.c.period_key == "2026-04",
                    ledger_account_balances.c.pcg_code == "626",
                )
            )
            .mappings()
            .one()
        )
        may_telecom_balance = (
            connection.execute(
                select(ledger_account_balances).where(
                    ledger_account_balances.c.company_id == "company_demo",
                    ledger_account_balances.c.period_key == "2026-05",
                    ledger_account_balances.c.pcg_code == "626",
                )
            )
            .mappings()
            .one()
        )

    assert april_telecom_balance["closing_debit_minor"] == 12050
    assert may_telecom_balance["opening_debit_minor"] == 12050
    assert may_telecom_balance["opening_credit_minor"] == 0
    assert may_telecom_balance["period_debit_minor"] == 8050
    assert may_telecom_balance["closing_debit_minor"] == 20100


def _seed_follow_up_vendor_payment() -> None:
    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert().values(
                id="txn_vendor_2",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 5, 5, tzinfo=UTC),
                amount_minor=-8050,
                currency="EUR",
                counterparty_name="Orange Business",
                description="Orange invoice FAC-2026-002",
                bank_reference="FAC-2026-002",
                reconciliation_status="Matched",
                original_currency="EUR",
                original_amount_minor=-8050,
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_2",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="source_invoice_1",
                status="approved",
                amount_minor=8050,
                currency="EUR",
                source_channel="desktop",
                applicant_id="user_employee_1",
                counterparty_name="Orange Business",
                expected_date=datetime(2026, 5, 5, tzinfo=UTC),
                due_date=datetime(2026, 5, 31, tzinfo=UTC),
                external_reference="FAC-2026-002",
                matched_transaction_id="txn_vendor_2",
                reconciliation_status="Matched",
            )
        )
        connection.execute(
            classifications.insert().values(
                id="classification:txn_vendor_2",
                company_id="company_demo",
                transaction_id="txn_vendor_2",
                invoice_id=None,
                pcg_code="626",
                pcg_name_fr="Frais postaux et telecommunications",
                pcg_name_en="Telecom and Internet",
                classification_status="auto_classified",
                reconciliation_status="Matched",
                confidence=0.95,
                source="invoice_inference",
                reasoning="deterministic invoice inference",
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status="auto_classified",
            )
        )
        connection.execute(
            reconciliation_allocations.insert().values(
                id="allocation_vendor_2",
                allocation_group_id="allocation-group-vendor-2",
                company_id="company_demo",
                source_object_type="payment",
                source_object_id="approval_ticket_2",
                bank_transaction_id="txn_vendor_2",
                allocated_amount_minor=8050,
                currency="EUR",
                allocation_direction="outbound",
                match_mode="auto_1_1",
                match_evidence_json={
                    "payment_execution_ref": "payref-2",
                    "payment_export_batch_no": "export-batch-2",
                },
                confidence=1.0,
                confirmed_by="user_finance_1",
                confirmed_at=datetime(2026, 5, 5, tzinfo=UTC),
                status="confirmed",
            )
        )


def test_run_posting_persists_posting_batch_anchor() -> None:
    # 这里显式复用文件顶部的 autouse fixture：
    # fixture 已经为当前用例准备好独立 sqlite runtime，并完成 env + engine cache 切换。
    # 如果在测试体内再次调用 _seed_wave_d_runtime_db(tmp_path)，会对同一数据库重复插入
    # `company_demo` 等基线数据，导致唯一键冲突，掩盖真正想验证的 posting batch 行为。
    """
    测试说明：
    测试场景标识：
    test_run_posting_persists_posting_batch_anchor
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )

    assert response.status_code == 200

    with get_engine().begin() as connection:
        entry_row = (
            connection.execute(
                select(journal_entries).where(
                    journal_entries.c.company_id == "company_demo",
                )
            )
            .mappings()
            .first()
        )
        assert entry_row is not None
        assert entry_row["posting_batch_id"] is not None

        batch_row = (
            connection.execute(
                select(posting_batches).where(
                    posting_batches.c.id == entry_row["posting_batch_id"],
                )
            )
            .mappings()
            .one()
        )
        assert batch_row["company_id"] == "company_demo"
        assert batch_row["status"] == "posted"


def test_run_posting_rejects_closed_accounting_period() -> None:
    # 这里同样复用 autouse fixture 提供的 runtime db，
    # 只在既有基线上补一条 hard_closed 的 accounting_periods 记录，
    # 保证用例真正验证的是“写路径 period gate 会阻断 posting”，而不是测试 seed 自己冲突。
    """
    测试说明：
    测试场景标识：
    test_run_posting_rejects_closed_accounting_period
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    with get_engine().begin() as connection:
        connection.execute(
            accounting_periods.insert().values(
                id="period_company_demo_2026_04",
                company_id="company_demo",
                fiscal_year=2026,
                period_key="2026-04",
                status="hard_closed",
                lock_version=1,
                closed_by="user_finance_1",
                close_reason="close period before rerun",
            )
        )

    response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "period_closed_for_posting"


def test_run_posting_mixed_status_rerun_only_batches_rewritten_events() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_posting_mixed_status_rerun_only_batches_rewritten_events
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    first_response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert first_response.status_code == 200

    with get_engine().begin() as connection:
        event_rows = list(
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.company_id == "company_demo",
                )
            )
            .mappings()
            .all()
        )
        settlement_event = next(
            row for row in event_rows if row["event_type"] == "supplier_settlement"
        )
        recognition_event = next(
            row for row in event_rows if row["event_type"] == "expense_recognition"
        )
        # 这个回归场景模拟“同一 posting 目标下一部分事件需要重跑、另一部分事件只复用旧凭证”。
        # 我们只把 settlement 事件打回 drafted，保留 recognition 为 posted，
        # 然后验证第二次 run 创建的新 batch 只锚定这次真正被重写的 settlement event。
        connection.execute(
            accounting_events.update()
            .where(accounting_events.c.event_id == settlement_event["event_id"])
            .values(
                status="drafted",
                updated_at=datetime.now(UTC),
            )
        )

    second_response = client.post(
        "/api/posting/run",
        headers=headers,
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
        },
    )
    assert second_response.status_code == 200

    with get_engine().begin() as connection:
        batch_rows = list(
            connection.execute(
                select(posting_batches)
                .where(posting_batches.c.company_id == "company_demo")
                .order_by(posting_batches.c.created_at.asc())
            )
            .mappings()
            .all()
        )
        latest_batch = batch_rows[-1]
        latest_batch_entry_rows = list(
            connection.execute(
                select(journal_entries).where(
                    journal_entries.c.posting_batch_id == latest_batch["id"],
                )
            )
            .mappings()
            .all()
        )
        recognition_entry_row = (
            connection.execute(
                select(journal_entries).where(
                    journal_entries.c.source_event_id == recognition_event["event_id"],
                )
            )
            .mappings()
            .one()
        )

    assert len(batch_rows) == 2
    assert latest_batch["source_event_ids_json"] == [settlement_event["event_id"]]
    assert [row["source_event_id"] for row in latest_batch_entry_rows] == [
        settlement_event["event_id"]
    ]
    assert recognition_entry_row["posting_batch_id"] != latest_batch["id"]
