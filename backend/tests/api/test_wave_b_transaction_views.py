from __future__ import annotations

from datetime import UTC, datetime
from os import environ
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from keeya_api.infra.classification_store import upsert_classification
from keeya_api.infra.database import reset_engine_cache
from keeya_api.routers.classification import router as classification_router
from migrations.schema import (
    approval_tickets,
    approval_transaction_matches,
    bank_accounts,
    companies,
    invoices,
    metadata,
    pcg_categories,
    reconciliation_allocations,
    sessions,
    transactions,
    user_company_access,
    users,
)

app = FastAPI()
app.include_router(classification_router)


def _seed_transaction_views_db(tmp_path: Path) -> str:
    """为交易列表/详情视图测试准备最小数据库状态。"""

    database_url = f"sqlite:///{tmp_path / 'wave_b_transaction_views.db'}"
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
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            pcg_categories.insert().values(
                pcg_code="626",
                pcg_class=6,
                accounting_standard="PCG_2026",
                chart_version="2026.1",
                label_fr="Frais postaux et telecommunications",
                label_en="Telecom and Internet",
                label_zh="通信与网络",
                display_name_sme="Telecom and Internet",
                display_name_fr="Telecom et Internet",
                display_name_en="Telecom and Internet",
                display_name_zh="通信与网络",
                balance_direction="debit",
                industry_scope=["generic", "service"],
                report_bucket="opex",
                allow_manual_classification=True,
                is_active=True,
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_april_recent",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 20, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-004",
                    "bank_reference": "FAC-2026-004",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                },
                {
                    "id": "txn_april_older",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 8, tzinfo=UTC),
                    "amount_minor": -8800,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-002",
                    "bank_reference": "FAC-2026-002",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -8800,
                },
                {
                    "id": "txn_march_pending",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 3, 28, tzinfo=UTC),
                    "amount_minor": -1599,
                    "currency": "EUR",
                    "counterparty_name": "BNP PARIBAS",
                    "description": "BANK CHARGE MARCH",
                    "bank_reference": "COMM & CHARGES",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -1599,
                },
            ],
        )
        connection.execute(
            invoices.insert().values(
                id="invoice_april_recent",
                company_id="company_demo",
                source_file_id="source_invoice_april_recent",
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="Orange Business",
                invoice_number="FAC-2026-004",
                invoice_date=datetime(2026, 4, 20, tzinfo=UTC),
                invoice_amount_minor=12050,
                currency="EUR",
                suggested_pcg_code="626",
                ocr_confidence=0.99,
                invoice_status="confirmed",
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_ticket_april_recent",
                company_id="company_demo",
                ticket_type="vendor_payment",
                source_doc_id="invoice_april_recent",
                status="approved",
                amount_minor=12050,
                currency="EUR",
                source_channel="desktop",
                counterparty_name="Orange Business",
                expected_date=datetime(2026, 4, 20, tzinfo=UTC),
                due_date=datetime(2026, 4, 30, tzinfo=UTC),
                external_reference="FAC-2026-004",
                matched_transaction_id="txn_april_recent",
            )
        )
        connection.execute(
            approval_transaction_matches.insert().values(
                id="match_april_recent",
                company_id="company_demo",
                approval_ticket_id="approval_ticket_april_recent",
                transaction_id="txn_april_recent",
                batch_id="batch_april_recent",
                match_status="unique_match",
                reconciliation_status="Matched",
                score=88.0,
                match_confidence="high",
                match_source="scoring_engine",
                candidate_rank=1,
                collision_group_key=None,
                notes="Seeded contract row for transaction list reconciliation summary.",
            )
        )
        connection.execute(
            reconciliation_allocations.insert().values(
                id="allocation_april_recent",
                allocation_group_id="allocation-group:approval_ticket_april_recent",
                company_id="company_demo",
                source_object_type="approval_ticket",
                source_object_id="approval_ticket_april_recent",
                bank_transaction_id="txn_april_recent",
                allocated_amount_minor=12050,
                currency="EUR",
                allocation_direction="outbound",
                match_mode="auto_1_1",
                match_evidence_json={"score": 88.0},
                confidence=0.88,
                confirmed_by="user_finance_1",
                confirmed_at=datetime(2026, 4, 20, tzinfo=UTC),
                status="confirmed",
            )
        )
        upsert_classification(
            connection,
            company_id="company_demo",
            transaction_id="txn_april_recent",
            invoice_id="invoice_april_recent",
            pcg_code="626",
            pcg_name_fr="Frais postaux et telecommunications",
            pcg_name_en="Telecom and Internet",
            classification_status="user_corrected",
            reconciliation_status="matched",
            confidence=1.0,
            source="manual_correction",
            reasoning="Finance confirmed the telecom mapping after review.",
            matched_rule_id=None,
            industry_type="service",
            created_by="user_finance_1",
        )
        upsert_classification(
            connection,
            company_id="company_demo",
            transaction_id="txn_april_older",
            invoice_id=None,
            pcg_code="626",
            pcg_name_fr="Frais postaux et telecommunications",
            pcg_name_en="Telecom and Internet",
            classification_status="user_corrected",
            reconciliation_status="matched",
            confidence=1.0,
            source="manual_correction",
            reasoning="Finance aligned the older April telecom payment.",
            matched_rule_id=None,
            industry_type="service",
            created_by="user_finance_1",
        )

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def _transaction_views_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = _seed_transaction_views_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


