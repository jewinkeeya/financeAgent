from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event

from keeya_api.infra.database import get_engine
from migrations.schema import (
    approval_action_logs,
    approval_rule_hits,
    approval_tickets,
    job_check_results,
)
from tests.api import task_inbox_test_utils as inbox_utils

PAST = inbox_utils.PAST
_auth_headers = inbox_utils.auth_headers
_env_database_url = inbox_utils.env_database_url
_insert_current_item = inbox_utils.insert_current_item
_insert_job = inbox_utils.insert_job
_insert_notification = inbox_utils.insert_notification
_insert_work_item = inbox_utils.insert_work_item
_json_text = inbox_utils.json_text

# pytest 只会在测试模块/conftest/plugin 中发现 fixture；这里把
# helper 模块里的隔离 TestClient fixture 重新暴露为当前模块全局名，避免
# 使用 pytest_plugins 时出现“模块已导入，无法 rewrite”的告警。
inbox_client = inbox_utils.inbox_client


def _insert_approval_ticket(
    database_url: str,
    *,
    ticket_id: str,
    applicant_id: str = "user_employee_1",
    current_node: str,
    due_date=inbox_utils.FUTURE,
    purpose_description: str | None = None,
    submitted_at=PAST,
    status: str,
) -> None:
    """写入最小审批单夹具，复现 Pending 与审批列表割裂的场景。"""

    # AI 编辑注释：这个 helper 故意只直写 `approval_tickets` 主表，而不补 jobs/work_items。
    # 测试目标正是锁定“审批对象已经进入正式状态机，但 Task Inbox 还没有任何 runtime task
    # 承接”这一缺口；如果这里先造 task runtime 数据，就无法证明 Pending 空列表的根因。
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id=f"doc-{ticket_id}",
                status=status,
                current_node=current_node,
                applicant_id=applicant_id,
                amount_minor=12_050,
                currency="EUR",
                source_channel="desktop",
                counterparty_name=f"Counterparty {ticket_id}",
                due_date=due_date,
                evidence_source_file_ids=[f"source-{ticket_id}"],
                reconciliation_status="pending",
                ticket_version=1,
                created_at=PAST,
                updated_at=PAST,
            )
        )
        if purpose_description is not None:
            connection.execute(
                approval_rule_hits.insert().values(
                    id=f"context-{ticket_id}",
                    company_id="company_demo",
                    ticket_id=ticket_id,
                    rule_code="workflow_context_snapshot",
                    hit_result="info",
                    reason=None,
                    snapshot_json={"purpose_description": purpose_description},
                    created_at=PAST,
                )
            )
        connection.execute(
            approval_action_logs.insert().values(
                id=f"submit-{ticket_id}",
                company_id="company_demo",
                ticket_id=ticket_id,
                node_code="submitted",
                approver_id=applicant_id,
                action="expense.submit",
                comment="submitted approval draft",
                acted_at=submitted_at,
            )
        )
    engine.dispose()


