from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.application.classification import upsert_manual_classification
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import upsert_ocr_invoice_record
from keeya_api.routers.classification import router as classification_router
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ManualClassificationUpsertRequestContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    VerificationStatus,
)
from keeya_skills.result import SkillResult
from migrations.schema import (
    approval_tickets,
    approval_transaction_matches,
    audit_logs,
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    invoices,
    metadata,
    pcg_categories,
    preset_keyword_rule_overrides,
    preset_keyword_rules,
    reconciliation_allocations,
    sessions,
    source_files,
    transactions,
    user_company_access,
    users,
)

app = FastAPI()
app.include_router(classification_router)


def _seed_wave_b_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'wave_b_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(users.insert().values(id="user_owner_1", email="owner@example.com"))
        connection.execute(
            user_company_access.insert().values(
                id="access_finance_1",
                company_id="company_demo",
                user_id="user_finance_1",
                role="finance",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_owner_1",
                company_id="company_demo",
                user_id="user_owner_1",
                role="owner",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="web:desktop:finance-session",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_type="user",
                channel="desktop",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="web:desktop:owner-session",
                company_id="company_demo",
                actor_id="user_owner_1",
                actor_type="user",
                channel="desktop",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="share:report:reviewer-session",
                company_id="company_demo",
                actor_id="reviewer@example.com",
                actor_type="reviewer",
                channel="share",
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
            invoices.insert().values(
                id="invoice_telecom_1",
                company_id="company_demo",
                source_file_id="source_invoice_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Orange Business",
                invoice_number="FAC-2026-001",
                invoice_date=datetime(2026, 4, 9, tzinfo=UTC),
                invoice_amount_minor=12050,
                currency="EUR",
                suggested_pcg_code="626",
                ocr_confidence=0.99,
                invoice_status="confirmed",
            )
        )
        upsert_ocr_invoice_record(
            connection,
            company_id="company_demo",
            invoice_id="invoice_expense_1",
            source_file_id="source_invoice_expense_1",
            job_id="job:source_invoice_expense_1",
            raw_values=None,
            normalized_values=None,
            confirmed_fields={
                "supplier_name": "Hotel Demo",
                "invoice_date": "2025-01-01",
                "amount_ttc": 500.0,
                "currency": "EUR",
            },
            override_by="user_finance_1",
            override_reason="test fixture",
            override_at=datetime(2025, 1, 1, tzinfo=UTC),
            now=datetime(2025, 1, 1, tzinfo=UTC),
        )
        upsert_ocr_invoice_record(
            connection,
            company_id="company_demo",
            invoice_id="invoice_telecom_1",
            source_file_id="source_invoice_1",
            job_id="job:source_invoice_1",
            raw_values=None,
            normalized_values=None,
            confirmed_fields={
                "supplier_name": "Orange Business",
                "invoice_date": "2026-04-09",
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            override_by="user_finance_1",
            override_reason="test fixture",
            override_at=datetime(2026, 4, 9, tzinfo=UTC),
            now=datetime(2026, 4, 9, tzinfo=UTC),
        )
        connection.execute(
            source_files.insert().values(
                id="source_invoice_2",
                company_id="company_demo",
                storage_key="uploads/source_invoice_2.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-source-invoice-2",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_telecom_2",
                company_id="company_demo",
                source_file_id="source_invoice_2",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Orange Business",
                invoice_number="FAC-2026-002",
                invoice_date=datetime(2026, 4, 12, tzinfo=UTC),
                invoice_amount_minor=8800,
                currency="EUR",
                suggested_pcg_code=None,
                ocr_confidence=0.95,
                invoice_status="confirmed",
            )
        )
        upsert_ocr_invoice_record(
            connection,
            company_id="company_demo",
            invoice_id="invoice_telecom_2",
            source_file_id="source_invoice_2",
            job_id="job:source_invoice_2",
            raw_values=None,
            normalized_values=None,
            confirmed_fields={
                "supplier_name": "Orange Business",
                "invoice_date": "2026-04-12",
                "amount_ttc": 88.0,
                "currency": "EUR",
            },
            override_by="user_finance_1",
            override_reason="test fixture",
            override_at=datetime(2026, 4, 12, tzinfo=UTC),
            now=datetime(2026, 4, 12, tzinfo=UTC),
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_1",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="invoice_telecom_1",
                status="approved",
                amount_minor=12050,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=["source_invoice_1"],
                counterparty_name="Orange Business",
                expected_date=datetime(2026, 4, 10, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference="FAC-2026-001",
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_2",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="invoice_telecom_2",
                status="approved",
                amount_minor=8800,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=["source_invoice_2"],
                counterparty_name="Orange Business",
                expected_date=datetime(2026, 4, 13, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference="FAC-2026-002",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_telecom_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 10, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-001",
                    "bank_reference": "FAC-2026-001",
                    "reconciliation_status": "pending",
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
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -1599,
                },
                {
                    "id": "txn_telecom_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 13, tzinfo=UTC),
                    "amount_minor": -8800,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "ORANGE TELECOM APRIL FAC-2026-002",
                    "bank_reference": "FAC-2026-002",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -8800,
                },
                {
                    "id": "txn_service_revenue_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 15, tzinfo=UTC),
                    "amount_minor": 215000,
                    "currency": "EUR",
                    "counterparty_name": "Customer Alpha",
                    "description": "MONTHLY SUBSCRIPTION INVOICE APRIL",
                    "bank_reference": "SUBSCRIPTION-APRIL",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": 215000,
                },
            ],
        )
        connection.execute(
            pcg_categories.insert(),
            [
                {
                    "pcg_code": "626",
                    "pcg_class": 6,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Frais postaux et telecommunications",
                    "label_en": "Telecom and Internet",
                    "label_zh": "通信与网络费用",
                    "display_name_sme": "Phone and Internet",
                    "display_name_fr": "Telecom Ledger",
                    "display_name_en": "Telecom & Internet",
                    "display_name_zh": "通信与网络",
                    "balance_direction": "DEBIT",
                    "needs_invoice": True,
                    "industry_scope": ["generic", "service"],
                    "report_bucket": "telecom",
                    "allow_manual_classification": True,
                    "icon": "phone",
                    "color": "#2563eb",
                    "is_active": True,
                },
                {
                    "pcg_code": "627",
                    "pcg_class": 6,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Services bancaires et assimiles",
                    "label_en": "Bank Fees",
                    "label_zh": "银行手续费",
                    "display_name_sme": "Bank Fees",
                    "display_name_fr": "Bank Fees",
                    "display_name_en": "Bank Fees",
                    "display_name_zh": "银行手续费",
                    "balance_direction": "DEBIT",
                    "needs_invoice": False,
                    "industry_scope": ["generic"],
                    "report_bucket": "bank_fees",
                    "allow_manual_classification": True,
                    "icon": "landmark",
                    "color": "#0891b2",
                    "is_active": True,
                },
                {
                    "pcg_code": "411",
                    "pcg_class": 4,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Clients",
                    "label_en": "Customers",
                    "label_zh": "客户",
                    "display_name_sme": "Customer Receivables",
                    "display_name_fr": "Customer Receivables",
                    "display_name_en": "Customer Receivables",
                    "display_name_zh": "客户应收款",
                    "balance_direction": "DEBIT",
                    "needs_invoice": False,
                    "industry_scope": ["generic", "service"],
                    "report_bucket": "customers",
                    "allow_manual_classification": True,
                    "icon": "users",
                    "color": "#2563eb",
                    "is_active": True,
                },
                {
                    "pcg_code": "706",
                    "pcg_class": 7,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Prestations de services",
                    "label_en": "Service Revenue",
                    "label_zh": "服务收入",
                    "display_name_sme": "Service Revenue",
                    "display_name_fr": "Service Revenue",
                    "display_name_en": "Service Revenue",
                    "display_name_zh": "服务收入",
                    "balance_direction": "CREDIT",
                    "needs_invoice": False,
                    "industry_scope": ["service"],
                    "report_bucket": "service_revenue",
                    "allow_manual_classification": True,
                    "icon": "briefcase-business",
                    "color": "#15803d",
                    "is_active": True,
                },
                {
                    "pcg_code": "707",
                    "pcg_class": 7,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Ventes de marchandises",
                    "label_en": "Sales Revenue",
                    "label_zh": "销售收入",
                    "display_name_sme": "Sales Revenue",
                    "display_name_fr": "Sales Revenue",
                    "display_name_en": "Sales Revenue",
                    "display_name_zh": "销售收入",
                    "balance_direction": "CREDIT",
                    "needs_invoice": False,
                    "industry_scope": ["generic", "retail"],
                    "report_bucket": "goods_revenue",
                    "allow_manual_classification": True,
                    "icon": "shopping-cart",
                    "color": "#16a34a",
                    "is_active": True,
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
                industry_type="service",
                functional_currency="EUR",
                fiscal_year_start="2025-01-01",
                is_active=True,
            )
        )
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_bank_fee",
                rule_name="银行手续费",
                keywords=["BANK CHARGE", "COMM & CHARGES"],
                match_field="counterparty_or_description",
                match_mode="contains_any",
                default_pcg_code="627",
                confidence=0.99,
                priority=100,
                source_scope="system",
                is_active=True,
            )
        )
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_sales",
                rule_name="服务收入",
                keywords=["SUBSCRIPTION", "INVOICE"],
                match_field="counterparty_or_description",
                match_mode="contains_any",
                default_pcg_code="707",
                confidence=0.9,
                priority=80,
                source_scope="system",
                is_active=True,
            )
        )
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_subscription_receivable",
                rule_name="订阅回款待核",
                keywords=["SUBSCRIPTION"],
                match_field="counterparty_or_description",
                match_mode="contains_any",
                default_pcg_code="411",
                confidence=0.88,
                priority=100,
                source_scope="system",
                is_active=True,
            )
        )
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_telecom",
                rule_name="通信与网络费用",
                keywords=["ORANGE", "TELECOM", "INTERNET"],
                match_field="counterparty_or_description",
                match_mode="contains_any",
                default_pcg_code="626",
                confidence=0.92,
                priority=95,
                source_scope="system",
                is_active=True,
            )
        )
        connection.execute(
            preset_keyword_rule_overrides.insert().values(
                rule_id="rule_sales",
                industry_type="service",
                override_pcg_code="706",
                confidence_override=0.95,
                priority_override=120,
            )
        )
        connection.execute(
            preset_keyword_rule_overrides.insert().values(
                rule_id="rule_sales",
                industry_type="retail",
                override_pcg_code="707",
                confidence_override=0.85,
                priority_override=110,
            )
        )

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def wave_b_runtime_db(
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


def _verifier_pass_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={
            "verdict": "PASS",
            "reason_codes": ["verifier_passed"],
            "provider_error_code": None,
            "degraded": False,
        },
    )


