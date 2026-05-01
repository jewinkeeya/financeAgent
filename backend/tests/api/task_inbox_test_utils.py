from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    companies,
    job_items,
    jobs,
    user_company_access,
    metadata,
    notifications,
    sessions,
    users,
    work_items,
)

FUTURE = datetime(2030, 4, 16, 12, 0, tzinfo=UTC)
PAST = datetime(2020, 4, 16, 12, 0, tzinfo=UTC)

_SESSION_IDS_BY_CONTEXT: dict[tuple[str, str, str], str] = {
    ("user_finance_1", "desktop", "company_demo"): "web:desktop:finance-session",
    ("user_department_head_1", "desktop", "company_demo"): "web:desktop:department-head-session",
    ("user_employee_1", "desktop", "company_demo"): "web:desktop:employee-session",
    ("user_employee_1", "team_bot", "company_demo"): "teams:team_bot:employee-session",
    ("user_owner_1", "desktop", "company_demo"): "web:desktop:owner-session",
    ("user_owner_1", "team_bot", "company_demo"): "teams:team_bot:owner-session",
    ("reviewer@example.com", "share", "company_demo"): "share:report:reviewer-session",
}


@pytest.fixture()
def inbox_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """创建隔离的 Inbox API TestClient。"""

    # 每个测试使用独立 SQLite 文件，并通过真实 FastAPI app 与
    # runtime engine resolver 访问数据库；这样既能覆盖鉴权/router/application
    # 集成，也不会让不同租户/用例之间共享任务状态。
    database_url = f"sqlite:///{tmp_path / 'task_inbox.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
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
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_department_head_1", "email": "department-head@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_employee_2", "email": "employee-2@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
            ],
        )
        # 中文注释：Task Inbox 测试必须走真实 session -> membership/share_scope 恢复链路。
        # 这里只给 company_demo 的企业成员种 membership，不给 company_other 补身份，
        # 这样 cross-company 用例仍然验证“已认证但不可见”，而不是被测试夹具越权放行。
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
                    "id": "access_department_head_1",
                    "company_id": "company_demo",
                    "user_id": "user_department_head_1",
                    "role": "department_head",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_employee_2",
                    "company_id": "company_demo",
                    "user_id": "user_employee_2",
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
        # 中文注释：不同 surface/channel 使用不同 session 行，确保 desktop/team_bot
        # 隔离和 share-scope deny 都由生产鉴权恢复出来。reviewer 没有 membership，
        # 只能通过持久化 `sessions.share_scope` 获得受限分享态，而不是读取旧 env fallback。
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
                    "id": "web:desktop:department-head-session",
                    "company_id": "company_demo",
                    "actor_id": "user_department_head_1",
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
                    "id": "teams:team_bot:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "teams:team_bot:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "share:report:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-1",
                        "scope_code": "approval_context",
                        "permissions": ["task.view_self"],
                        "resource_ids": [],
                        "reviewer_email": "reviewer@example.com",
                    },
                },
            ],
        )
    engine.dispose()

    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.delenv("LOCAL_AUTH_SHARE_SCOPE_JSON", raising=False)
    reset_engine_cache()
    client = TestClient(create_app())
    yield client
    reset_engine_cache()


def auth_headers(
    *,
    actor_id: str,
    role: str,
    channel: str,
    company_id: str = "company_demo",
) -> dict[str, str]:
    session_id = _SESSION_IDS_BY_CONTEXT.get((actor_id, channel, company_id))
    if session_id is None:
        raise AssertionError(
            "Task Inbox test requested an auth context without a persisted session: "
            f"actor_id={actor_id!r} channel={channel!r} company_id={company_id!r}"
        )
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }


