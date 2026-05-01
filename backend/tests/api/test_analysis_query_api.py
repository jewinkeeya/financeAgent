from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    analysis_query_logs,
    approval_tickets,
    bank_accounts,
    companies,
    metadata,
    sessions,
    transactions,
    user_company_access,
    users,
)


@pytest.fixture()
def analysis_api_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """构造 analysis API 的隔离数据库。

    这里必须一次性创建 company/bank_account/transaction 三张最小依赖表，
    否则 guardrail 虽然能放行 SQL，但执行层会因为基础外键关系不完整而失败，导致
    路由测试误判成“接口实现问题”。
    """

    database_url = f"sqlite:///{tmp_path / 'analysis_api.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        # 中文注释：analysis 路由现在必须通过持久化 session 恢复权限。
        # API 测试夹具显式落库用户、membership 与 session，避免退回已禁用的 local header fallback。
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
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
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
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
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
            bank_accounts.insert().values(
                id="bank_demo",
                company_id="company_demo",
                display_name="Demo BNP",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_expense_big",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo",
                    "booked_at": datetime(2026, 2, 1, tzinfo=UTC),
                    "amount_minor": -120_000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor A",
                    "description": "Office rent",
                    "bank_reference": "REF-A",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -120_000,
                },
                {
                    "id": "txn_expense_small",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo",
                    "booked_at": datetime(2026, 2, 2, tzinfo=UTC),
                    "amount_minor": -10_000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor B",
                    "description": "Snacks",
                    "bank_reference": "REF-B",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -10_000,
                },
            ],
        )
        connection.execute(
            approval_tickets.insert(),
            [
                {
                    "id": "approval_finance_expense_1",
                    "company_id": "company_demo",
                    "ticket_type": "expense",
                    "source_doc_id": "source_doc_finance_expense_1",
                    "status": "pending_finance",
                    "current_node": "finance_review",
                    "applicant_id": "user_finance_1",
                    "amount_minor": 18_000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                },
                {
                    "id": "approval_employee_expense_1",
                    "company_id": "company_demo",
                    "ticket_type": "expense",
                    "source_doc_id": "source_doc_employee_expense_1",
                    "status": "pending_finance",
                    "current_node": "finance_review",
                    "applicant_id": "user_employee_1",
                    "amount_minor": 12_000,
                    "currency": "EUR",
                    "source_channel": "desktop",
                },
            ],
        )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()
    engine.dispose()


def _auth_headers(session_id: str = "web:desktop:finance-session") -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def test_analysis_query_api_returns_structured_chart_payload(analysis_api_db: None) -> None:
    """query 接口应返回第13章约定的结构化字段。"""

    client = TestClient(create_app())
    response = client.post(
        "/api/analysis/query",
        headers=_auth_headers(),
        json={"question": "最大的1笔支出"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "success"
    assert payload["row_count"] == 1
    assert payload["guardrail_status"] == "allowed"
    assert payload["canvas_view"] == "chart"
    assert payload["visualization"]["type"] in {
        "number",
        "table",
        "bar_chart",
        "line_chart",
        "pie_chart",
    }
    assert isinstance(payload["suggested_follow_up_question"], str)
    assert payload["suggested_follow_up_question"].startswith("如果你愿意")


def test_analysis_query_api_enforces_employee_self_scope(analysis_api_db: None) -> None:
    """employee session 只能查询本人审批数量，不能读取公司成员数量。"""

    client = TestClient(create_app())
    allowed_response = client.post(
        "/api/analysis/query",
        headers=_auth_headers("web:desktop:employee-session"),
        json={"question": "我提交了多少个报销审批申请"},
    )
    assert allowed_response.status_code == 200
    allowed_payload = allowed_response.json()
    assert allowed_payload["status"] == "success"
    assert allowed_payload["result_data"][0]["expense_claim_approval_count"] == 1
    assert allowed_payload["meta"]["effective_query_scope"] == "self"

    denied_response = client.post(
        "/api/analysis/query",
        headers=_auth_headers("web:desktop:employee-session"),
        json={"question": "我们公司有多少人？"},
    )
    assert denied_response.status_code == 200
    denied_payload = denied_response.json()
    assert denied_payload["status"] == "rejected"
    assert denied_payload["error_category"] == "analysis_query_scope_not_allowed"
    assert denied_payload["sql_executed"] is None
    assert "只能查询本人提交或与本人相关的数据" in denied_payload["interpretation"]


def test_analysis_query_api_owner_can_query_company_scope(analysis_api_db: None) -> None:
    """owner 与 finance 一样可以执行公司范围自然语言查询。"""

    client = TestClient(create_app())
    response = client.post(
        "/api/analysis/query",
        headers=_auth_headers("web:desktop:owner-session"),
        json={"question": "我们公司有多少人？"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "success"
    assert payload["result_data"][0]["company_user_count"] == 3
    assert "在本系统中当前可查询到你们公司有 3 人" in str(payload["interpretation"])
    assert payload["meta"]["effective_query_scope"] == "company"


def test_analysis_query_log_detail_api_reads_same_company_log(analysis_api_db: None) -> None:
    """logs 接口应能读取同公司日志，且不存在的 query_id 返回 404。"""

    client = TestClient(create_app())
    query_response = client.post(
        "/api/analysis/query",
        headers=_auth_headers(),
        json={"question": "最大的1笔支出"},
    )
    assert query_response.status_code == 200

    database_url = str(__import__("os").environ["KEEYA_DATABASE_URL"])
    engine = create_engine(database_url)
    with engine.begin() as connection:
        log_id = str(
            connection.execute(
                select(analysis_query_logs.c.id).order_by(analysis_query_logs.c.created_at.desc())
            ).scalar_one()
        )
    engine.dispose()

    found_response = client.get(
        f"/api/analysis/logs/{log_id}",
        headers=_auth_headers(),
    )
    assert found_response.status_code == 200
    found_payload = found_response.json()
    assert found_payload["id"] == log_id
    assert found_payload["company_id"] == "company_demo"
    assert found_payload["query_intent"] == "top_expenses"

    not_found_response = client.get(
        "/api/analysis/logs/not_exists",
        headers=_auth_headers(),
    )
    assert not_found_response.status_code == 404
    assert not_found_response.json()["detail"] == "analysis_query_log_not_found"
