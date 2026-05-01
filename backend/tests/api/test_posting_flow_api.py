from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

from keeya_api.app import app
from keeya_api.application.posting_flow_query import (
    _event_timeline_payload,
    _journal_timeline_payload,
)
from keeya_api.auth.dependencies import get_auth_context
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext, SessionIdentifierContract, ShareScopeContract
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import (
    accounting_events,
    approval_action_logs,
    approval_posting_links,
    approval_tickets,
    bank_accounts,
    companies,
    journal_entries,
    journal_lines,
    metadata,
    reconciliation_allocations,
    sessions,
    transactions,
    user_company_access,
    users,
)


def _seed_posting_flow_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'posting_flow_api.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    now = datetime(2026, 4, 30, 9, 0, tzinfo=UTC)

    with engine.begin() as connection:
        # AI 编辑注释：测试库只 seed Posting Flow 只读查询会触达的最小表集合。
        # 这里刻意包含跨公司、closed approve/reject、journal_lines 和同 group 其他 ticket，
        # 用一个 fixture 守住租户边界、审批可见性与“不读分录行明细”的业务风险。
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance", "email": "finance@example.com"},
                {"id": "user_employee", "email": "employee@example.com"},
                {"id": "user_other", "email": "other@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance",
                    "company_id": "company_demo",
                    "user_id": "user_finance",
                    "role": "finance",
                },
                {
                    "id": "access_other",
                    "company_id": "company_other",
                    "user_id": "user_other",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:other-session",
                    "company_id": "company_other",
                    "actor_id": "user_other",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "share:posting:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-posting",
                        "scope_code": "approval_context_only",
                        "permissions": ["posting.view"],
                        "resource_ids": ["ticket_approved"],
                    },
                },
            ],
        )
        connection.execute(
            bank_accounts.insert(),
            [
                {
                    "id": "bank_demo",
                    "company_id": "company_demo",
                    "display_name": "Demo bank",
                },
                {
                    "id": "bank_other",
                    "company_id": "company_other",
                    "display_name": "Other bank",
                },
            ],
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_demo_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo",
                    "booked_at": now,
                    "amount_minor": -12000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor A",
                    "description": "Vendor payment",
                    "bank_reference": "BANK-1",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -12000,
                },
                {
                    "id": "txn_demo_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo",
                    "booked_at": now,
                    "amount_minor": -5000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor B",
                    "description": "Other ticket payment",
                    "bank_reference": "BANK-2",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -5000,
                },
            ],
        )
        _insert_ticket(
            connection,
            ticket_id="ticket_approved",
            company_id="company_demo",
            status="approved",
            amount_minor=12000,
        )
        _insert_ticket(
            connection,
            ticket_id="ticket_closed_approved",
            company_id="company_demo",
            status="closed",
            amount_minor=8000,
        )
        _insert_ticket(
            connection,
            ticket_id="ticket_closed_rejected",
            company_id="company_demo",
            status="closed",
            amount_minor=7000,
        )
        _insert_ticket(
            connection,
            ticket_id="ticket_pending",
            company_id="company_demo",
            status="pending_finance",
            amount_minor=6000,
        )
        _insert_ticket(
            connection,
            ticket_id="ticket_other_company",
            company_id="company_other",
            status="approved",
            amount_minor=9000,
        )
        connection.execute(
            approval_action_logs.insert(),
            [
                {
                    "id": "log_closed_approved",
                    "company_id": "company_demo",
                    "ticket_id": "ticket_closed_approved",
                    "node_code": "finance_review",
                    "approver_id": "user_finance",
                    "action": "approval.approve",
                    "acted_at": datetime(2026, 4, 29, 9, 0, tzinfo=UTC),
                },
                {
                    "id": "log_closed_rejected",
                    "company_id": "company_demo",
                    "ticket_id": "ticket_closed_rejected",
                    "node_code": "finance_review",
                    "approver_id": "user_finance",
                    "action": "approval.reject",
                    "acted_at": datetime(2026, 4, 29, 10, 0, tzinfo=UTC),
                },
            ],
        )
        connection.execute(
            approval_posting_links.insert(),
            [
                {
                    "id": "link_ticket_approved",
                    "company_id": "company_demo",
                    "ticket_id": "ticket_approved",
                    "ticket_type": "vendor_payment",
                    "allocation_group_id": "group-shared",
                    "approval_display_ref": "APP-001",
                    "posting_status": "partially_posted",
                    "posting_refs_json": {},
                    "last_posted_at": datetime(2026, 4, 30, 12, 0, tzinfo=UTC),
                },
                {
                    "id": "link_ticket_closed_approved",
                    "company_id": "company_demo",
                    "ticket_id": "ticket_closed_approved",
                    "ticket_type": "vendor_payment",
                    "allocation_group_id": None,
                    "approval_display_ref": "APP-002",
                    "posting_status": "posted",
                    "posting_refs_json": {},
                    "last_posted_at": None,
                },
            ],
        )
        connection.execute(
            accounting_events.insert(),
            [
                _event_row(
                    event_id="event_recognition_approved",
                    event_type="expense_recognition",
                    source_type="approval_ticket",
                    source_id="ticket_approved",
                    amount_minor=12000,
                    status="posted",
                    payload_json={"ticket_id": "ticket_approved"},
                ),
                _event_row(
                    event_id="event_settlement_approved",
                    event_type="supplier_settlement",
                    source_type="allocation_group",
                    source_id="group-shared",
                    amount_minor=5000,
                    status="posted",
                    payload_json={
                        "ticket_ids": ["ticket_approved"],
                        "allocation_group_id": "group-shared",
                    },
                ),
                _event_row(
                    event_id="event_group_other_ticket",
                    event_type="supplier_settlement",
                    source_type="allocation_group",
                    source_id="group-shared",
                    amount_minor=5000,
                    status="posted",
                    payload_json={
                        "ticket_ids": ["ticket_other_group"],
                        "allocation_group_id": "group-shared",
                    },
                ),
                _event_row(
                    event_id="event_source_only_not_counted",
                    event_type="expense_recognition",
                    source_type="approval_ticket",
                    source_id="ticket_approved",
                    amount_minor=99999,
                    status="posted",
                    payload_json={},
                ),
                _event_row(
                    event_id="event_recognition_reversed",
                    event_type="expense_recognition",
                    source_type="approval_ticket",
                    source_id="ticket_approved",
                    amount_minor=12000,
                    status="reversed",
                    payload_json={"ticket_id": "ticket_approved"},
                ),
            ],
        )
        connection.execute(
            reconciliation_allocations.insert(),
            [
                {
                    "id": "alloc_ticket_approved",
                    "allocation_group_id": "group-shared",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "ticket_approved",
                    "source_line_id": "ticket_approved",
                    "approval_ticket_id": None,
                    "bank_transaction_id": "txn_demo_1",
                    "allocated_amount_minor": 5000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "manual",
                    "status": "confirmed",
                    "confirmed_at": now,
                },
                {
                    "id": "alloc_same_group_other_ticket",
                    "allocation_group_id": "group-shared",
                    "company_id": "company_demo",
                    "source_object_type": "approval_ticket",
                    "source_object_id": "ticket_other_group",
                    "source_line_id": "ticket_other_group",
                    "approval_ticket_id": "ticket_other_group",
                    "bank_transaction_id": "txn_demo_2",
                    "allocated_amount_minor": 5000,
                    "currency": "EUR",
                    "allocation_direction": "outbound",
                    "match_mode": "manual",
                    "status": "confirmed",
                    "confirmed_at": now,
                },
            ],
        )
        connection.execute(
            journal_entries.insert(),
            [
                {
                    "id": "jentry_recognition_approved",
                    "company_id": "company_demo",
                    "source_event_id": "event_recognition_approved",
                    "entry_no": "JE-001",
                    "entry_date": datetime(2026, 4, 30, 12, 0, tzinfo=UTC),
                    "entry_type": "recognition",
                    "status": "posted",
                    "currency": "EUR",
                    "description": "Recognition",
                    "total_debit_minor": 12000,
                    "total_credit_minor": 12000,
                    "is_balanced": True,
                    "posted_at": datetime(2026, 4, 30, 12, 0, tzinfo=UTC),
                },
                {
                    "id": "jentry_settlement_approved",
                    "company_id": "company_demo",
                    "source_event_id": "event_settlement_approved",
                    "entry_no": "JE-002",
                    "entry_date": datetime(2026, 4, 30, 13, 0, tzinfo=UTC),
                    "entry_type": "settlement",
                    "status": "posted",
                    "currency": "EUR",
                    "description": "Settlement",
                    "total_debit_minor": 5000,
                    "total_credit_minor": 5000,
                    "is_balanced": True,
                    "posted_at": datetime(2026, 4, 30, 13, 0, tzinfo=UTC),
                },
            ],
        )
        connection.execute(
            journal_lines.insert(),
            [
                {
                    "id": "jline_hidden_1",
                    "entry_id": "jentry_recognition_approved",
                    "line_no": 1,
                    "pcg_code": "626",
                    "debit_amount_minor": 12000,
                    "credit_amount_minor": 0,
                    "description": "line detail must not leak",
                    "ticket_id": "ticket_approved",
                },
                {
                    "id": "jline_hidden_2",
                    "entry_id": "jentry_recognition_approved",
                    "line_no": 2,
                    "pcg_code": "401",
                    "debit_amount_minor": 0,
                    "credit_amount_minor": 12000,
                    "description": "line detail must not leak",
                    "ticket_id": "ticket_approved",
                },
            ],
        )

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def posting_flow_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_posting_flow_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    app.dependency_overrides.clear()
    reset_engine_cache()


