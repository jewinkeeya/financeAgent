from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.routers.classification import router as classification_router
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_domain import VerificationStatus
from migrations.schema import (
    approval_tickets,
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    metadata,
    pcg_categories,
    sessions,
    transactions,
    users,
)

app = FastAPI()
app.include_router(classification_router)


def _seed_share_reviewer_classification_db(tmp_path: Path) -> str:
    """为 reviewer 分类回归测试准备最小数据库状态。"""

    database_url = f"sqlite:///{tmp_path / 'wave_b_share_reviewer.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "share:approval:reviewer-write-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-review-1",
                        "scope_code": "approval_context_only",
                        "permissions": [
                            "task.view_self",
                            "classification.reclassify",
                            "memory.rule_write",
                        ],
                        "resource_ids": ["approval_ticket_review_1"],
                        "reviewer_email": "reviewer@example.com",
                    },
                },
                {
                    "id": "share:approval:reviewer-readonly-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-review-2",
                        "scope_code": "approval_context_only",
                        "permissions": ["task.view_self", "classification.reclassify"],
                        "resource_ids": ["approval_ticket_review_1"],
                        "reviewer_email": "reviewer@example.com",
                    },
                },
                {
                    "id": "share:report:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-report-1",
                        "scope_code": "report_detail",
                        "permissions": ["task.view_self", "classification.reclassify"],
                        "resource_ids": ["approval_ticket_review_1"],
                        "reviewer_email": "reviewer@example.com",
                    },
                },
                {
                    "id": "share:approval:reviewer-mismatch-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-review-3",
                        "scope_code": "approval_context_only",
                        "permissions": ["task.view_self", "classification.reclassify"],
                        "resource_ids": ["approval_ticket_other"],
                        "reviewer_email": "reviewer@example.com",
                    },
                },
            ],
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_review_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 18, tzinfo=UTC),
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
                    "id": "txn_unshared_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 19, tzinfo=UTC),
                    "amount_minor": -8800,
                    "currency": "EUR",
                    "counterparty_name": "Unshared Vendor",
                    "description": "Unshared transaction",
                    "bank_reference": "UNSHARED-1",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -8800,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_ticket_review_1",
                    "company_id": "company_demo",
                    "ticket_type": "vendor_payment",
                    "source_doc_id": "invoice_review_1",
                    "status": "approved",
                    "amount_minor": 12050,
                    "currency": "EUR",
                    "source_channel": "share",
                    "counterparty_name": "Orange Business",
                    "expected_date": datetime(2026, 4, 18, tzinfo=UTC),
                    "due_date": datetime(2026, 4, 30, tzinfo=UTC),
                    "external_reference": "FAC-2026-001",
                    "matched_transaction_id": "txn_review_1",
                },
                {
                    "id": "approval_ticket_other",
                    "company_id": "company_demo",
                    "ticket_type": "vendor_payment",
                    "source_doc_id": "invoice_other_1",
                    "status": "approved",
                    "amount_minor": 8800,
                    "currency": "EUR",
                    "source_channel": "share",
                    "counterparty_name": "Unshared Vendor",
                    "expected_date": datetime(2026, 4, 19, tzinfo=UTC),
                    "due_date": datetime(2026, 4, 30, tzinfo=UTC),
                    "external_reference": "UNSHARED-1",
                    "matched_transaction_id": "txn_unshared_1",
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
    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def _classification_share_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = _seed_share_reviewer_classification_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    # 中文注释：本文件只验证 share reviewer 的对象级准入、人工分类写库和
    # apply_to_future 规则回写；它的断言目标不是 verifier provider 可用性。
    # 因此需要和主 `test_wave_b_classification.py` 一样把 sync gate 固定为 PASS，
    # 避免宿主环境里缺 verifier provider 时把 share/reviewer 回归误判成 409。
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


def _share_headers(session_id: str) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def test_share_reviewer_can_classify_approval_transaction_and_write_rule_topic(
    tmp_path: Path,
) -> None:
    client = TestClient(app)

    response = client.put(
        "/api/transactions/txn_review_1/classify",
        headers=_share_headers("share:approval:reviewer-write-session"),
        json={
            "pcg_code": "626",
            "reasoning": "Reviewer confirmed this approval-side telecom payment should stay in telecom.",
            "apply_to_future": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["classification_status"] == "user_corrected"
    assert payload["source"] == "manual_correction"

    with get_engine().begin() as connection:
        classification_row = (
            connection.execute(
                select(classifications).where(classifications.c.transaction_id == "txn_review_1")
            )
            .mappings()
            .one()
        )

    assert classification_row["pcg_code"] == "626"
    assert classification_row["created_by"] == "reviewer@example.com"

    rules_dir = tmp_path / "memory-runtime" / "companies" / "company_demo" / "topics" / "rules"
    rule_files = sorted(rules_dir.glob("*.md"))
    assert len(rule_files) == 1
    rule_contents = rule_files[0].read_text(encoding="utf-8")
    assert "source: reviewer" in rule_contents
    assert "source_channel: share" in rule_contents
    assert "pcg_code: 626" in rule_contents


def test_share_reviewer_cannot_classify_transaction_from_report_scope() -> None:
    client = TestClient(app)

    response = client.put(
        "/api/transactions/txn_review_1/classify",
        headers=_share_headers("share:report:reviewer-session"),
        json={
            "pcg_code": "626",
            "reasoning": "Report share should stay fail-closed.",
        },
    )

    assert response.status_code == 403


def test_share_reviewer_cannot_write_future_rule_without_memory_rule_write() -> None:
    client = TestClient(app)

    response = client.put(
        "/api/transactions/txn_review_1/classify",
        headers=_share_headers("share:approval:reviewer-readonly-session"),
        json={
            "pcg_code": "626",
            "reasoning": "Reviewer can classify but should not write future rule without extra permission.",
            "apply_to_future": True,
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "apply_to_future requires memory.rule_write action"


def test_share_reviewer_cannot_classify_transaction_outside_share_resources() -> None:
    client = TestClient(app)

    response = client.put(
        "/api/transactions/txn_review_1/classify",
        headers=_share_headers("share:approval:reviewer-mismatch-session"),
        json={
            "pcg_code": "626",
            "reasoning": "Reviewer should not write outside approved share resources.",
        },
    )

    assert response.status_code == 403