def test_finance_desktop_receives_only_current_visible_action_token(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finance_desktop_receives_only_current_visible_action_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-finance-current",
        job_id="job-finance-open",
        job_version=3,
        action_token="token-finance-current",
    )
    _insert_job(
        database_url,
        job_id="job-finance-open",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        job_version=3,
        current_job_item_id="item-finance-current",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-finance-current",
        job_id="job-finance-open",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
        summary="Current finance review",
    )
    _insert_notification(
        database_url,
        notification_id="notif-finance-v1",
        job_id="job-finance-open",
        recipient_id="user_finance_1",
        channel="desktop",
        summary="Old finance review",
        message_version=1,
    )
    _insert_notification(
        database_url,
        notification_id="notif-finance-v2",
        job_id="job-finance-open",
        recipient_id="user_finance_1",
        channel="desktop",
        summary="Current finance review",
        message_version=2,
    )
    _insert_notification(
        database_url,
        notification_id="notif-employee-v3",
        job_id="job-finance-open",
        recipient_id="user_employee_1",
        channel="team_bot",
        summary="Newer but not visible to finance desktop",
        required_actor_role="employee",
        message_version=3,
    )

    response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["job_id"] for item in payload["items"]] == ["job-finance-open"]
    item = payload["items"][0]
    assert item["item_id"] == "notif-finance-v2"
    assert item["message_version"] == 2
    assert item["action_state"] == "actionable"
    assert item["action_token"] == "token-finance-current"
    assert "notif-employee-v3" not in _json_text(payload)
    assert "token-old" not in _json_text(payload)

    finance_headers = _auth_headers(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
    )
    detail_by_job_response = inbox_client.get(
        "/tasks/inbox/job-finance-open?ref_type=job&surface=desktop",
        headers=finance_headers,
    )
    assert detail_by_job_response.status_code == 200
    detail_by_job = detail_by_job_response.json()
    assert detail_by_job["latest_notification_id"] == "notif-finance-v2"
    assert detail_by_job["display_summary"] == "Current finance review"
    assert "notif-employee-v3" not in _json_text(detail_by_job)

    hidden_notification_response = inbox_client.get(
        "/tasks/inbox/notif-employee-v3?ref_type=notification&surface=desktop",
        headers=finance_headers,
    )
    assert hidden_notification_response.status_code == 404


def test_task_inbox_excludes_action_required_approval_tickets_without_runtime_jobs(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批单待处理不再投影进 Pending，统一交给 Approvals 分支承接。"""

    database_url = _env_database_url(monkeypatch)
    _insert_approval_ticket(
        database_url,
        ticket_id="approval_pending_finance_1",
        current_node="finance_review",
        purpose_description="Team lunch reimbursement",
        status="pending_finance",
    )
    _insert_approval_ticket(
        database_url,
        ticket_id="approval_pending_owner_1",
        current_node="owner_review",
        status="pending_owner",
    )
    _insert_approval_ticket(
        database_url,
        ticket_id="approval_pending_department_head_1",
        current_node="department_review",
        status="pending_department_head",
        purpose_description="Team offsite approval",
    )
    _insert_approval_ticket(
        database_url,
        ticket_id="approval_draft_ignored_1",
        current_node="draft",
        status="draft",
    )

    finance_response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert finance_response.status_code == 200
    finance_payload = finance_response.json()
    assert finance_payload["items"] == []
    assert finance_payload["count"] == 0
    assert finance_payload["total"] == 0

    teams_owner_response = inbox_client.get(
        "/tasks/inbox?surface=teams",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="team_bot",
        ),
    )

    assert teams_owner_response.status_code == 200
    teams_owner_payload = teams_owner_response.json()
    assert teams_owner_payload["items"] == []
    assert teams_owner_payload["count"] == 0
    assert teams_owner_payload["total"] == 0

    owner_response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
    )

    assert owner_response.status_code == 200
    owner_payload = owner_response.json()
    assert owner_payload["items"] == []
    assert owner_payload["count"] == 0
    assert owner_payload["total"] == 0

    department_head_response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_department_head_1",
            role="department_head",
            channel="desktop",
        ),
    )

    assert department_head_response.status_code == 200
    department_head_payload = department_head_response.json()
    assert department_head_payload["items"] == []
    assert department_head_payload["count"] == 0
    assert department_head_payload["total"] == 0


def test_inbox_item_exposes_blocker_fields_from_open_work_item_and_check_result(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    守护 Main Chat -> Pending 契约需要的 blocker read model。
    若失败通常说明 work_item 已创建但 Inbox 没有暴露可渲染的阻断原因。
    """

    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-blocked-current",
        job_id="job-blocked-verifier",
        job_version=2,
        blocked_action_type=None,
        action_token="token-must-not-leak",
    )
    _insert_job(
        database_url,
        job_id="job-blocked-verifier",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        job_version=2,
        current_job_item_id="item-blocked-current",
        business_ref_type="source_file",
        business_ref_id="file-blocked-1",
        verification_status="FAIL",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-blocked-verifier",
        job_id="job-blocked-verifier",
        object_type="bank_statement_candidate",
        object_id="file-blocked-1",
        required_action_type=None,
        assignee_user_id="user_finance_1",
        assignee_role="finance",
        summary="Verifier blocked persistence",
        deeplink_url="/tasks/job-blocked-verifier",
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            job_check_results.insert().values(
                id="check-blocked-verifier",
                job_id="job-blocked-verifier",
                checker_name="verifier_agent:bank_statement",
                status="FAIL",
                reason_code="verifier_gate_blocked",
                summary="Verifier blocked persistence",
                details_json={
                    "source_file_id": "file-blocked-1",
                    "blocker_surface": "verifier",
                    "recommended_action": "contact_admin",
                    "reason_code": "verifier_gate_blocked",
                    "reason_message": "Verifier blocked persistence",
                    "business_result_generated": False,
                    "required_action_type": None,
                    "next_action": "open_task_detail",
                },
                checked_version=2,
                rule_version="test",
                checked_at=PAST,
                created_at=PAST,
            )
        )
    engine.dispose()

    response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    # 中文注释：默认 Pending 列表只代表“当前可推进待办”。
    # verifier 只读阻断仍可通过详情页审计回看，但不能出现在用户待办队列里。
    assert payload["items"] == []
    assert payload["count"] == 0
    assert payload["total"] == 0
    assert "token-must-not-leak" not in _json_text(payload)

    detail_response = inbox_client.get(
        "/tasks/inbox/job-blocked-verifier?ref_type=job&surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="sme_finance",
            channel="desktop",
        ),
    )
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["job_id"] == "job-blocked-verifier"
    assert detail["next_action"] == "open_task_detail"
    assert detail["action_state"] == "readonly"
    assert detail["action_token"] is None
    assert "token-must-not-leak" not in _json_text(detail)