def _auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _owner_auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:owner-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _share_auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "share:report:reviewer-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _insert_wave_b_transaction(
    *,
    transaction_id: str,
    counterparty_name: str,
    description: str,
    bank_reference: str,
    amount_minor: int = -3100,
) -> None:
    """补最小交易 fixture，专门给新增分类分支做回归验证。"""

    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert().values(
                id=transaction_id,
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 19, tzinfo=UTC),
                amount_minor=amount_minor,
                currency="EUR",
                counterparty_name=counterparty_name,
                description=description,
                bank_reference=bank_reference,
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=amount_minor,
            )
        )


def _llm_skill_result(
    *,
    status: str = "succeeded",
    pcg_code: str | None = "626",
    confidence: float | None = 0.81,
    reasoning: str = "LLM fallback classified this transaction as telecom expense.",
) -> SkillResult:
    """生成最小 skill 结果，守护 fallback 只消费约定字段。"""

    payload: dict[str, object] = {"message": "classification fallback completed"}
    if pcg_code is not None:
        payload["pcg_code"] = pcg_code
    if confidence is not None:
        payload["confidence"] = confidence
    payload["reasoning"] = reasoning
    return SkillResult(
        skill="reconciliation",
        action="classify_transactions",
        status=status,
        payload=payload,
    )