def insert_job(
    database_url: str,
    *,
    job_id: str,
    company_id: str = "company_demo",
    job_type: str = "invoice_ocr",
    source_channel: str = "desktop",
    initiator_id: str = "user_finance_1",
    required_actor_role: str | None = None,
    required_actor_ref: str | None = None,
    business_ref_type: str = "source_file",
    business_ref_id: str = "file-1",
    task_state: str = "requires_user_action",
    verification_status: str = "WARN",
    job_version: int = 1,
    current_job_item_id: str | None = None,
    superseded_by_job_id: str | None = None,
) -> None:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=company_id,
                job_type=job_type,
                source_channel=source_channel,
                initiator_id=initiator_id,
                required_actor_role=required_actor_role,
                required_actor_ref=required_actor_ref,
                business_ref_type=business_ref_type,
                business_ref_id=business_ref_id,
                task_state=task_state,
                verification_status=verification_status,
                dedupe_key=f"{job_id}:dedupe",
                job_version=job_version,
                latest_message=f"{job_id} latest",
                current_job_item_id=current_job_item_id,
                superseded_by_job_id=superseded_by_job_id,
                created_at=PAST,
                updated_at=PAST,
            )
        )
    engine.dispose()


def insert_current_item(
    database_url: str,
    *,
    item_id: str,
    job_id: str,
    job_version: int = 1,
    item_key: str = "run_checker",
    task_state: str = "requires_user_action",
    blocked_action_type: str | None = "confirm_fields",
    action_token: str | None = "token-current",
    action_expires_at: datetime | None = FUTURE,
) -> None:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            job_items.insert().values(
                id=item_id,
                job_id=job_id,
                item_key=item_key,
                seq_no=1,
                task_state=task_state,
                job_version=job_version,
                blocked_action_type=blocked_action_type,
                action_token=action_token,
                action_expires_at=action_expires_at,
                created_at=PAST,
                updated_at=PAST,
            )
        )
    engine.dispose()


def insert_work_item(
    database_url: str,
    *,
    work_item_id: str,
    job_id: str,
    company_id: str = "company_demo",
    object_type: str = "invoice",
    object_id: str = "invoice-1",
    required_action_type: str | None = "confirm_fields",
    assignee_user_id: str | None = None,
    assignee_role: str | None = None,
    summary: str = "Review the task",
    deeplink_url: str | None = "/app/artifacts/invoices/invoice-1",
    deadline_at: datetime | None = FUTURE,
    closed_at: datetime | None = None,
) -> None:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            work_items.insert().values(
                id=work_item_id,
                company_id=company_id,
                job_id=job_id,
                object_type=object_type,
                object_id=object_id,
                shell_state="inbox",
                business_state="pending_finance_review",
                required_action_type=required_action_type,
                assignee_user_id=assignee_user_id,
                assignee_role=assignee_role,
                summary=summary,
                deeplink_url=deeplink_url,
                deadline_at=deadline_at,
                closed_at=closed_at,
                created_at=PAST,
                updated_at=PAST,
            )
        )
    engine.dispose()


def insert_notification(
    database_url: str,
    *,
    notification_id: str,
    job_id: str,
    company_id: str = "company_demo",
    recipient_id: str,
    channel: str,
    event_type: str = "requires_user_action",
    job_type: str = "invoice_ocr",
    task_state: str = "requires_user_action",
    object_type: str = "invoice",
    object_id: str = "invoice-1",
    summary: str = "Review the task",
    required_actor_role: str | None = "finance",
    next_action: str | None = "confirm_fields",
    deeplink_url: str | None = "/app/artifacts/invoices/invoice-1",
    deadline_at: datetime | None = FUTURE,
    message_version: int = 1,
) -> None:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            notifications.insert().values(
                id=notification_id,
                company_id=company_id,
                job_id=job_id,
                recipient_id=recipient_id,
                channel=channel,
                event_type=event_type,
                job_type=job_type,
                task_state=task_state,
                object_type=object_type,
                object_id=object_id,
                summary=summary,
                required_actor_role=required_actor_role,
                next_action=next_action,
                deeplink_url=deeplink_url,
                deadline_at=deadline_at,
                message_version=message_version,
                dedupe_key=f"{job_id}:{event_type}:{recipient_id}:{channel}:{message_version}",
                created_at=datetime(2020, 4, 16, 12, message_version, tzinfo=UTC),
            )
        )
    engine.dispose()


def env_database_url(monkeypatch: pytest.MonkeyPatch) -> str:
    # 测试沿用生产运行时的环境变量入口，而不是直接窥探 engine
    # cache；这样验证的是 API 真实解析路径。
    return os.environ["KEEYA_DATABASE_URL"]


def json_text(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True)