def test_abnormal_filter_returns_required_failed_expired_and_warn_without_pass(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    守护 `/tasks/inbox?item_status=abnormal` 的跨状态投影口径。
    abnormal 视图用于刷新旧 token/过期待办后的最新状态，只能暴露异常任务，
    不能把 succeeded+PASS 或普通 running 混入，也不能泄漏终态残留 token。
    """
    database_url = _env_database_url(monkeypatch)
    abnormal_jobs = {
        "job-required-action": ("invoice_ocr", "requires_user_action", "WARN"),
        "job-failed-classification": ("classification", "failed", "FAIL"),
        "job-expired-bank": ("bank_statement_parse", "expired", "WARN"),
        "job-warn-reconciliation": ("reconciliation", "succeeded", "WARN"),
    }
    for job_id, (job_type, task_state, verification_status) in abnormal_jobs.items():
        _insert_current_item(
            database_url,
            item_id=f"{job_id}-item",
            job_id=job_id,
            task_state=task_state,
            action_token=f"token-{job_id}",
        )
        _insert_job(
            database_url,
            job_id=job_id,
            job_type=job_type,
            initiator_id="user_finance_1",
            required_actor_role="finance" if task_state == "requires_user_action" else None,
            required_actor_ref=(
                "user_finance_1" if task_state == "requires_user_action" else None
            ),
            task_state=task_state,
            verification_status=verification_status,
            current_job_item_id=f"{job_id}-item",
        )
        _insert_notification(
            database_url,
            notification_id=f"{job_id}-notification",
            job_id=job_id,
            recipient_id="user_finance_1",
            channel="desktop",
            job_type=job_type,
            task_state=task_state,
            event_type="requires_user_action"
            if task_state == "requires_user_action"
            else task_state,
            required_actor_role="finance" if task_state == "requires_user_action" else None,
            next_action="confirm_fields" if task_state == "requires_user_action" else None,
        )
        if task_state == "requires_user_action":
            _insert_work_item(
                database_url,
                work_item_id=f"{job_id}-work-item",
                job_id=job_id,
                assignee_user_id="user_finance_1",
                assignee_role="finance",
            )

    for job_id, (task_state, verification_status) in {
        "job-pass-terminal": ("succeeded", "PASS"),
        "job-running-normal": ("running", "pending"),
    }.items():
        _insert_job(
            database_url,
            job_id=job_id,
            job_type="invoice_ocr",
            initiator_id="user_finance_1",
            task_state=task_state,
            verification_status=verification_status,
        )
        _insert_notification(
            database_url,
            notification_id=f"{job_id}-notification",
            job_id=job_id,
            recipient_id="user_finance_1",
            channel="desktop",
            task_state=task_state,
            event_type=task_state,
            required_actor_role=None,
            next_action=None,
        )

    response = inbox_client.get(
        "/tasks/inbox?surface=desktop&item_status=abnormal",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    items = {item["job_id"]: item for item in response.json()["items"]}
    assert set(items) == set(abnormal_jobs)
    assert items["job-required-action"]["action_state"] == "actionable"
    assert items["job-required-action"]["action_token"] == "token-job-required-action"
    for terminal_job_id in {
        "job-failed-classification",
        "job-expired-bank",
        "job-warn-reconciliation",
    }:
        assert items[terminal_job_id]["action_token"] is None
    assert "token-job-failed-classification" not in _json_text(response.json())
    assert "job-pass-terminal" not in _json_text(response.json())
    assert "job-running-normal" not in _json_text(response.json())


def test_default_pending_list_excludes_expired_actions_even_with_open_work_item(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    Pending 默认列表只展示当前可提交的有效动作。
    已过期 token 即使还残留 open work_item，也只能通过详情/异常入口处理，不能占用待办队列。
    """

    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-actionable-current",
        job_id="job-actionable",
        action_token="token-actionable",
    )
    _insert_job(
        database_url,
        job_id="job-actionable",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-actionable-current",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-actionable",
        job_id="job-actionable",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
    )

    _insert_current_item(
        database_url,
        item_id="item-expired-current",
        job_id="job-expired-action",
        action_token="token-expired",
        action_expires_at=PAST,
    )
    _insert_job(
        database_url,
        job_id="job-expired-action",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-expired-current",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-expired-action",
        job_id="job-expired-action",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
    )

    response = inbox_client.get(
        "/tasks/inbox?surface=desktop&page=1&page_size=10",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["job_id"] for item in payload["items"]] == ["job-actionable"]
    assert payload["count"] == 1
    assert payload["total"] == 1
    assert "token-expired" not in _json_text(payload)