def _finance_auth_context_without_rule_write() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["classification.reclassify"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _extract_classification_task_events(
    caplog: pytest.LogCaptureFixture,
    *,
    tool_name: str,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "classification_telemetry %s" or not record.args:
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


def _assert_classification_task_contract(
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
    assert all(event["module"] == "classification" for event in events)
    assert all(event["company_ref"] == "company_demo" for event in events)
    assert all(event["role"] == "finance" for event in events)
    assert all(event["channel"] == "desktop" for event in events)
    assert all(event["verification_status"] == "pending" for event in events)
    assert all(event["business_ref_type"] == expected_business_ref_type for event in events)
    assert all(event["business_ref_id"] == expected_business_ref_id for event in events)
    assert events[2]["next_task_state"] == "succeeded"


def test_get_pcg_categories_returns_localized_display_name() -> None:
    """
    测试说明：
    测试场景标识：
    test_get_pcg_categories_returns_localized_display_name
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get(
        "/api/pcg-categories",
        params={"locale": "zh-CN"},
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    telecom_item = next(item for item in payload["items"] if item["pcg_code"] == "626")
    assert telecom_item["display_name"] == "通信与网络"
    assert payload["total"] == 5


def test_get_pcg_categories_prefers_business_friendly_display_name_for_owner_view() -> None:
    """
    测试说明：
    测试场景标识：
    test_get_pcg_categories_prefers_business_friendly_display_name_for_owner_view
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get(
        "/api/pcg-categories",
        params={"locale": "fr-FR"},
        headers=_owner_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    telecom_item = next(item for item in payload["items"] if item["pcg_code"] == "626")
    assert telecom_item["display_name"] == "Phone and Internet"


def test_put_transaction_classify_upserts_user_corrected_result() -> None:
    """
    测试说明：
    测试场景标识：
    test_put_transaction_classify_upserts_user_corrected_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.put(
        "/api/transactions/txn_bank_fee_1/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "626",
            "reasoning": "Finance manually moved this bank charge into telecom bucket.",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["classification_status"] == "user_corrected"
    assert payload["source"] == "manual_correction"
    assert payload["confidence"] == 1.0

    with get_engine().begin() as connection:
        record = (
            connection.execute(
                select(classifications).where(classifications.c.transaction_id == "txn_bank_fee_1")
            )
            .mappings()
            .one()
        )

    assert record["pcg_code"] == "626"
    assert record["classification_status"] == "user_corrected"
    assert record["source"] == "manual_correction"
    assert record["version_no"] == 1


def test_put_transaction_classify_apply_to_future_writes_rule_topic_and_memory_hook(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_put_transaction_classify_apply_to_future_writes_rule_topic_and_memory_hook
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.put(
        "/api/transactions/txn_bank_fee_1/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "626",
            "reasoning": "Always move recurring BNP telecom-like charges into telecom.",
            "apply_to_future": True,
        },
    )

    assert response.status_code == 200
    rules_dir = tmp_path / "memory-runtime" / "companies" / "company_demo" / "topics" / "rules"
    rule_files = sorted(rules_dir.glob("*.md"))
    assert len(rule_files) == 1
    rule_contents = rule_files[0].read_text(encoding="utf-8")
    assert "type: rule" in rule_contents
    assert "company_id: company_demo" in rule_contents
    assert "counterparty_normalized: BNP PARIBAS" in rule_contents
    assert "pcg_code: 626" in rule_contents
    assert "apply_to_future: true" in rule_contents

    memory_index = (
        tmp_path / "memory-runtime" / "companies" / "company_demo" / "MEMORY.md"
    ).read_text(encoding="utf-8")
    assert "## rules" in memory_index
    assert rule_files[0].name in memory_index


def test_put_transaction_classify_apply_to_future_rejects_missing_counterparty(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_put_transaction_classify_apply_to_future_rejects_missing_counterparty
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            transactions.update()
            .where(transactions.c.id == "txn_bank_fee_1")
            .values(counterparty_name=None)
        )

    response = client.put(
        "/api/transactions/txn_bank_fee_1/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "626",
            "reasoning": "Cannot write a future rule without a stable counterparty.",
            "apply_to_future": True,
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "apply_to_future requires a transaction counterparty_name"

    with get_engine().begin() as connection:
        record = connection.execute(
            select(classifications).where(classifications.c.transaction_id == "txn_bank_fee_1")
        ).mappings().one_or_none()

    assert record is None
    company_memory_root = tmp_path / "memory-runtime" / "companies" / "company_demo"
    assert not company_memory_root.exists()


def test_manual_classification_apply_to_future_requires_memory_rule_write() -> None:
    """
    测试说明：
    测试场景标识：
    test_manual_classification_apply_to_future_requires_memory_rule_write
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(Exception) as exc_info:
        upsert_manual_classification(
            auth_context=_finance_auth_context_without_rule_write(),
            transaction_id="txn_bank_fee_1",
            request=ManualClassificationUpsertRequestContract(
                pcg_code="626",
                reasoning="Attempt future write without permission.",
                apply_to_future=True,
            ),
        )

    assert getattr(exc_info.value, "status_code", None) == 403
    assert (
        getattr(exc_info.value, "detail", "")
        == "apply_to_future requires memory.rule_write action"
    )


def test_get_transactions_allows_owner_with_finance_package() -> None:
    """
    测试说明：
    测试场景标识：
    test_get_transactions_allows_owner_with_finance_package
    校验 owner 在继承 finance access 后，可以直接进入交易列表工作台，
    避免“权限包已具备，但仍被旧的 summary-only 特判挡住”的回归。
    """
    client = TestClient(app)

    response = client.get(
        "/api/transactions",
        headers=_owner_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] >= 1
    assert any(item["id"] == "txn_bank_fee_1" for item in payload["items"])


def test_get_dashboard_summary_keeps_owner_summary_access() -> None:
    """
    测试说明：
    测试场景标识：
    test_get_dashboard_summary_keeps_owner_summary_access
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get(
        "/api/dashboard/summary",
        headers=_owner_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["pending_classification_count"] >= 1


def test_owner_transaction_classify_is_denied_and_audited(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_transaction_classify_is_denied_and_audited
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.put(
            "/api/transactions/txn_bank_fee_1/classify",
            headers=_owner_auth_headers(),
            json={
                "pcg_code": "626",
                "reasoning": "owner attempted manual change",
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
    assert deny_event["object_type"] == "transaction"
    assert deny_event["object_id"] == "txn_bank_fee_1"

    with get_engine().begin() as connection:
        audit_row = (
            connection.execute(
                select(audit_logs)
                .where(audit_logs.c.action == "auth.object_write_denied")
                .order_by(audit_logs.c.created_at.desc())
            )
            .mappings()
            .first()
        )

    assert audit_row is not None
    assert audit_row["actor_id"] == "user_owner_1"
    assert audit_row["object_type"] == "transaction"
    assert audit_row["object_id"] == "txn_bank_fee_1"


def test_transaction_classify_missing_transaction_hits_unresolved_deny_without_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_transaction_classify_missing_transaction_hits_unresolved_deny_without_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.put(
            "/api/transactions/missing-transaction/classify",
            headers=_auth_headers(),
            json={
                "pcg_code": "626",
                "reasoning": "should not reach application layer",
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == "transaction"
    assert deny_event["object_id"] == "missing-transaction"
    assert deny_event["reason_code"] == "object_target_unresolved"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_target_unresolved")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


def test_post_reconciliation_match_creates_match_and_confirmed_allocation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_match_creates_match_and_confirmed_allocation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["matched_count"] == 1
    assert payload["unmatched_count"] == 0
    assert payload["items"][0]["reconciliation_status"] == "Matched"
    assert payload["items"][0]["match_status"] == "unique_match"

    with get_engine().begin() as connection:
        match_row = (
            connection.execute(
                select(approval_transaction_matches).where(
                    approval_transaction_matches.c.transaction_id == "txn_telecom_1"
                )
            )
            .mappings()
            .one()
        )
        allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.bank_transaction_id == "txn_telecom_1"
                )
            )
            .mappings()
            .one()
        )
        approval_row = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == "approval_ticket_1")
            )
            .mappings()
            .one()
        )

    assert match_row["reconciliation_status"] == "Matched"
    assert allocation_row["status"] == "confirmed"
    assert allocation_row["allocated_amount_minor"] == 12050
    assert approval_row["matched_transaction_id"] == "txn_telecom_1"
    assert approval_row["reconciliation_status"] == "Matched"
    _assert_classification_task_contract(
        _extract_classification_task_events(caplog, tool_name="match_invoice"),
        expected_business_ref_type="approval_ticket",
        expected_business_ref_id="approval_ticket_1",
    )


def test_post_reconciliation_match_splits_allocation_by_voucher_amount_and_pcg() -> None:
    """
    守护凭证级自动分摊：
    1. 同一审批单下多张 confirmed OCR 凭证都应形成独立 allocation line；
    2. OCR 金额合计与审批金额不一致时，金额按 OCR 金额比例重算到审批总额；
    3. 每条 line 保留 OCR 建议 PCG，供后续凭证级 posting 与人工修正使用。
    """

    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "source_multi_voucher_a",
                    "company_id": "company_demo",
                    "storage_key": "uploads/source_multi_voucher_a.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-source-multi-voucher-a",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "source_multi_voucher_b",
                    "company_id": "company_demo",
                    "storage_key": "uploads/source_multi_voucher_b.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-source-multi-voucher-b",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
        connection.execute(
            invoices.insert(),
            [
                {
                    "id": "invoice_multi_voucher_a",
                    "company_id": "company_demo",
                    "source_file_id": "source_multi_voucher_a",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Mixed Supplier",
                    "invoice_number": "MIX-A",
                    "invoice_date": datetime(2026, 4, 18, tzinfo=UTC),
                    "invoice_amount_minor": 6000,
                    "currency": "EUR",
                    "suggested_pcg_code": "626",
                    "ocr_confidence": 0.95,
                    "invoice_status": "confirmed",
                },
                {
                    "id": "invoice_multi_voucher_b",
                    "company_id": "company_demo",
                    "source_file_id": "source_multi_voucher_b",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Mixed Supplier",
                    "invoice_number": "MIX-B",
                    "invoice_date": datetime(2026, 4, 18, tzinfo=UTC),
                    "invoice_amount_minor": 9000,
                    "currency": "EUR",
                    "suggested_pcg_code": "627",
                    "ocr_confidence": 0.94,
                    "invoice_status": "confirmed",
                },
            ],
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_multi_voucher",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="invoice_multi_voucher_a",
                status="approved",
                amount_minor=10000,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=[
                    "source_multi_voucher_a",
                    "source_multi_voucher_b",
                ],
                counterparty_name="Mixed Supplier",
                expected_date=datetime(2026, 4, 18, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference="MIXED-REF-001",
            )
        )
        connection.execute(
            transactions.insert().values(
                id="txn_multi_voucher_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 18, tzinfo=UTC),
                amount_minor=-10000,
                currency="EUR",
                counterparty_name="Mixed Supplier",
                description="Payment MIXED-REF-001",
                bank_reference="MIXED-REF-001",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-10000,
            )
        )

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_multi_voucher",
            "batch_mode": False,
        },
    )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        allocation_rows = (
            connection.execute(
                select(reconciliation_allocations)
                .where(
                    reconciliation_allocations.c.bank_transaction_id
                    == "txn_multi_voucher_1"
                )
                .order_by(reconciliation_allocations.c.invoice_id.asc())
            )
            .mappings()
            .all()
        )

    assert [row["invoice_id"] for row in allocation_rows] == [
        "invoice_multi_voucher_a",
        "invoice_multi_voucher_b",
    ]
    assert [row["source_line_id"] for row in allocation_rows] == [
        "invoice_multi_voucher_a",
        "invoice_multi_voucher_b",
    ]
    assert [row["allocated_amount_minor"] for row in allocation_rows] == [4000, 6000]
    assert [row["allocated_pcg_code"] for row in allocation_rows] == ["626", "627"]
    assert {row["allocation_basis"] for row in allocation_rows} == {
        "proportional_ocr_invoice_amount"
    }

    classification_response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert classification_response.status_code == 200
    with get_engine().begin() as connection:
        classification_row = (
            connection.execute(
                select(classifications).where(
                    classifications.c.transaction_id == "txn_multi_voucher_1"
                )
            )
            .mappings()
            .one()
        )

    assert classification_row["source"] == "invoice_inference"
    assert classification_row["classification_status"] == "auto_classified"
    # AI 编辑注释：同一银行流水可能承接多张凭证，`classifications` 只能保存交易级摘要；
    # 摘要必须从已确认 allocation 的凭证级 PCG 里确定性选取主导金额科目，
    # 不能退回到审批单 `source_doc_id` 的第一张凭证，否则会掩盖后续过账按分摊行入账的事实。
    assert classification_row["pcg_code"] == "627"
    assert "confirmed voucher allocations" in classification_row["reasoning"]
    assert "posting consumes allocation lines" in classification_row["reasoning"]


def test_post_reconciliation_match_invalid_approval_ticket_hits_unresolved_deny(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_match_invalid_approval_ticket_hits_unresolved_deny
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            "/api/reconciliation/match",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "approval_ticket_id": "missing-ticket",
                "batch_mode": False,
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == "approval_ticket"
    assert deny_event["object_id"] == "missing-ticket"
    assert deny_event["reason_code"] == "object_target_unresolved"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_target_unresolved")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


def test_post_reconciliation_match_invalid_transaction_hits_unresolved_deny(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_match_invalid_transaction_hits_unresolved_deny
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            "/api/reconciliation/match",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "transaction_id": "missing-transaction",
                "batch_mode": False,
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == "transaction"
    assert deny_event["object_id"] == "missing-transaction"
    assert deny_event["reason_code"] == "object_target_unresolved"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_target_unresolved")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


def test_post_classifications_run_rejects_owner_via_collection_secondary_guard(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """批量分类是 company-scoped collection write，owner 即便能看交易也仍应在写入口被收口。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            "/api/classifications/run",
            headers=_owner_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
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
    assert deny_event["object_type"] == "transaction_collection"
    assert deny_event["object_id"] == "company_demo"
    assert deny_event["reason_code"] == "write_scope_restricted"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.object_write_denied")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is not None
    assert audit_row["actor_id"] == "user_owner_1"
    assert audit_row["object_type"] == "transaction_collection"
    assert audit_row["object_id"] == "company_demo"


def test_post_classifications_run_rejects_share_scope_session_with_canonical_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """share/reviewer 当前阶段仍 fail-closed，但拒绝证据应来自 canonical secondary guard。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            "/api/classifications/run",
            headers=_share_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.share_scope_denied"
    )
    assert deny_event["object_type"] == "transaction_collection"
    assert deny_event["object_id"] == "company_demo"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.share_scope_denied")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


def test_post_classifications_run_company_mismatch_hits_collection_scope_deny(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """请求体 company_id 不匹配时，应先在 collection target 的 secondary guard 层拒绝。"""
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_other",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "target company_id does not match auth context"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.scope_mismatch_denied"
    )
    assert deny_event["object_type"] == "transaction_collection"
    assert deny_event["object_id"] == "company_other"
    assert deny_event["reason_code"] == "target_company_mismatch"

    with get_engine().begin() as connection:
        audit_row = connection.execute(
            select(audit_logs)
            .where(audit_logs.c.action == "auth.scope_mismatch_denied")
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().first()

    assert audit_row is None


def test_post_classifications_run_writes_invoice_inference_and_keyword_results(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_classifications_run_writes_invoice_inference_and_keyword_results
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    caplog.set_level(logging.INFO)

    match_response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )
    assert match_response.status_code == 200

    caplog.clear()
    response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["classified_count"] == 4
    assert payload["failed_count"] == 0
    assert payload["ready_for_accounting_event_count"] == 3

    with get_engine().begin() as connection:
        telecom_row = (
            connection.execute(
                select(classifications).where(classifications.c.transaction_id == "txn_telecom_1")
            )
            .mappings()
            .one()
        )
        telecom_rule_row = (
            connection.execute(
                select(classifications).where(classifications.c.transaction_id == "txn_telecom_2")
            )
            .mappings()
            .one()
        )
        bank_fee_row = (
            connection.execute(
                select(classifications).where(classifications.c.transaction_id == "txn_bank_fee_1")
            )
            .mappings()
            .one()
        )
        revenue_row = (
            connection.execute(
                select(classifications).where(
                    classifications.c.transaction_id == "txn_service_revenue_1"
                )
            )
            .mappings()
            .one()
        )

    assert telecom_row["source"] == "invoice_inference"
    assert telecom_row["classification_status"] == "auto_classified"
    assert telecom_row["pcg_code"] == "626"
    assert telecom_row["reconciliation_status"] == "Matched"
    assert telecom_rule_row["source"] == "preset_keyword"
    assert telecom_rule_row["pcg_code"] == "626"
    assert telecom_rule_row["reconciliation_status"] == "Matched"
    assert bank_fee_row["source"] == "preset_keyword"
    assert bank_fee_row["pcg_code"] == "627"
    assert bank_fee_row["classification_status"] == "auto_classified"
    assert revenue_row["source"] == "industry_override"
    assert revenue_row["pcg_code"] == "706"
    _assert_classification_task_contract(
        _extract_classification_task_events(caplog, tool_name="classify_transactions"),
        expected_business_ref_type="classification_period",
        expected_business_ref_id="company_demo:2026-04-01:2026-04-30",
    )


def test_reconciliation_match_does_not_consume_cross_company_source_doc() -> None:
    """对账读取审批 source_doc_id 时不能消费其他公司的 OCR 发票。"""
    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(
            source_files.insert().values(
                id="source_other_invoice_cross_1",
                company_id="company_other",
                storage_key="uploads/source-other-cross-1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-source-other-cross-1",
                source_channel="desktop",
                uploader_id=None,
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_other_cross_1",
                company_id="company_other",
                source_file_id="source_other_invoice_cross_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Cross Tenant Supplier",
                invoice_number="CROSS-001",
                invoice_date=datetime(2026, 4, 10, tzinfo=UTC),
                invoice_amount_minor=12050,
                currency="EUR",
                suggested_pcg_code="626",
                invoice_status="confirmed",
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_cross_source_doc_recon_1",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="invoice_other_cross_1",
                status="approved",
                amount_minor=12050,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=None,
                counterparty_name="Cross Tenant Supplier",
                expected_date=datetime(2026, 4, 10, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference="CROSS-001",
            )
        )

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_cross_source_doc_recon_1",
            "batch_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["items"][0]["approval_ticket_id"] == "approval_cross_source_doc_recon_1"
    assert payload["items"][0]["invoice_id"] is None


def test_post_classifications_run_does_not_consume_cross_company_source_doc() -> None:
    """分类读取审批 source_doc_id 时不能消费其他公司的 OCR 发票。"""
    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(
            source_files.insert().values(
                id="source_other_invoice_classification_1",
                company_id="company_other",
                storage_key="uploads/source-other-classification-1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-source-other-classification-1",
                source_channel="desktop",
                uploader_id=None,
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_other_classification_1",
                company_id="company_other",
                source_file_id="source_other_invoice_classification_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Cross Tenant Supplier",
                invoice_number="CROSS-CLASS-001",
                invoice_date=datetime(2026, 4, 10, tzinfo=UTC),
                invoice_amount_minor=1599,
                currency="EUR",
                suggested_pcg_code="626",
                invoice_status="confirmed",
            )
        )
        connection.execute(
            approval_tickets.update()
            .where(approval_tickets.c.id == "approval_ticket_1")
            .values(
                source_doc_id="invoice_other_classification_1",
                evidence_source_file_ids=None,
                matched_transaction_id="txn_bank_fee_1",
            )
        )

    run_response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert run_response.status_code == 200
    with get_engine().begin() as connection:
        classification_row = (
            connection.execute(
                select(classifications).where(
                    classifications.c.transaction_id == "txn_bank_fee_1"
                )
            )
            .mappings()
            .one()
        )

    assert classification_row["invoice_id"] is None
    assert classification_row["source"] == "preset_keyword"
    assert classification_row["pcg_code"] == "627"


def test_post_classifications_run_does_not_consume_mixed_blocked_evidence() -> None:
    """同一审批混入不可用 OCR 证据时，分类不能只消费其中 confirmed 发票。"""
    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id="source_invoice_mixed_pending_1",
                company_id="company_demo",
                storage_key="uploads/source-invoice-mixed-pending-1.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum="checksum-source-invoice-mixed-pending-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_mixed_pending_1",
                company_id="company_demo",
                source_file_id="source_invoice_mixed_pending_1",
                verification_status="WARN",
                confirmation_status="pending_review",
                supplier_name="Orange Business",
                invoice_number="FAC-MIXED-PENDING",
                invoice_date=datetime(2026, 4, 10, tzinfo=UTC),
                invoice_amount_minor=12050,
                currency="EUR",
                suggested_pcg_code="626",
                invoice_status="pending",
            )
        )
        connection.execute(
            approval_tickets.update()
            .where(approval_tickets.c.id == "approval_ticket_1")
            .values(
                matched_transaction_id="txn_telecom_1",
                evidence_source_file_ids=[
                    "source_invoice_1",
                    "source_invoice_mixed_pending_1",
                ],
            )
        )

    run_response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert run_response.status_code == 200
    with get_engine().begin() as connection:
        classification_row = (
            connection.execute(
                select(classifications).where(classifications.c.transaction_id == "txn_telecom_1")
            )
            .mappings()
            .one()
    )

    assert classification_row["invoice_id"] is None
    assert classification_row["source"] in {"preset_keyword", "industry_override"}


def test_post_classifications_run_uses_rule_memory_after_apply_to_future(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_post_classifications_run_uses_rule_memory_after_apply_to_future
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    classify_response = client.put(
        "/api/transactions/txn_bank_fee_1/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "626",
            "reasoning": "Future BNP charges should map to telecom for this company.",
            "apply_to_future": True,
        },
    )
    assert classify_response.status_code == 200

    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert().values(
                id="txn_bank_fee_2",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 18, tzinfo=UTC),
                amount_minor=-2499,
                currency="EUR",
                counterparty_name="BNP PARIBAS",
                description="BANK CHARGE MAY",
                bank_reference="COMM & CHARGES",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-2499,
            )
        )

    run_response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert run_response.status_code == 200
    with get_engine().begin() as connection:
        rule_memory_row = connection.execute(
            select(classifications).where(classifications.c.transaction_id == "txn_bank_fee_2")
        ).mappings().one()

    assert rule_memory_row["source"] == "rule_memory"
    assert rule_memory_row["pcg_code"] == "626"
    assert rule_memory_row["matched_rule_id"] is None

    memory_index = (
        tmp_path / "memory-runtime" / "companies" / "company_demo" / "MEMORY.md"
    ).read_text(encoding="utf-8")
    assert "rules/" in memory_index


def test_post_classifications_run_keeps_invoice_inference_ahead_of_rule_memory() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_classifications_run_keeps_invoice_inference_ahead_of_rule_memory
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    manual_response = client.put(
        "/api/transactions/txn_telecom_2/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "627",
            "reasoning": "Temporary override for future Orange entries.",
            "apply_to_future": True,
        },
    )
    assert manual_response.status_code == 200

    match_response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )
    assert match_response.status_code == 200

    run_response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert run_response.status_code == 200
    with get_engine().begin() as connection:
        telecom_row = connection.execute(
            select(classifications).where(classifications.c.transaction_id == "txn_telecom_1")
        ).mappings().one()

    assert telecom_row["source"] == "invoice_inference"
    assert telecom_row["pcg_code"] == "626"


def test_post_classifications_run_supports_contains_all_rule_match_mode() -> None:
    """contains_all 必须等所有关键词都命中后才覆盖旧 contains_any 规则。"""

    client = TestClient(app)
    with get_engine().begin() as connection:
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_bank_fee_contains_all",
                rule_name="银行手续费组合词规则",
                keywords=["BANK", "APRIL"],
                match_field="counterparty_or_description",
                match_mode="contains_all",
                default_pcg_code="626",
                confidence=0.91,
                priority=160,
                source_scope="system",
                is_active=True,
            )
        )

    response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(classifications.c.transaction_id == "txn_bank_fee_1")
        ).mappings().one()
    assert row["pcg_code"] == "626"
    assert row["matched_rule_id"] == "rule_bank_fee_contains_all"


def test_post_classifications_run_contains_all_requires_every_keyword() -> None:
    """contains_all 缺少任一关键词时，不能误命中新规则。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_contains_all_partial_1",
        counterparty_name="STRICTBANK PARTIAL",
        description="WIRE SETTLEMENT ONLY",
        bank_reference="STRICT-ONLY-1",
    )
    with get_engine().begin() as connection:
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_contains_all_strict_partial",
                rule_name="contains_all 严格命中",
                keywords=["STRICTBANK", "APRIL"],
                match_field="counterparty_or_description",
                match_mode="contains_all",
                default_pcg_code="626",
                confidence=0.91,
                priority=171,
                source_scope="system",
                is_active=True,
            )
        )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(status="not_implemented", pcg_code=None, confidence=None),
    ):
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_contains_all_partial_1"
            )
        ).mappings().one()
    assert row["classification_status"] == "classification_failed"
    assert row["matched_rule_id"] is None


