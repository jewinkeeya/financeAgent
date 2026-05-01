from __future__ import annotations

from datetime import UTC, datetime
from os import environ
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from keeya_api.infra.database import reset_engine_cache
from keeya_api.routers.invoices import router as invoices_router
from migrations.schema import (
    approval_tickets,
    approval_transaction_matches,
    bank_accounts,
    companies,
    invoices,
    metadata,
    sessions,
    source_files,
    transactions,
    user_company_access,
    users,
)

app = FastAPI()
app.include_router(invoices_router)


def _seed_invoice_views_db(tmp_path: Path) -> str:
    """为凭证列表/详情视图准备 approval-centric 对账夹具。"""

    database_url = f"sqlite:///{tmp_path / 'invoice_views.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_finance_1", "email": "finance@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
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
            source_files.insert(),
            [
                {
                    "id": "source_invoice_shared_a",
                    "company_id": "company_demo",
                    "storage_key": "uploads/shared_a.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-shared-a",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "source_invoice_shared_b",
                    "company_id": "company_demo",
                    "storage_key": "uploads/shared_b.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-shared-b",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "source_invoice_fallback_c",
                    "company_id": "company_demo",
                    "storage_key": "uploads/fallback_c.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-fallback-c",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "source_invoice_pending_d",
                    "company_id": "company_demo",
                    "storage_key": "uploads/pending_d.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-pending-d",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
        connection.execute(
            invoices.insert(),
            [
                {
                    "id": "invoice_shared_a",
                    "company_id": "company_demo",
                    "source_file_id": "source_invoice_shared_a",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Orange Business",
                    "invoice_number": "FAC-2026-A",
                    "invoice_date": datetime(2026, 4, 10, tzinfo=UTC),
                    "invoice_amount_minor": 6000,
                    "currency": "EUR",
                    "invoice_status": "confirmed",
                    "line_items_json": None,
                    "updated_at": datetime(2026, 4, 10, tzinfo=UTC),
                },
                {
                    "id": "invoice_shared_b",
                    "company_id": "company_demo",
                    "source_file_id": "source_invoice_shared_b",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Orange Business",
                    "invoice_number": "FAC-2026-B",
                    "invoice_date": datetime(2026, 4, 10, tzinfo=UTC),
                    "invoice_amount_minor": 6050,
                    "currency": "EUR",
                    "invoice_status": "confirmed",
                    # AI 编辑注释：这里显式保留 PRD 08 约定的 OCR 行项目原始结构，
                    # 也就是 `unit_price` / `amount` 使用主币单位金额，而不是预先换算好的
                    # `*_minor`。接口测试要锁定真实详情路由会把这类历史/真实存量数据
                    # 规范化成前端契约，避免页面第三、四列重新退化成破折号。
                    "line_items_json": [
                        {
                            "description": "MONTRE OMEGA",
                            "quantity": 1,
                            "unit_price": 3500.0,
                            "amount": 3500.0,
                        }
                    ],
                    "updated_at": datetime(2026, 4, 11, tzinfo=UTC),
                },
                {
                    "id": "invoice_fallback_c",
                    "company_id": "company_demo",
                    "source_file_id": "source_invoice_fallback_c",
                    "verification_status": "PASS",
                    "confirmation_status": "confirmed",
                    "supplier_name": "Hotel Demo",
                    "invoice_number": "HOTEL-2026-C",
                    "invoice_date": datetime(2026, 4, 9, tzinfo=UTC),
                    "invoice_amount_minor": 9800,
                    "currency": "EUR",
                    "invoice_status": "confirmed",
                    "line_items_json": None,
                    "updated_at": datetime(2026, 4, 12, tzinfo=UTC),
                },
                {
                    "id": "invoice_pending_d",
                    "company_id": "company_demo",
                    "source_file_id": "source_invoice_pending_d",
                    "verification_status": "PENDING",
                    "confirmation_status": "pending",
                    "supplier_name": "Pending Vendor",
                    "invoice_number": "WAIT-2026-D",
                    "invoice_date": datetime(2026, 4, 8, tzinfo=UTC),
                    "invoice_amount_minor": 3200,
                    "currency": "EUR",
                    "invoice_status": "pending_confirmation",
                    # AI 编辑注释：SQLite executemany 会按首批 keys 固定插入列集合，
                    # 所以这里给所有凭证都补齐 `line_items_json`，避免只有一条夹具声明该列时
                    # 被批量插入悄悄忽略，导致 API 测试误以为详情路由没有透传明细。
                    "line_items_json": None,
                    "updated_at": datetime(2026, 4, 13, tzinfo=UTC),
                },
            ],
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_shared_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 15, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange payment",
                    "bank_reference": "ORANGE-APRIL",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                },
                {
                    "id": "txn_fallback_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 4, 16, tzinfo=UTC),
                    "amount_minor": -9800,
                    "currency": "EUR",
                    "counterparty_name": "Hotel Demo",
                    "description": "Hotel payment",
                    "bank_reference": "HOTEL-APRIL",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -9800,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_shared_1",
                    "company_id": "company_demo",
                    "ticket_type": "expense",
                    "source_doc_id": "source_invoice_shared_a",
                    "status": "approved",
                    "amount_minor": 12050,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_employee_1",
                    "counterparty_name": "Orange Business",
                    "evidence_source_file_ids": [
                        "source_invoice_shared_a",
                        "source_invoice_shared_b",
                    ],
                    "matched_transaction_id": None,
                    "reconciliation_status": "Matched",
                    "updated_at": datetime(2026, 4, 18, tzinfo=UTC),
                },
                {
                    "id": "approval_fallback_1",
                    "company_id": "company_demo",
                    "ticket_type": "expense",
                    "source_doc_id": "source_invoice_fallback_c",
                    "status": "approved",
                    "amount_minor": 9800,
                    "currency": "EUR",
                    "source_channel": "desktop",
                    "applicant_id": "user_finance_1",
                    "counterparty_name": "Hotel Demo",
                    "evidence_source_file_ids": ["source_invoice_fallback_c"],
                    "matched_transaction_id": "txn_fallback_1",
                    "reconciliation_status": "Matched",
                    "updated_at": datetime(2026, 4, 17, tzinfo=UTC),
                },
            ],
        )
        connection.execute(
            approval_transaction_matches.insert().values(
                id="match_shared_1",
                company_id="company_demo",
                approval_ticket_id="approval_shared_1",
                transaction_id="txn_shared_1",
                batch_id="batch_shared_1",
                match_status="unique_match",
                reconciliation_status="Matched",
                score=98.5,
                match_confidence="high",
                match_source="reference_match",
                candidate_rank=1,
                updated_at=datetime(2026, 4, 18, tzinfo=UTC),
            )
        )

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def _invoice_views_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = _seed_invoice_views_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