def test_inbox_list_returns_pagination_metadata_after_actionable_filter(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    Pending 默认列表先按最终 action_state 收敛为当前可处理待办，再返回分页切片。
    这里守护 `/tasks/inbox?page=&page_size=` 的响应分页元数据和排序切片。
    """

    database_url = _env_database_url(monkeypatch)
    ordered_job_ids = [f"job-page-{index:02d}" for index in range(1, 6)]

    for job_id in ordered_job_ids:
        current_item_id = f"{job_id}-item"
        _insert_current_item(
            database_url,
            item_id=current_item_id,
            job_id=job_id,
            action_token=f"token-{job_id}",
        )
        _insert_job(
            database_url,
            job_id=job_id,
            initiator_id="user_finance_1",
            required_actor_role="finance",
            required_actor_ref="user_finance_1",
            current_job_item_id=current_item_id,
        )
        _insert_work_item(
            database_url,
            work_item_id=f"{job_id}-work-item",
            job_id=job_id,
            assignee_user_id="user_finance_1",
            assignee_role="finance",
            summary=f"Summary for {job_id}",
        )
        _insert_notification(
            database_url,
            notification_id=f"{job_id}-notification",
            job_id=job_id,
            recipient_id="user_finance_1",
            channel="desktop",
            summary=f"Notification for {job_id}",
        )

    response = inbox_client.get(
        "/tasks/inbox?surface=desktop&page=2&page_size=2",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["page"] == 2
    assert payload["page_size"] == 2
    assert payload["count"] == 2
    assert payload["total"] == 5
    assert [item["job_id"] for item in payload["items"]] == ["job-page-03", "job-page-04"]


def test_inbox_list_batches_job_check_results_instead_of_querying_one_row_per_item(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    Pending 首屏会一次渲染多个任务；这里守护 checker 结果读取必须批量完成，
    不能随着列表 item 数量增长而退化成 `job_check_results` 的逐条 N+1 查询。
    """

    database_url = _env_database_url(monkeypatch)
    for index in range(1, 5):
        job_id = f"job-check-batch-{index}"
        item_id = f"{job_id}-item"
        _insert_current_item(
            database_url,
            item_id=item_id,
            job_id=job_id,
            action_token=f"token-{job_id}",
        )
        _insert_job(
            database_url,
            job_id=job_id,
            initiator_id="user_finance_1",
            required_actor_role="finance",
            required_actor_ref="user_finance_1",
            current_job_item_id=item_id,
            verification_status="FAIL",
        )
        _insert_work_item(
            database_url,
            work_item_id=f"{job_id}-work-item",
            job_id=job_id,
            assignee_user_id="user_finance_1",
            assignee_role="finance",
            summary=f"Verifier blocked {job_id}",
            required_action_type=None,
        )
        _insert_notification(
            database_url,
            notification_id=f"{job_id}-notification",
            job_id=job_id,
            recipient_id="user_finance_1",
            channel="desktop",
            summary=f"Verifier blocked {job_id}",
        )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        for index in range(1, 5):
            job_id = f"job-check-batch-{index}"
            connection.execute(
                job_check_results.insert().values(
                    id=f"check-{job_id}",
                    job_id=job_id,
                    checker_name="verifier_agent:invoice",
                    status="FAIL",
                    reason_code="verifier_gate_blocked",
                    summary=f"Verifier blocked {job_id}",
                    details_json={
                        "blocker_surface": "verifier",
                        "next_action": "open_task_detail",
                        "reason_code": "verifier_gate_blocked",
                        "reason_message": f"Verifier blocked {job_id}",
                    },
                    checked_version=1,
                    rule_version="test",
                    checked_at=PAST,
                    created_at=PAST,
                )
            )
    engine.dispose()

    runtime_engine = get_engine()
    observed_statements: list[str] = []

    def record_statement(
        _conn,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        observed_statements.append(str(statement))

    event.listen(runtime_engine, "before_cursor_execute", record_statement)
    try:
        response = inbox_client.get(
            "/tasks/inbox?surface=desktop&page=1&page_size=10",
            headers=_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )
    finally:
        event.remove(runtime_engine, "before_cursor_execute", record_statement)

    assert response.status_code == 200
    payload = response.json()
    assert [item["job_id"] for item in payload["items"]] == [
        "job-check-batch-1",
        "job-check-batch-2",
        "job-check-batch-3",
        "job-check-batch-4",
    ]
    assert all(item["blocker_surface"] == "verifier" for item in payload["items"])
    assert all(item["reason_code"] == "verifier_gate_blocked" for item in payload["items"])
    check_result_selects = [
        statement
        for statement in observed_statements
        if "FROM job_check_results" in statement or 'FROM "job_check_results"' in statement
    ]
    assert len(check_result_selects) == 1


def test_inbox_list_pushes_type_search_and_assignee_filters_into_the_backend_query(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    Pending 的筛选不能停留在前端本地裁剪。
    这里守护 job_type / assignee_scope / search 三类筛选都能由后端列表接口直接收口。
    """

    database_url = _env_database_url(monkeypatch)

    _insert_current_item(
        database_url,
        item_id="item-search-match",
        job_id="job-search-match",
        action_token="token-search-match",
    )
    _insert_job(
        database_url,
        job_id="job-search-match",
        job_type="invoice_ocr",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-search-match",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-search-match",
        job_id="job-search-match",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
        summary="Alpha invoice OCR review",
    )
    _insert_notification(
        database_url,
        notification_id="notif-search-match",
        job_id="job-search-match",
        recipient_id="user_finance_1",
        channel="desktop",
        job_type="invoice_ocr",
        summary="Alpha invoice OCR review",
    )

    _insert_current_item(
        database_url,
        item_id="item-search-noise",
        job_id="job-search-noise",
        action_token="token-search-noise",
    )
    _insert_job(
        database_url,
        job_id="job-search-noise",
        job_type="bank_statement_parse",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-search-noise",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-search-noise",
        job_id="job-search-noise",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
        summary="Bank statement reconciliation",
    )
    _insert_notification(
        database_url,
        notification_id="notif-search-noise",
        job_id="job-search-noise",
        recipient_id="user_finance_1",
        channel="desktop",
        job_type="bank_statement_parse",
        summary="Bank statement reconciliation",
    )

    _insert_current_item(
        database_url,
        item_id="item-role-queue",
        job_id="job-role-queue",
        action_token="token-role-queue",
    )
    _insert_job(
        database_url,
        job_id="job-role-queue",
        job_type="invoice_ocr",
        initiator_id="user_employee_2",
        required_actor_role="finance",
        required_actor_ref=None,
        current_job_item_id="item-role-queue",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-role-queue",
        job_id="job-role-queue",
        assignee_user_id=None,
        assignee_role="finance",
        summary="Queue-only review",
    )
    _insert_notification(
        database_url,
        notification_id="notif-role-queue",
        job_id="job-role-queue",
        recipient_id="user_finance_1",
        channel="desktop",
        job_type="invoice_ocr",
        summary="Queue-only review",
    )

    direct_response = inbox_client.get(
        "/tasks/inbox?surface=desktop&page=1&page_size=20&job_type=invoice_ocr"
        "&assignee_scope=assigned_to_me&search=Alpha",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    role_queue_response = inbox_client.get(
        "/tasks/inbox?surface=desktop&page=1&page_size=20&assignee_scope=role_queue",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert direct_response.status_code == 200
    assert [item["job_id"] for item in direct_response.json()["items"]] == ["job-search-match"]
    assert direct_response.json()["total"] == 1

    assert role_queue_response.status_code == 200
    assert [item["job_id"] for item in role_queue_response.json()["items"]] == ["job-role-queue"]
    assert role_queue_response.json()["total"] == 1


def test_employee_teams_sees_self_tasks_without_company_wide_employee_queue(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_teams_sees_self_tasks_without_company_wide_employee_queue
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-employee-current",
        job_id="job-employee-action",
        action_token="token-employee-current",
    )
    _insert_job(
        database_url,
        job_id="job-employee-action",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role="employee",
        required_actor_ref="user_employee_1",
        current_job_item_id="item-employee-current",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-employee-current",
        job_id="job-employee-action",
        assignee_user_id="user_employee_1",
        assignee_role="employee",
        deeplink_url="/teams/tasks/notif-employee-current",
    )
    _insert_notification(
        database_url,
        notification_id="notif-employee-current",
        job_id="job-employee-action",
        recipient_id="user_employee_1",
        channel="team_bot",
        required_actor_role="employee",
        deeplink_url="/teams/tasks/notif-employee-current",
    )

    _insert_current_item(
        database_url,
        item_id="item-employee-queue",
        job_id="job-employee-role-queue",
        action_token="token-role-queue",
    )
    _insert_job(
        database_url,
        job_id="job-employee-role-queue",
        source_channel="team_bot",
        initiator_id="user_employee_2",
        required_actor_role="employee",
        required_actor_ref=None,
        current_job_item_id="item-employee-queue",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-employee-role-queue",
        job_id="job-employee-role-queue",
        assignee_user_id=None,
        assignee_role="employee",
    )

    _insert_current_item(
        database_url,
        item_id="item-finance-handoff",
        job_id="job-finance-handoff",
        action_token="token-finance-handoff",
    )
    _insert_job(
        database_url,
        job_id="job-finance-handoff",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role="finance",
        required_actor_ref=None,
        current_job_item_id="item-finance-handoff",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-finance-handoff",
        job_id="job-finance-handoff",
        assignee_role="finance",
        deeplink_url="/app/artifacts/invoices/invoice-finance-handoff",
        summary="Finance desktop correction",
    )
    _insert_notification(
        database_url,
        notification_id="notif-finance-handoff",
        job_id="job-finance-handoff",
        recipient_id="user_employee_1",
        channel="team_bot",
        required_actor_role="finance",
        deeplink_url="/app/artifacts/invoices/invoice-finance-handoff",
        summary="Finance is handling this correction",
    )

    response = inbox_client.get(
        "/tasks/inbox?surface=teams",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 200
    items = {item["job_id"]: item for item in response.json()["items"]}
    # 中文注释：当前产品要求 Teams Tasks 与 Web Pending 使用同一套“有效待办”口径。
    # 因此 Teams 默认列表只保留当前登录人可继续推进的 actionable 项，
    # 不再把 tracking/readonly 项混进默认队列。
    assert set(items) == {"job-employee-action"}
    assert items["job-employee-action"]["action_state"] == "actionable"
    assert items["job-employee-action"]["action_token"] == "token-employee-current"
    assert "token-role-queue" not in _json_text(response.json())


def test_teams_list_excludes_terminal_tasks_from_default_queue(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_teams_list_keeps_terminal_tasks_visible_for_tracking
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_job(
        database_url,
        job_id="job-employee-completed",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role=None,
        required_actor_ref=None,
        task_state="succeeded",
        verification_status="PASS",
    )
    _insert_notification(
        database_url,
        notification_id="notif-employee-completed",
        job_id="job-employee-completed",
        recipient_id="user_employee_1",
        channel="team_bot",
        event_type="completed",
        task_state="succeeded",
        summary="Expense claim completed",
        required_actor_role=None,
        next_action=None,
        deeplink_url="/teams/tasks/notif-employee-completed",
    )

    response = inbox_client.get(
        "/tasks/inbox?surface=teams",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert response.status_code == 200
    items = {item["job_id"]: item for item in response.json()["items"]}
    assert "job-employee-completed" not in items


def test_detail_old_message_and_superseded_job_open_latest_without_token(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_detail_old_message_and_superseded_job_open_latest_without_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-stale-current",
        job_id="job-stale-message",
        job_version=2,
        action_token="token-current-stale-job",
    )
    _insert_job(
        database_url,
        job_id="job-stale-message",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        job_version=2,
        current_job_item_id="item-stale-current",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-stale-current",
        job_id="job-stale-message",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
    )
    _insert_notification(
        database_url,
        notification_id="notif-stale-v1",
        job_id="job-stale-message",
        recipient_id="user_finance_1",
        channel="desktop",
        summary="Old message",
        message_version=1,
    )
    _insert_notification(
        database_url,
        notification_id="notif-stale-v2",
        job_id="job-stale-message",
        recipient_id="user_finance_1",
        channel="desktop",
        summary="Current message",
        message_version=2,
    )

    stale_response = inbox_client.get(
        "/tasks/inbox/notif-stale-v1?ref_type=notification&message_version=1",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert stale_response.status_code == 200
    stale_item = stale_response.json()
    assert stale_item["requested_message_version"] == 1
    assert stale_item["is_latest_message"] is False
    assert stale_item["latest_notification_id"] == "notif-stale-v2"
    assert stale_item["action_state"] == "open_latest"
    assert stale_item["action_token"] is None
    assert "token-current-stale-job" not in _json_text(stale_item)

    _insert_current_item(
        database_url,
        item_id="item-superseded-old",
        job_id="job-superseded-old",
        action_token="token-superseded-old",
    )
    _insert_job(
        database_url,
        job_id="job-superseded-old",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role="employee",
        required_actor_ref="user_employee_1",
        task_state="expired",
        current_job_item_id="item-superseded-old",
        superseded_by_job_id="job-superseded-new",
    )
    _insert_notification(
        database_url,
        notification_id="notif-superseded-old",
        job_id="job-superseded-old",
        recipient_id="user_employee_1",
        channel="team_bot",
        required_actor_role="employee",
        deeplink_url="/teams/tasks/notif-superseded-old",
    )
    _insert_current_item(
        database_url,
        item_id="item-superseded-new",
        job_id="job-superseded-new",
        action_token="token-superseded-new",
    )
    _insert_job(
        database_url,
        job_id="job-superseded-new",
        source_channel="team_bot",
        initiator_id="user_employee_1",
        required_actor_role="employee",
        required_actor_ref="user_employee_1",
        current_job_item_id="item-superseded-new",
    )
    _insert_notification(
        database_url,
        notification_id="notif-superseded-new",
        job_id="job-superseded-new",
        recipient_id="user_employee_1",
        channel="team_bot",
        required_actor_role="employee",
        deeplink_url="/teams/tasks/notif-superseded-new",
    )

    superseded_response = inbox_client.get(
        "/tasks/inbox/notif-superseded-old?ref_type=notification",
        headers=_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    assert superseded_response.status_code == 200
    superseded_item = superseded_response.json()
    assert superseded_item["action_state"] == "open_latest"
    assert superseded_item["latest_job_id"] == "job-superseded-new"
    assert superseded_item["latest_notification_id"] == "notif-superseded-new"
    assert superseded_item["action_token"] is None
    assert "token-superseded-old" not in _json_text(superseded_item)


def test_cross_company_and_share_scope_do_not_leak_inbox(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_cross_company_and_share_scope_do_not_leak_inbox
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-other-company",
        job_id="job-other-company",
        action_token="token-other-company",
    )
    _insert_job(
        database_url,
        job_id="job-other-company",
        company_id="company_other",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        current_job_item_id="item-other-company",
    )
    _insert_notification(
        database_url,
        notification_id="notif-other-company",
        job_id="job-other-company",
        company_id="company_other",
        recipient_id="user_finance_1",
        channel="desktop",
    )

    cross_company_response = inbox_client.get(
        "/tasks/inbox/notif-other-company?ref_type=notification",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
            company_id="company_demo",
        ),
    )

    assert cross_company_response.status_code == 404
    assert "token-other-company" not in cross_company_response.text

    monkeypatch.setenv(
        "LOCAL_AUTH_SHARE_SCOPE_JSON",
        json.dumps(
            {
                "share_link_id": "share-1",
                "scope_code": "approval_context",
                "permissions": ["task.view_self"],
                "reviewer_email": "reviewer@example.com",
            }
        ),
    )
    share_response = inbox_client.get(
        "/tasks/inbox",
        headers=_auth_headers(
            actor_id="reviewer@example.com",
            role="finance",
            channel="share",
        ),
    )

    assert share_response.status_code == 403
    assert share_response.json()["detail"] == "share scoped session cannot access this route"


def test_terminal_or_closed_task_never_returns_residual_token(
    inbox_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_terminal_or_closed_task_never_returns_residual_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _env_database_url(monkeypatch)
    _insert_current_item(
        database_url,
        item_id="item-terminal",
        job_id="job-terminal",
        task_state="requires_user_action",
        action_token="token-terminal-leftover",
    )
    _insert_job(
        database_url,
        job_id="job-terminal",
        initiator_id="user_finance_1",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
        task_state="succeeded",
        verification_status="PASS",
        current_job_item_id="item-terminal",
    )
    _insert_work_item(
        database_url,
        work_item_id="wi-terminal-closed",
        job_id="job-terminal",
        assignee_user_id="user_finance_1",
        assignee_role="finance",
        closed_at=PAST,
    )
    _insert_notification(
        database_url,
        notification_id="notif-terminal",
        job_id="job-terminal",
        recipient_id="user_finance_1",
        channel="desktop",
        task_state="succeeded",
        event_type="completed",
        next_action=None,
        required_actor_role=None,
    )

    detail_response = inbox_client.get(
        "/tasks/inbox/notif-terminal?ref_type=notification",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    list_response = inbox_client.get(
        "/tasks/inbox?surface=desktop",
        headers=_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert detail_response.status_code == 200
    assert detail_response.json()["action_state"] == "readonly"
    assert detail_response.json()["action_token"] is None
    assert "token-terminal-leftover" not in _json_text(detail_response.json())
    assert list_response.status_code == 200
    assert list_response.json()["items"] == []
    assert "token-terminal-leftover" not in _json_text(list_response.json())