def test_post_classifications_run_supports_regex_rule_match_mode() -> None:
    """regex 规则命中时应复用既有 preset keyword 链路。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_regex_rule_1",
        counterparty_name="VENDOR REGEX",
        description="WIRE SETTLEMENT REF-2026-REGEX-01",
        bank_reference="REF-2026-REGEX-01",
    )
    with get_engine().begin() as connection:
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_regex_reference",
                rule_name="正则引用命中",
                keywords=[r"REF-2026-REGEX-[0-9]{2}"],
                match_field="counterparty_or_description",
                match_mode="regex",
                default_pcg_code="627",
                confidence=0.83,
                priority=170,
                source_scope="system",
                is_active=True,
            )
        )

    response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(classifications.c.transaction_id == "txn_regex_rule_1")
        ).mappings().one()
    assert row["pcg_code"] == "627"
    assert row["matched_rule_id"] == "rule_regex_reference"
    assert row["source"] == "preset_keyword"


def test_post_classifications_run_invalid_regex_rule_safely_falls_through() -> None:
    """非法 regex 规则不能炸批任务，而应安全退回未命中。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_regex_invalid_1",
        counterparty_name="REGEX INVALID",
        description="WIRE SETTLEMENT REF-2026-REGEX-88",
        bank_reference="REF-2026-REGEX-88",
    )
    with get_engine().begin() as connection:
        connection.execute(
            preset_keyword_rules.insert().values(
                rule_id="rule_regex_invalid",
                rule_name="非法正则规则",
                keywords=[r"REF-2026-REGEX-["],
                match_field="counterparty_or_description",
                match_mode="regex",
                default_pcg_code="627",
                confidence=0.83,
                priority=172,
                source_scope="system",
                is_active=True,
            )
        )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(status="not_implemented", pcg_code=None, confidence=None),
    ):
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_regex_invalid_1"
            )
        ).mappings().one()
    assert row["classification_status"] == "classification_failed"
    assert row["matched_rule_id"] is None