def test_posting_flow_list_includes_only_approved_and_closed_approved_tickets() -> None:
    client = TestClient(app)

    response = client.get("/api/posting/flow", headers=_finance_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    assert payload["company_id"] == "company_demo"
    assert payload["summary"]["total"] == 2
    assert payload["summary"]["partially_posted"] == 1
    assert payload["summary"]["posted"] == 1
    assert {item["ticket_id"] for item in payload["items"]} == {
        "ticket_approved",
        "ticket_closed_approved",
    }
    approved_item = _find_item(payload["items"], "ticket_approved")
    assert approved_item["status"] == "partially_posted"
    assert approved_item["approval"]["ticket_type"] == "vendor_payment"
    assert approved_item["recognition_summary"]["count"] == 1
    assert approved_item["settlement_summary"]["count"] == 1
    assert approved_item["allocation_summary"]["count"] == 1
    assert approved_item["open_item_summary"]["status"] == "partially_settled"
    assert approved_item["journal_summary"]["count"] == 2
    assert approved_item["report_readiness_summary"]["status"] == "review_required"


def test_posting_flow_list_uses_batched_queries_instead_of_per_ticket_n_plus_one() -> None:
    statements: list[str] = []

    def capture_selects(
        _connection,
        _cursor,
        statement: str,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        normalized = statement.strip().upper()
        if normalized.startswith("SELECT"):
            statements.append(statement)

    event.listen(Engine, "before_cursor_execute", capture_selects)
    try:
        response = TestClient(app).get("/api/posting/flow", headers=_finance_headers())
    finally:
        event.remove(Engine, "before_cursor_execute", capture_selects)

    assert response.status_code == 200
    business_statements = [
        statement
        for statement in statements
        if any(
            table_name in statement
            for table_name in (
                "approval_tickets",
                "approval_action_logs",
                "accounting_events",
                "reconciliation_allocations",
                "journal_entries",
            )
        )
    ]
    # AI 编辑注释：这个上限守住 Posting Flow 列表页的性能边界。
    # 列表页只能批量读取审批/桥接、事件、分摊和凭证头；如果未来按每张审批单循环查
    # recognition / settlement / allocation / open item / journal，这个测试会立刻失败。
    assert len(business_statements) <= 6


def test_posting_flow_detail_hides_closed_rejected_pending_and_cross_company() -> None:
    client = TestClient(app)

    for ticket_id in (
        "ticket_closed_rejected",
        "ticket_pending",
        "ticket_other_company",
        "missing_ticket",
    ):
        response = client.get(f"/api/posting/flow/{ticket_id}", headers=_finance_headers())
        assert response.status_code == 404


def test_posting_flow_company_isolation_for_list_and_detail() -> None:
    client = TestClient(app)

    list_response = client.get("/api/posting/flow", headers=_other_company_headers())
    assert list_response.status_code == 200
    other_items = list_response.json()["items"]
    assert [item["ticket_id"] for item in other_items] == ["ticket_other_company"]
    assert other_items[0]["status"] == "not_started"

    detail_response = client.get(
        "/api/posting/flow/ticket_approved",
        headers=_other_company_headers(),
    )
    assert detail_response.status_code == 404


def test_posting_flow_requires_posting_view_without_posting_run_fallback() -> None:
    client = TestClient(app)

    view_response = client.get("/api/posting/flow", headers=_finance_headers())
    assert view_response.status_code == 200

    app.dependency_overrides[get_auth_context] = lambda: _auth_context(
        allowed_actions=["posting.run"],
    )
    run_only_response = client.get("/api/posting/flow")
    assert run_only_response.status_code == 403
    assert run_only_response.json()["detail"] == "required action is not allowed"


def test_posting_flow_rejects_share_scoped_session() -> None:
    client = TestClient(app)

    response = client.get(
        "/api/posting/flow",
        headers={"X-Keeya-Session-Id": "share:posting:reviewer-session"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


def test_posting_flow_rejects_unknown_status_filter_with_422() -> None:
    client = TestClient(app)

    response = client.get(
        "/api/posting/flow?status=settled",
        headers=_finance_headers(),
    )

    assert response.status_code == 422


def test_posting_flow_status_filter_uses_canonical_link_status() -> None:
    client = TestClient(app)

    response = client.get(
        "/api/posting/flow?status=not_started",
        headers=_finance_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 0
    assert payload["items"] == []


def test_posting_flow_detail_does_not_expose_journal_lines() -> None:
    client = TestClient(app)

    response = client.get(
        "/api/posting/flow/ticket_approved",
        headers=_finance_headers(),
    )

    assert response.status_code == 200
    payload_text = response.text
    payload = response.json()
    assert payload["journal"]["posted_entry_count"] == 2
    assert "journal_lines" not in payload_text
    assert "jline_hidden_1" not in payload_text
    assert "line detail must not leak" not in payload_text


def test_posting_flow_detail_uses_open_item_projection_behavior() -> None:
    client = TestClient(app)

    response = client.get(
        "/api/posting/flow/ticket_approved",
        headers=_finance_headers(),
    )

    assert response.status_code == 200
    open_item = response.json()["open_item"]
    assert open_item["status"] == "partially_settled"
    assert open_item["original_amount_minor"] == 12000
    assert open_item["settled_amount_minor"] == 5000
    assert open_item["remaining_amount_minor"] == 7000


def test_posting_flow_timeline_serializes_numeric_trace_descriptions_as_strings() -> None:
    # AI 编辑注释：线上 PostgreSQL 的 event_id / journal entry id 可来自 BIGINT 字段。
    # Posting Flow detail API 的 timeline description 是前端直接渲染的 trace 文案，
    # 必须在后端 read model 边界统一收敛成 string/null，避免浏览器对数字调用
    # string formatter 时崩溃成空白页。
    event_payload = _event_timeline_payload(
        {
            "status": "posted",
            "event_type": "expense_recognition",
            "accounting_date": datetime(2026, 4, 30, tzinfo=UTC),
            "event_id": 1445247033958150237,
        },
    )
    journal_payload = _journal_timeline_payload(
        {
            "status": "posted",
            "entry_no": "JE-001",
            "entry_date": datetime(2026, 4, 30, tzinfo=UTC),
            "posted_at": None,
            "id": 3994307321099560438,
        },
    )

    assert event_payload["description"] == "1445247033958150237"
    assert journal_payload["description"] == "3994307321099560438"


def _insert_ticket(
    connection,
    *,
    ticket_id: str,
    company_id: str,
    status: str,
    amount_minor: int,
) -> None:
    connection.execute(
        approval_tickets.insert().values(
            id=ticket_id,
            company_id=company_id,
            ticket_type="vendor_payment",
            source_doc_id=f"source-{ticket_id}",
            status=status,
            current_node=(
                "approval_completed" if status in {"approved", "closed"} else "finance_review"
            ),
            applicant_id="user_employee",
            amount_minor=amount_minor,
            currency="EUR",
            source_channel="desktop",
            counterparty_name="Vendor A",
            expected_date=datetime(2026, 4, 30, tzinfo=UTC),
            due_date=datetime(2026, 5, 30, tzinfo=UTC),
            external_reference=f"EXT-{ticket_id}",
            reconciliation_status="Matched" if status in {"approved", "closed"} else None,
        )
    )


def _event_row(
    *,
    event_id: str,
    event_type: str,
    source_type: str,
    source_id: str,
    amount_minor: int,
    status: str,
    payload_json: dict[str, object],
) -> dict[str, object]:
    return {
        "event_id": event_id,
        "company_id": "company_demo",
        "event_type": event_type,
        "source_type": source_type,
        "source_id": source_id,
        "scenario_code": event_type,
        "accounting_date": datetime(2026, 4, 30, tzinfo=UTC),
        "amount_minor": amount_minor,
        "currency": "EUR",
        "idempotency_key": f"idempotency:{event_id}",
        "status": status,
        "payload_json": payload_json,
        "created_by": "user_finance",
    }


def _finance_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:finance-session"}


def _other_company_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:other-session"}


def _find_item(items: list[dict[str, object]], ticket_id: str) -> dict[str, object]:
    for item in items:
        if item["ticket_id"] == ticket_id:
            return item
    raise AssertionError(f"missing item {ticket_id}")


def _auth_context(
    *,
    allowed_actions: list[str],
    share_scope: ShareScopeContract | None = None,
) -> AuthContext:
    return AuthContext(
        user_id="user_finance",
        actor_id="user_finance",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=allowed_actions,
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=SessionIdentifierContract(
            raw="web:desktop:override",
            namespace="web",
            channel=Channel.DESKTOP,
            subject="desktop",
            opaque_id="override",
        ),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=share_scope,
    )
