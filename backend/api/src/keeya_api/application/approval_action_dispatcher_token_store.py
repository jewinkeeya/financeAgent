from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from keeya_api.application.approval_action_dispatcher_models import ReservedApprovalActionToken
from keeya_api.application.approval_action_dispatcher_telemetry import (
    insert_action_token_consumed_audit,
)
from keeya_api.application.approval_action_dispatcher_validator import datetime_value, string_value
from keeya_api.infra.database import get_engine
from keeya_domain import TaskState
from migrations.schema import job_items, jobs

APPROVAL_ACTION_RESERVATION_OWNER = "teams_approval_callback"


def reserve_approval_action_token(
    *,
    actor_user_id: str,
    company_id: str,
    payload: Mapping[str, object],
) -> ReservedApprovalActionToken | None:
    """在审批副作用前 CAS 预占 action token。

    中文说明：
    token 预占必须发生在调用审批服务之前，否则两个并发 callback 都可能先通过校验，
    再分别写入审批日志。这里把 job/item 临时切到 running 并清空 token；审批成功后
    finalize，审批服务失败时 restore，保证正式动作不会因为竞态重复推进。
    """

    _ = actor_user_id
    job_id = string_value(payload.get("job_id"))
    job_item_id = string_value(payload.get("job_item_id"))
    action_token = string_value(payload.get("action_token"))
    if not job_id or not job_item_id or not action_token:
        return None

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        current = (
            connection.execute(
                jobs.join(job_items, jobs.c.current_job_item_id == job_items.c.id)
                .select()
                .with_only_columns(
                    jobs.c.id.label("job_id"),
                    jobs.c.company_id,
                    jobs.c.job_type,
                    jobs.c.source_channel,
                    jobs.c.job_version.label("job_version"),
                    jobs.c.task_state.label("job_task_state"),
                    job_items.c.id.label("job_item_id"),
                    job_items.c.job_version.label("item_job_version"),
                    job_items.c.task_state.label("job_item_task_state"),
                    job_items.c.action_token,
                    job_items.c.action_expires_at,
                    job_items.c.resume_target,
                )
                .where(
                    jobs.c.company_id == company_id,
                    jobs.c.id == job_id,
                    job_items.c.id == job_item_id,
                    job_items.c.action_token == action_token,
                )
            )
            .mappings()
            .one_or_none()
        )
        if current is None:
            return None
        updated = connection.execute(
            job_items.update()
            .where(
                job_items.c.id == job_item_id,
                job_items.c.job_id == job_id,
                job_items.c.action_token == action_token,
                job_items.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            )
            .values(
                task_state=TaskState.RUNNING.value,
                action_token=None,
                action_expires_at=None,
                lease_owner=APPROVAL_ACTION_RESERVATION_OWNER,
                heartbeat_at=now,
                updated_at=now,
            )
        )
        if updated.rowcount != 1:
            return None
        connection.execute(
            jobs.update()
            .where(
                jobs.c.id == job_id,
                jobs.c.company_id == company_id,
                jobs.c.task_state == TaskState.REQUIRES_USER_ACTION.value,
            )
            .values(
                task_state=TaskState.RUNNING.value,
                updated_at=now,
            )
        )
        return ReservedApprovalActionToken(
            job_id=str(current["job_id"]),
            job_item_id=str(current["job_item_id"]),
            company_id=company_id,
            job_type=str(current["job_type"]),
            job_version=int(current["job_version"]),
            job_task_state=str(current["job_task_state"]),
            job_item_task_state=str(current["job_item_task_state"]),
            action_token=action_token,
            action_expires_at=datetime_value(current.get("action_expires_at")),
            resume_target=string_value(current.get("resume_target")),
        )


def restore_approval_action_token(reserved_token: ReservedApprovalActionToken) -> None:
    """审批服务失败时恢复被预占的 token，允许操作者修正后重试。"""

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            job_items.update()
            .where(
                job_items.c.id == reserved_token.job_item_id,
                job_items.c.job_id == reserved_token.job_id,
                job_items.c.task_state == TaskState.RUNNING.value,
                job_items.c.action_token.is_(None),
            )
            .values(
                task_state=reserved_token.job_item_task_state,
                action_token=reserved_token.action_token,
                action_expires_at=reserved_token.action_expires_at,
                resume_target=reserved_token.resume_target,
                lease_owner=None,
                heartbeat_at=None,
                updated_at=now,
            )
        )
        connection.execute(
            jobs.update()
            .where(
                jobs.c.id == reserved_token.job_id,
                jobs.c.company_id == reserved_token.company_id,
                jobs.c.task_state == TaskState.RUNNING.value,
            )
            .values(task_state=reserved_token.job_task_state, updated_at=now)
        )


def finalize_approval_action_token(
    reserved_token: ReservedApprovalActionToken,
    *,
    actor_user_id: str,
    payload: Mapping[str, object],
) -> None:
    """审批动作成功后把预占 token 终结为 consumed。"""

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            job_items.update()
            .where(
                job_items.c.id == reserved_token.job_item_id,
                job_items.c.job_id == reserved_token.job_id,
                job_items.c.task_state == TaskState.RUNNING.value,
                job_items.c.action_token.is_(None),
            )
            .values(
                task_state=TaskState.SUCCEEDED.value,
                action_token=None,
                action_expires_at=None,
                resume_target=None,
                lease_owner=None,
                heartbeat_at=None,
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            jobs.update()
            .where(
                jobs.c.id == reserved_token.job_id,
                jobs.c.company_id == reserved_token.company_id,
            )
            .values(
                task_state=TaskState.SUCCEEDED.value,
                required_actor_role=None,
                required_actor_ref=None,
                finished_at=now,
                updated_at=now,
            )
        )
        insert_action_token_consumed_audit(
            connection=connection,
            reserved_token=reserved_token,
            actor_user_id=actor_user_id,
            payload=payload,
            occurred_at=now,
        )


__all__ = [
    "finalize_approval_action_token",
    "reserve_approval_action_token",
    "restore_approval_action_token",
]