def test_post_classifications_run_uses_llm_fallback_after_deterministic_paths_miss() -> None:
    """确定性路径全部失配后，分类批处理必须尝试受控 LLM fallback。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_llm_fallback_ok_1",
        counterparty_name="Unknown Merchant",
        description="Consulting package settlement",
        bank_reference="NO-RULE-1",
    )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(),
    ) as dispatch_mock:
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_llm_fallback_ok_1"
            )
        ).mappings().one()
    assert row["source"] == "llm"
    assert row["pcg_code"] == "626"
    assert row["classification_status"] == "auto_classified"
    dispatch_mock.assert_called_once()


def test_post_classifications_run_rejects_llm_pcg_outside_visible_candidate_scope() -> None:
    """LLM 返回企业不可见科目时，fallback 必须 fail-closed。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_llm_hidden_pcg_1",
        counterparty_name="Hidden Scope Merchant",
        description="Scope violating settlement",
        bank_reference="NO-RULE-HIDDEN-1",
    )
    with get_engine().begin() as connection:
        connection.execute(
            pcg_categories.insert().values(
                pcg_code="7098",
                pcg_class=7,
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                label_fr="Produit hors scope",
                label_en="Out of Scope Revenue",
                label_zh="范围外收入",
                display_name_sme="Out of Scope Revenue",
                display_name_fr="Out of Scope Revenue",
                display_name_en="Out of Scope Revenue",
                display_name_zh="范围外收入",
                balance_direction="CREDIT",
                needs_invoice=False,
                industry_scope=["retail"],
                report_bucket="out_of_scope_revenue",
                allow_manual_classification=True,
                icon="shield-ban",
                color="#dc2626",
                is_active=True,
            )
        )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(pcg_code="7098", confidence=0.81),
    ) as dispatch_mock:
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_llm_hidden_pcg_1"
            )
        ).mappings().one()
    assert row["classification_status"] == "classification_failed"
    assert row["pcg_code"] is None
    assert row["source"] is None
    dispatch_mock.assert_called_once()


