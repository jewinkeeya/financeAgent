from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import Connection

from keeya_domain import BusinessState, RequiredActionType, ShellState
from migrations.schema import work_items

BlockerSurface = str
RecommendedAction = str


@dataclass(frozen=True, slots=True)
class BlockedJobWorkItemResult:
    work_item_id: str
    pending_link: str
    reason_code: str
    reason_message: str
    blocker_surface: BlockerSurface
    recommended_action: RecommendedAction


def create_from_blocked_job(
    connection: Connection,
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
    reason_code: str,
    reason_message: str,
    blocker_surface: BlockerSurface,
    recommended_action: RecommendedAction,
    required_action_type: RequiredActionType,
    assignee_role: str,
    assignee_user_id: str | None,
    deadline_at: datetime | None,
    now: datetime,
    business_state: BusinessState = BusinessState.PENDING_FINANCE_REVIEW,
) -> BlockedJobWorkItemResult:
    """为 worker 阻断分支创建或更新 durable Pending work_item。

    AI 编辑注释：这是本任务允许的唯一通用 blocked-job work_item 写入口。
    调用方必须已经处在 worker/infra 的阻断决策点，并把结构化 reason 传入；
    聊天、router、frontend 不允许调用它来补写业务真相。由于当前 schema 无
    metadata 列，结构化字段通过返回值和 job_check_results.details_json 继续
    传递，work_items 本身只保存现有可持久化列。
    """

    existing = connection.execute(
        select(work_items).where(work_items.c.job_id == job_id)
    ).mappings().one_or_none()
    work_item_id = str(existing["id"]) if existing is not None else str(uuid4())
    pending_link = f"/tasks/{job_id}"
    values = {
        "company_id": company_id,
        "job_id": job_id,
        "object_type": "source_file",
        "object_id": source_file_id,
        "shell_state": ShellState.INBOX.value,
        "business_state": business_state.value,
        "required_action_type": required_action_type.value,
        "assignee_user_id": assignee_user_id,
        "assignee_role": assignee_role,
        "summary": reason_message,
        "deeplink_url": pending_link,
        "deadline_at": deadline_at,
        "closed_at": None,
        "updated_at": now,
    }
    if existing is None:
        connection.execute(
            work_items.insert().values(id=work_item_id, created_at=now, **values)
        )
    else:
        connection.execute(
            update(work_items).where(work_items.c.id == work_item_id).values(**values)
        )
    return BlockedJobWorkItemResult(
        work_item_id=work_item_id,
        pending_link=pending_link,
        reason_code=reason_code,
        reason_message=reason_message,
        blocker_surface=blocker_surface,
        recommended_action=recommended_action,
    )