def _auth_headers(session_id: str = "web:desktop:finance-session") -> dict[str, str]:
    """为交易视图接口构造最小鉴权头，允许测试覆盖 finance 与 owner 两种会话。"""

    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _rename_approval_match_table_to_legacy_name(database_url: str) -> None:
    """把测试库切换成线上仍在使用的旧匹配表名。"""

    # AI 编辑注释：真实线上库当前没有 `approval_transaction_matches`，但仍保留
    # 同字段集合的 `invoice_transaction_matches` 旧表名。这里只 rename 表名来复现
    # 交易列表查询的线上 schema，不改变任何业务行。
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE approval_transaction_matches RENAME TO invoice_transaction_matches")
        )
    engine.dispose()


def test_get_transactions_supports_period_status_and_pagination_filters() -> None:
    """守护用户可见不变量：列表筛选与分页必须完全由后端真相计算。"""

    client = TestClient(app)

    response = client.get(
        "/api/transactions",
        headers=_auth_headers(),
        params={
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
            "classification_status": "user_corrected",
            "reconciliation_status": "matched",
            "page": 2,
            "page_size": 1,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    assert [item["id"] for item in payload["items"]] == ["txn_april_older"]


def test_get_transactions_returns_reconciliation_summary_fields() -> None:
    """守护列表对账语义：台账行必须返回对账摘要，而不是让前端再用附件状态推断。"""

    client = TestClient(app)

    response = client.get(
        "/api/transactions",
        headers=_auth_headers(),
        params={"page": 1, "page_size": 1},
    )

    assert response.status_code == 200
    payload = response.json()
    [item] = payload["items"]
    assert item["id"] == "txn_april_recent"
    assert item["approval_ticket_id"] == "approval_ticket_april_recent"
    assert item["match_status"] == "unique_match"
    assert item["match_score"] == 88.0
    assert item["match_confidence"] == "high"
    assert item["match_source"] == "scoring_engine"
    assert item["allocation_group_id"] == "allocation-group:approval_ticket_april_recent"
    assert item["allocation_status"] == "confirmed"
    assert item["allocation_confidence"] == 0.88
    assert item["candidate_count"] == 1


def test_get_transactions_reads_legacy_invoice_match_table_when_approval_table_missing() -> None:
    """线上旧表名仍存在时，交易列表不应因为缺新表名而 500。"""

    database_url = environ["KEEYA_DATABASE_URL"]
    _rename_approval_match_table_to_legacy_name(database_url)
    client = TestClient(app)

    response = client.get(
        "/api/transactions",
        headers=_auth_headers(),
        params={"page": 1, "page_size": 1},
    )

    assert response.status_code == 200
    payload = response.json()
    [item] = payload["items"]
    assert item["id"] == "txn_april_recent"
    assert item["match_status"] == "unique_match"
    assert item["candidate_count"] == 1


def test_get_transactions_allows_owner_with_finance_scope() -> None:
    """守护 owner + finance package 的读权限不变量，避免交易工作台被旧特判重新挡回去。"""

    client = TestClient(app)

    response = client.get(
        "/api/transactions",
        headers=_auth_headers("web:desktop:owner-session"),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 3
    assert [item["id"] for item in payload["items"]] == [
        "txn_april_recent",
        "txn_april_older",
        "txn_march_pending",
    ]


def test_get_transaction_detail_returns_linked_invoice_and_reasoning() -> None:
    """守护详情页 payload：分类摘要、对账摘要、审批锚点和已关联票据必须一次返回。"""

    client = TestClient(app)

    response = client.get(
        "/api/transactions/txn_april_recent",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["transaction"]["id"] == "txn_april_recent"
    assert payload["transaction"]["pcg_code"] == "626"
    assert (
        payload["transaction"]["reasoning"]
        == "Finance confirmed the telecom mapping after review."
    )
    assert payload["transaction"]["match_status"] == "unique_match"
    assert payload["transaction"]["match_score"] == 88.0
    assert payload["transaction"]["match_confidence"] == "high"
    assert payload["transaction"]["match_source"] == "scoring_engine"
    assert (
        payload["transaction"]["allocation_group_id"]
        == "allocation-group:approval_ticket_april_recent"
    )
    assert payload["transaction"]["allocation_status"] == "confirmed"
    assert payload["transaction"]["allocation_confidence"] == 0.88
    assert payload["transaction"]["candidate_count"] == 1
    assert payload["approval_ticket_id"] == "approval_ticket_april_recent"
    assert payload["linked_invoice"]["id"] == "invoice_april_recent"
    assert payload["linked_invoice"]["invoice_number"] == "FAC-2026-004"


def test_get_transaction_detail_allows_owner_with_finance_scope() -> None:
    """守护 owner 点击交易行后的详情链路，避免列表放开后详情接口仍然 403。"""

    client = TestClient(app)

    response = client.get(
        "/api/transactions/txn_april_recent",
        headers=_auth_headers("web:desktop:owner-session"),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["transaction"]["id"] == "txn_april_recent"
    assert payload["transaction"]["pcg_code"] == "626"


def test_upsert_classification_persists_pcg_name_zh_from_pcg_master() -> None:
    """守护中文展示真相：classification 写入时必须同步主数据里的 display_name_zh。"""

    database_url = environ["KEEYA_DATABASE_URL"]
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = connection.execute(
            text(
                """
                SELECT pcg_name_zh
                FROM classifications
                WHERE transaction_id = 'txn_april_recent'
                """
            )
        ).mappings().one()
    engine.dispose()

    assert row["pcg_name_zh"] == "通信与网络"