def test_post_classifications_run_marks_low_confidence_llm_result_for_manual_review() -> None:
    """低置信 LLM 结果必须显式进入人工复核，而不是伪装成自动完成。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_llm_low_confidence_1",
        counterparty_name="Rare Counterparty",
        description="Ambiguous card settlement",
        bank_reference="NO-RULE-LOW-1",
    )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(confidence=0.61),
    ):
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    payload = response.json()
    llm_item = next(
        item for item in payload["items"] if item["transaction_id"] == "txn_llm_low_confidence_1"
    )
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_llm_low_confidence_1"
            )
        ).mappings().one()
    assert row["source"] == "llm"
    assert row["classification_status"] == "pending"
    assert llm_item["accounting_event_readiness_status"] == "blocked_manual_review"
    assert "low_confidence_review_required" in llm_item["reason_codes"]


def test_put_transaction_classify_closes_low_confidence_llm_review_with_existing_route() -> None:
    """低置信 LLM 结果必须能沿用既有手工分类入口完成最终确认。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_llm_low_confidence_fix_1",
        counterparty_name="Rare Counterparty Fix",
        description="Ambiguous terminal settlement",
        bank_reference="NO-RULE-LOW-FIX-1",
    )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(confidence=0.61),
    ):
        run_response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert run_response.status_code == 200

    manual_response = client.put(
        "/api/transactions/txn_llm_low_confidence_fix_1/classify",
        headers=_auth_headers(),
        json={
            "pcg_code": "627",
            "reasoning": "Finance confirmed this low-confidence result via the existing route.",
        },
    )

    assert manual_response.status_code == 200
    assert manual_response.json()["classification_status"] == "user_corrected"

    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_llm_low_confidence_fix_1"
            )
        ).mappings().one()

    assert row["pcg_code"] == "627"
    assert row["classification_status"] == "user_corrected"
    assert row["source"] == "manual_correction"
    assert row["version_no"] == 2