def _auth_headers() -> dict[str, str]:
    """为凭证视图接口构造最小鉴权头。"""

    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _employee_auth_headers() -> dict[str, str]:
    """为员工自助查看审批证据发票构造最小鉴权头。"""

    return {
        "X-Keeya-Session-Id": "web:desktop:employee-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _rename_approval_match_table_to_legacy_name(database_url: str) -> None:
    """把测试库切成线上仍在使用的旧匹配表名。"""

    # AI 编辑注释：线上库当前没有 `approval_transaction_matches`，但仍保留
    # `invoice_transaction_matches` 旧表名；这个夹具只改表名，不改业务数据，
    # 用来复现凭证列表接口在真实线上 schema 下的 500。
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE approval_transaction_matches RENAME TO invoice_transaction_matches")
        )
    engine.dispose()


def test_get_invoices_derives_match_state_from_approval_evidence_chain() -> None:
    """同一审批单挂多张凭证时，列表应通过审批关系回推两张凭证都已匹配。"""

    client = TestClient(app)

    response = client.get("/api/invoices", headers=_auth_headers())

    assert response.status_code == 200
    items_by_id = {item["id"]: item for item in response.json()["items"]}
    assert items_by_id["invoice_shared_a"]["match_state"] == "matched"
    assert items_by_id["invoice_shared_b"]["match_state"] == "matched"
    assert items_by_id["invoice_fallback_c"]["match_state"] == "matched"
    assert items_by_id["invoice_pending_d"]["match_state"] == "pending"


def test_get_invoices_reads_legacy_invoice_match_table_when_approval_table_missing() -> None:
    """线上旧表名仍存在时，凭证列表不应因为缺新表名而 500。"""

    database_url = environ["KEEYA_DATABASE_URL"]
    _rename_approval_match_table_to_legacy_name(database_url)

    client = TestClient(app)

    response = client.get("/api/invoices", headers=_auth_headers())

    assert response.status_code == 200
    items_by_id = {item["id"]: item for item in response.json()["items"]}
    assert items_by_id["invoice_shared_a"]["match_state"] == "matched"
    assert items_by_id["invoice_shared_b"]["match_state"] == "matched"


def test_get_invoice_detail_uses_approval_transaction_match_without_invoice_fk() -> None:
    """详情页应通过审批单证据归属命中共享交易，不再依赖匹配表里的 invoice 外键。"""

    client = TestClient(app)

    response = client.get("/api/invoices/invoice_shared_b", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["invoice"]["id"] == "invoice_shared_b"
    assert payload["matched_transaction"]["id"] == "txn_shared_1"
    assert payload["matched_transaction"]["match_status"] == "unique_match"
    assert payload["matched_transaction"]["score"] == 98.5


def test_get_invoice_detail_normalizes_line_item_major_amount_fields() -> None:
    """详情页应把 line_items_json 里的 unit_price/amount 主币金额换算成 minor units。"""

    client = TestClient(app)

    response = client.get("/api/invoices/invoice_shared_b", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["line_items"] == [
        {
            "description": "MONTRE OMEGA",
            "quantity": 1.0,
            "unit_price_minor": 350000,
            "amount_minor": 350000,
            "tva_rate": None,
        }
    ]


def test_employee_can_read_invoice_detail_through_own_approval_context() -> None:
    """员工从自己的审批草稿/申请上下文进入时，可以读取该审批引用的发票详情。"""

    client = TestClient(app)

    response = client.get(
        "/api/invoices/invoice_shared_b?approval_ticket_id=approval_shared_1",
        headers=_employee_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["invoice"]["id"] == "invoice_shared_b"
    assert payload["invoice"]["source_file_id"] == "source_invoice_shared_b"


def test_employee_approval_context_rejects_unattached_invoice_detail() -> None:
    """员工带审批上下文查看发票时，后端仍要校验证据绑定关系。"""

    client = TestClient(app)

    response = client.get(
        "/api/invoices/invoice_fallback_c?approval_ticket_id=approval_shared_1",
        headers=_employee_auth_headers(),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "invoice is not attached to approval ticket"


def test_get_invoice_detail_falls_back_to_approval_ticket_link_when_match_row_missing() -> None:
    """旧数据只有 approval.matched_transaction_id 时，详情页仍应展示真实已匹配流水。"""

    client = TestClient(app)

    response = client.get("/api/invoices/invoice_fallback_c", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["invoice"]["id"] == "invoice_fallback_c"
    assert payload["matched_transaction"]["id"] == "txn_fallback_1"
    assert payload["matched_transaction"]["match_status"] == "approval_ticket_linked"
    assert payload["matched_transaction"]["score"] is None