def test_post_classifications_run_falls_back_to_failure_when_llm_runtime_is_unavailable() -> None:
    """LLM runtime 不可用时必须回到可解释失败态，而不是写脏数据。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_llm_unavailable_1",
        counterparty_name="No Runtime Merchant",
        description="Unclassified transfer",
        bank_reference="NO-RULE-FAIL-1",
    )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        return_value=_llm_skill_result(status="not_implemented", pcg_code=None, confidence=None),
    ) as dispatch_mock:
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_llm_unavailable_1"
            )
        ).mappings().one()
    assert row["classification_status"] == "classification_failed"
    assert row["source"] is None
    dispatch_mock.assert_called_once()


def test_post_classifications_run_falls_back_to_failure_when_llm_runtime_raises() -> None:
    """LLM runtime 直接抛异常时，也必须安全回落到 classification_failed。"""

    client = TestClient(app)
    _insert_wave_b_transaction(
        transaction_id="txn_llm_exception_1",
        counterparty_name="Runtime Exception Merchant",
        description="Unhandled runtime transfer",
        bank_reference="NO-RULE-EXCEPTION-1",
    )

    with patch(
        "keeya_api.application.classification.dispatch_tool_call",
        side_effect=RuntimeError("llm runtime unavailable"),
    ) as dispatch_mock:
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    with get_engine().begin() as connection:
        row = connection.execute(
            select(classifications).where(
                classifications.c.transaction_id == "txn_llm_exception_1"
            )
        ).mappings().one()
    assert row["classification_status"] == "classification_failed"
    assert row["source"] is None
    dispatch_mock.assert_called_once()


def test_post_classifications_run_does_not_call_llm_when_preset_keyword_already_hits() -> None:
    """确定性规则已命中时不应再走 LLM fallback，避免优先级倒挂。"""

    client = TestClient(app)
    with patch("keeya_api.application.classification.dispatch_tool_call") as dispatch_mock:
        response = client.post(
            "/api/classifications/run",
            headers=_auth_headers(),
            json={
                "company_id": "company_demo",
                "period_from": "2026-04-01",
                "period_to": "2026-04-30",
            },
        )

    assert response.status_code == 200
    dispatch_mock.assert_not_called()


def test_post_reconciliation_match_supersedes_previous_match_and_cancels_old_allocation() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_match_supersedes_previous_match_and_cancels_old_allocation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    first_match_response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )
    assert first_match_response.status_code == 200

    with get_engine().begin() as connection:
        connection.execute(
            transactions.update()
            .where(transactions.c.id == "txn_telecom_1")
            .values(amount_minor=-14000)
        )
        connection.execute(
            transactions.insert().values(
                id="txn_telecom_retry_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 10, tzinfo=UTC),
                amount_minor=-12050,
                currency="EUR",
                counterparty_name="Orange Business",
                description="Retry payment FAC-2026-001",
                bank_reference="FAC-2026-001",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-12050,
            )
        )

    second_match_response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )
    assert second_match_response.status_code == 200

    with get_engine().begin() as connection:
        approval_row = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == "approval_ticket_1")
            )
            .mappings()
            .one()
        )
        stale_match_rows = (
            connection.execute(
                select(approval_transaction_matches).where(
                    approval_transaction_matches.c.approval_ticket_id == "approval_ticket_1",
                    approval_transaction_matches.c.transaction_id == "txn_telecom_1",
                )
            )
            .mappings()
            .all()
        )
        replacement_match_row = (
            connection.execute(
                select(approval_transaction_matches).where(
                    approval_transaction_matches.c.approval_ticket_id == "approval_ticket_1",
                    approval_transaction_matches.c.transaction_id == "txn_telecom_retry_1",
                )
            )
            .mappings()
            .one()
        )
        cancelled_allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.bank_transaction_id == "txn_telecom_1"
                )
            )
            .mappings()
            .one()
        )
        replacement_allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.bank_transaction_id == "txn_telecom_retry_1"
                )
            )
            .mappings()
            .one()
        )
        stale_transaction_row = (
            connection.execute(select(transactions).where(transactions.c.id == "txn_telecom_1"))
            .mappings()
            .one()
        )
        replacement_transaction_row = (
            connection.execute(
                select(transactions).where(transactions.c.id == "txn_telecom_retry_1")
            )
            .mappings()
            .one()
        )

    assert approval_row["matched_transaction_id"] == "txn_telecom_retry_1"
    assert stale_match_rows == []
    assert replacement_match_row["reconciliation_status"] == "Matched"
    assert cancelled_allocation_row["status"] == "cancelled"
    assert replacement_allocation_row["status"] == "confirmed"
    assert stale_transaction_row["reconciliation_status"] == "pending"
    assert replacement_transaction_row["reconciliation_status"] == "Matched"


def test_post_reconciliation_match_supports_many_approvals_to_one_transaction() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_match_supports_many_approvals_to_one_transaction
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            transactions.delete().where(transactions.c.id.in_(("txn_telecom_1", "txn_telecom_2")))
        )
        connection.execute(
            transactions.insert().values(
                id="txn_telecom_group_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 13, tzinfo=UTC),
                amount_minor=-20850,
                currency="EUR",
                counterparty_name="Orange Business",
                description="Grouped telecom payment FAC-2026-001 FAC-2026-002",
                bank_reference="FAC-2026-001 FAC-2026-002",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-20850,
            )
        )

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "batch_mode": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    grouped_items = [
        item
        for item in payload["items"]
        if item["approval_ticket_id"] in {"approval_ticket_1", "approval_ticket_2"}
    ]
    assert len(grouped_items) == 2
    assert {item["transaction_id"] for item in grouped_items} == {"txn_telecom_group_1"}
    assert {item["reconciliation_status"] for item in grouped_items} == {"Matched"}
    assert {item["allocation_status"] for item in grouped_items} == {"confirmed"}
    assert len({item["allocation_group_id"] for item in grouped_items}) == 1

    with get_engine().begin() as connection:
        allocation_rows = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.bank_transaction_id == "txn_telecom_group_1"
                )
            )
            .mappings()
            .all()
        )

    assert len(allocation_rows) == 2
    assert {row["source_object_id"] for row in allocation_rows} == {
        "approval_ticket_1",
        "approval_ticket_2",
    }
    assert {row["allocated_amount_minor"] for row in allocation_rows} == {12050, 8800}
    assert {row["match_mode"] for row in allocation_rows} == {"auto_n_1"}
    assert {row["status"] for row in allocation_rows} == {"confirmed"}


def test_post_reconciliation_match_returns_multiple_candidates_for_twin_transactions() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_reconciliation_match_returns_multiple_candidates_for_twin_transactions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(transactions.delete().where(transactions.c.id == "txn_telecom_1"))
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_telecom_twin_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 10, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Twin payment FAC-2026-001",
                    "bank_reference": "FAC-2026-001",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                },
                {
                    "id": "txn_telecom_twin_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 10, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Twin payment FAC-2026-001 duplicate",
                    "bank_reference": "FAC-2026-001",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                },
            ],
        )

    response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["matched_count"] == 0
    assert payload["unmatched_count"] == 1
    assert payload["items"][0]["match_status"] == "multiple_candidates"
    assert payload["items"][0]["transaction_id"] is None
    assert payload["items"][0]["reconciliation_status"] == "Partial_Match"
    assert payload["items"][0]["allocation_status"] is None

    with get_engine().begin() as connection:
        approval_row = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == "approval_ticket_1")
            )
            .mappings()
            .one()
        )
        allocation_rows = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.source_object_id == "approval_ticket_1"
                )
            )
            .mappings()
            .all()
        )

    assert approval_row["matched_transaction_id"] is None
    assert allocation_rows == []


def test_put_reconciliation_allocations_confirms_manual_split_for_one_approval() -> None:
    """
    测试说明：
    测试场景标识：
    test_put_reconciliation_allocations_confirms_manual_split_for_one_approval
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.update()
            .where(approval_tickets.c.id == "approval_ticket_1")
            .values(amount_minor=20850)
        )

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
    payload = response.json()
    assert payload["allocation_group_id"] == "allocation-group:manual-telecom-1"
    assert payload["status"] == "confirmed"
    assert payload["reconciliation_status"] == "Matched"
    assert len(payload["items"]) == 2

    with get_engine().begin() as connection:
        allocation_rows = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.allocation_group_id
                    == "allocation-group:manual-telecom-1"
                )
            )
            .mappings()
            .all()
        )

    assert len(allocation_rows) == 2
    assert {row["bank_transaction_id"] for row in allocation_rows} == {
        "txn_telecom_1",
        "txn_telecom_2",
    }
    assert {row["match_mode"] for row in allocation_rows} == {"manual"}
    assert {row["status"] for row in allocation_rows} == {"confirmed"}


def test_put_reconciliation_allocations_reverts_removed_truth_on_group_edit() -> None:
    """
    测试说明：
    测试场景标识：
    test_put_reconciliation_allocations_reverts_removed_truth_on_group_edit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    initial_response = client.put(
        "/api/reconciliation/allocations",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "allocation_group_id": "allocation-group:manual-edit-1",
            "reasoning": "Finance initially linked two approvals to two separate payments.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_1",
                    "bank_transaction_id": "txn_telecom_1",
                    "allocated_amount_minor": 12050,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                },
                {
                    "approval_ticket_id": "approval_ticket_2",
                    "bank_transaction_id": "txn_telecom_2",
                    "allocated_amount_minor": 8800,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                },
            ],
        },
    )

    assert initial_response.status_code == 200

    edit_response = client.put(
        "/api/reconciliation/allocations",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "allocation_group_id": "allocation-group:manual-edit-1",
            "reasoning": "Finance removed the second line after validating it was unmatched.",
            "lines": [
                {
                    "approval_ticket_id": "approval_ticket_1",
                    "bank_transaction_id": "txn_telecom_1",
                    "allocated_amount_minor": 12050,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                }
            ],
        },
    )

    assert edit_response.status_code == 200
    payload = edit_response.json()
    assert payload["reconciliation_status"] == "Matched"
    assert {item["bank_transaction_id"] for item in payload["items"]} == {"txn_telecom_1"}

    with get_engine().begin() as connection:
        removed_approval_row = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == "approval_ticket_2")
            )
            .mappings()
            .one()
        )
        kept_approval_row = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == "approval_ticket_1")
            )
            .mappings()
            .one()
        )
        removed_transaction_row = (
            connection.execute(select(transactions).where(transactions.c.id == "txn_telecom_2"))
            .mappings()
            .one()
        )
        removed_allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.allocation_group_id
                    == "allocation-group:manual-edit-1",
                    reconciliation_allocations.c.source_object_id == "approval_ticket_2",
                    reconciliation_allocations.c.bank_transaction_id == "txn_telecom_2",
                )
            )
            .mappings()
            .one()
        )

    assert kept_approval_row["matched_transaction_id"] == "txn_telecom_1"
    assert kept_approval_row["reconciliation_status"] == "Matched"
    assert removed_approval_row["matched_transaction_id"] is None
    assert removed_approval_row["reconciliation_status"] == "Missing_Transaction"
    assert removed_transaction_row["reconciliation_status"] == "pending"
    assert removed_allocation_row["status"] == "cancelled"


def test_post_classifications_run_marks_overdue_reimbursement_as_blocked_manual_review() -> None:
    """
    测试说明：
    测试场景标识：
    test_post_classifications_run_marks_overdue_reimbursement_as_blocked_manual_review
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id="source_invoice_expense_1",
                company_id="company_demo",
                storage_key="uploads/source_invoice_expense_1.pdf",
                mime_type="application/pdf",
                file_size=2048,
                checksum="checksum-source-invoice-expense-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_expense_1",
                company_id="company_demo",
                source_file_id="source_invoice_expense_1",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Hotel Demo",
                invoice_number="EXP-2025-001",
                invoice_date=datetime(2025, 1, 1, tzinfo=UTC),
                invoice_amount_minor=50000,
                currency="EUR",
                suggested_pcg_code="626",
                ocr_confidence=0.98,
                invoice_status="confirmed",
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_expense_1",
                company_id="company_demo",
                ticket_type="reimbursement",
                source_doc_id="invoice_expense_1",
                status="approved",
                amount_minor=50000,
                currency="EUR",
                source_channel="desktop",
                evidence_source_file_ids=["source_invoice_expense_1"],
                counterparty_name="Hotel Demo",
                expected_date=datetime(2026, 4, 10, tzinfo=UTC),
                due_date=datetime(2026, 4, 15, tzinfo=UTC),
                external_reference="EXP-2025-001",
            )
        )
        connection.execute(
            transactions.insert().values(
                id="txn_expense_overdue_1",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                booked_at=datetime(2026, 4, 10, tzinfo=UTC),
                amount_minor=-50000,
                currency="EUR",
                counterparty_name="Hotel Demo",
                description="Hotel reimbursement EXP-2025-001",
                bank_reference="EXP-2025-001",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-50000,
            )
        )

    match_response = client.post(
        "/api/reconciliation/match",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_expense_1",
            "batch_mode": False,
        },
    )
    assert match_response.status_code == 200

    classification_response = client.post(
        "/api/classifications/run",
        headers=_auth_headers(),
        json={
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert classification_response.status_code == 200
    payload = classification_response.json()
    overdue_item = next(
        item for item in payload["items"] if item["transaction_id"] == "txn_expense_overdue_1"
    )
    assert overdue_item["accounting_event_readiness_status"] == "blocked_manual_review"
    assert "expense_submission_overdue" in overdue_item["reason_codes"]
