from __future__ import annotations

from contextlib import nullcontext
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import false, func, or_, select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from migrations.schema import job_items, jobs, notifications, work_items

RowData = dict[str, Any]
TaskInboxAssigneeScope = Literal["assigned_to_me", "role_queue"]
TERMINAL_JOB_STATES: tuple[str, ...] = ("succeeded", "failed", "cancelled", "expired")


@dataclass(frozen=True, slots=True)
class TaskInboxSnapshot:
    """一次 company-scoped Inbox 查询快照。

    store 层只按 company 取事实数据，不做权限判断、不拼装 action token。
    这样租户过滤和业务可见性分层清楚，后续 reviewer 可以单独检查查询是否越界。
    """

    jobs_by_id: dict[str, RowData]
    current_items_by_job_id: dict[str, RowData]
    open_work_items_by_job_id: dict[str, RowData]
    work_items_by_id: dict[str, RowData]
    notifications: list[RowData]
    notifications_by_id: dict[str, RowData]


@dataclass(frozen=True, slots=True)
class TaskInboxListPage:
    """分页查询返回的可见 job 主键切片。

    store 层在 SQL 内只决定“哪些 job 候选属于当前页”，真正的 action token、
    stale message 和详情投影仍回到 application 层统一拼装。
    """

    job_ids: list[str]
    total: int


def load_task_inbox_snapshot(
    company_id: str,
    *,
    job_ids: Sequence[str] | None = None,
    connection: Connection | None = None,
) -> TaskInboxSnapshot:
    """读取当前 company 的任务、当前阻塞项、open work item 和通知。

    所有查询都以 `company_id` 为第一过滤条件；`job_items`
    通过当前 company 的 `jobs.current_job_item_id` 反查，避免把其他租户的
    历史任务项带进后续 token 判断。
    """

    normalized_job_ids = [job_id for job_id in job_ids or [] if job_id]
    if job_ids is not None and not normalized_job_ids:
        return TaskInboxSnapshot(
            jobs_by_id={},
            current_items_by_job_id={},
            open_work_items_by_job_id={},
            work_items_by_id={},
            notifications=[],
            notifications_by_id={},
        )

    # 中文注释：列表接口会在同一次请求里连续读取 page/snapshot/checker/ocr。
    # 允许上层显式复用同一 connection，可减少连接池借还和事务反复创建带来的固定耗时。
    connection_scope = (
        nullcontext(connection)
        if connection is not None
        else get_engine().begin()
    )
    with connection_scope as active_connection:
        job_statement = select(jobs).where(jobs.c.company_id == company_id)
        if normalized_job_ids:
            job_statement = job_statement.where(jobs.c.id.in_(normalized_job_ids))
        job_rows = [
            _row_to_dict(row)
            for row in active_connection.execute(
                job_statement
            )
            .mappings()
            .all()
        ]
        jobs_by_id = {str(row["id"]): row for row in job_rows}

        current_item_ids = [
            str(row["current_job_item_id"])
            for row in job_rows
            if row.get("current_job_item_id") is not None
        ]
        current_item_rows: list[RowData] = []
        if current_item_ids:
            current_item_rows = [
                _row_to_dict(row)
                for row in active_connection.execute(
                    select(job_items).where(job_items.c.id.in_(current_item_ids))
                )
                .mappings()
                .all()
            ]
        current_items_by_job_id = {
            str(row["job_id"]): row
            for row in current_item_rows
            if str(row["job_id"]) in jobs_by_id
        }

        work_item_statement = select(work_items).where(work_items.c.company_id == company_id)
        if normalized_job_ids:
            work_item_statement = work_item_statement.where(
                work_items.c.job_id.in_(normalized_job_ids)
            )
        work_item_rows = [
            _row_to_dict(row)
            for row in active_connection.execute(
                work_item_statement
            )
            .mappings()
            .all()
        ]
        work_items_by_id = {str(row["id"]): row for row in work_item_rows}
        open_work_items_by_job_id = {
            str(row["job_id"]): row
            for row in work_item_rows
            if row.get("job_id") is not None and row.get("closed_at") is None
        }

        notification_statement = select(notifications).where(
            notifications.c.company_id == company_id
        )
        if normalized_job_ids:
            notification_statement = notification_statement.where(
                notifications.c.job_id.in_(normalized_job_ids)
            )
        notification_rows = [
            _row_to_dict(row)
            for row in active_connection.execute(
                notification_statement.order_by(
                    notifications.c.created_at.asc(),
                    notifications.c.message_version.asc(),
                )
            )
            .mappings()
            .all()
        ]
        notifications_by_id = {str(row["id"]): row for row in notification_rows}

    return TaskInboxSnapshot(
        jobs_by_id=jobs_by_id,
        current_items_by_job_id=current_items_by_job_id,
        open_work_items_by_job_id=open_work_items_by_job_id,
        work_items_by_id=work_items_by_id,
        notifications=notification_rows,
        notifications_by_id=notifications_by_id,
    )


def list_task_inbox_page(
    *,
    company_id: str,
    surface: Literal["desktop", "teams"],
    viewer_ids: Sequence[str],
    viewer_role_alias: str,
    viewer_role_values: Sequence[str],
    page: int,
    page_size: int | None,
    job_type: str | None,
    assignee_scope: TaskInboxAssigneeScope | None,
    search: str | None,
    connection: Connection | None = None,
) -> TaskInboxListPage:
    """用 SQL 先筛出当前 viewer 可见的 job 切片。

    AI 编辑注释：Pending 的性能瓶颈来自“先全量读出 jobs/work_items/notifications，
    再在 Python 里做筛选”。这里把 page/page_size、type、assignee、search
    以及最基本的可见性门槛前推到 SQL，仅把最终 read model 拼装留在上层。
    """

    normalized_viewer_ids = tuple(dict.fromkeys(str(viewer_id) for viewer_id in viewer_ids))
    if assignee_scope == "role_queue" and viewer_role_alias not in {
        "department_head",
        "finance",
        "owner",
    }:
        return TaskInboxListPage(job_ids=[], total=0)

    current_items = job_items.alias("current_items")
    open_work_items = _latest_open_work_items_subquery(company_id)
    visible_latest_notifications = _latest_visible_notifications_subquery(
        company_id=company_id,
        surface=surface,
        viewer_ids=normalized_viewer_ids,
    )
    from_clause = (
        jobs.outerjoin(current_items, jobs.c.current_job_item_id == current_items.c.id)
        .outerjoin(open_work_items, open_work_items.c.job_id == jobs.c.id)
        .outerjoin(visible_latest_notifications, visible_latest_notifications.c.job_id == jobs.c.id)
    )
    target_role = func.coalesce(
        jobs.c.required_actor_role,
        open_work_items.c.assignee_role,
        visible_latest_notifications.c.required_actor_role,
    )
    visible_condition = _build_visible_condition(
        viewer_ids=normalized_viewer_ids,
        viewer_role_alias=viewer_role_alias,
        viewer_role_values=viewer_role_values,
        target_role=target_role,
        open_work_items=open_work_items,
        visible_latest_notifications=visible_latest_notifications,
    )
    search_condition = _build_search_condition(
        search=search,
        open_work_items=open_work_items,
        target_role=target_role,
        visible_latest_notifications=visible_latest_notifications,
    )
    filtered_statement = (
        select(jobs.c.id.label("job_id"))
        .select_from(from_clause)
        .where(
            jobs.c.company_id == company_id,
            ~jobs.c.task_state.in_(TERMINAL_JOB_STATES),
            visible_condition,
            # 中文注释：列表页只展示当前仍可追踪的最新任务切片。
            # 已被 supersede 的旧 job 若没有 open work item 承接，就不应再占据分页空间。
            or_(jobs.c.superseded_by_job_id.is_(None), open_work_items.c.id.is_not(None)),
            # 中文注释：一次性动作 token 过期后，如果后台已经没有 open work item，
            # 这条记录在 Pending 中只会变成“不可处理的旧卡片”，应在 SQL 层先剔除，
            # 避免分页仍被这些无效行挤占。
            or_(
                open_work_items.c.id.is_not(None),
                current_items.c.action_expires_at.is_(None),
                current_items.c.action_expires_at > datetime.now(UTC),
            ),
        )
    )
    if job_type is not None:
        filtered_statement = filtered_statement.where(jobs.c.job_type == job_type)
    if assignee_scope == "assigned_to_me":
        filtered_statement = filtered_statement.where(
            or_(
                jobs.c.required_actor_ref.in_(normalized_viewer_ids),
                open_work_items.c.assignee_user_id.in_(normalized_viewer_ids),
            )
        )
    elif assignee_scope == "role_queue":
        filtered_statement = filtered_statement.where(
            target_role.in_(tuple(viewer_role_values)),
            jobs.c.required_actor_ref.is_(None),
            open_work_items.c.assignee_user_id.is_(None),
        )
    if search_condition is not None:
        filtered_statement = filtered_statement.where(search_condition)

    deadline_sort = func.coalesce(
        open_work_items.c.deadline_at,
        visible_latest_notifications.c.deadline_at,
        jobs.c.deadline_at,
    )
    count_statement = select(func.count()).select_from(filtered_statement.subquery())
    ordered_statement = filtered_statement.order_by(
        deadline_sort.is_(None),
        deadline_sort.asc(),
        jobs.c.id.asc(),
    )
    if page_size is not None:
        ordered_statement = ordered_statement.limit(page_size).offset((page - 1) * page_size)

    connection_scope = (
        nullcontext(connection)
        if connection is not None
        else get_engine().begin()
    )
    with connection_scope as active_connection:
        job_rows = active_connection.execute(ordered_statement).mappings().all()
        total = int(active_connection.execute(count_statement).scalar_one())

    return TaskInboxListPage(
        job_ids=[str(row["job_id"]) for row in job_rows],
        total=total,
    )


def _row_to_dict(row: RowMapping) -> RowData:
    return cast(RowData, dict(row))


def _latest_open_work_items_subquery(company_id: str):
    ranked_open_work_items = (
        select(
            work_items.c.id.label("id"),
            work_items.c.job_id.label("job_id"),
            work_items.c.assignee_user_id.label("assignee_user_id"),
            work_items.c.assignee_role.label("assignee_role"),
            work_items.c.summary.label("summary"),
            work_items.c.deadline_at.label("deadline_at"),
            work_items.c.object_id.label("object_id"),
            work_items.c.object_type.label("object_type"),
            func.row_number()
            .over(
                partition_by=work_items.c.job_id,
                order_by=(
                    work_items.c.updated_at.desc(),
                    work_items.c.created_at.desc(),
                    work_items.c.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(
            work_items.c.company_id == company_id,
            work_items.c.closed_at.is_(None),
        )
        .subquery("ranked_open_work_items")
    )
    return (
        select(
            ranked_open_work_items.c.id,
            ranked_open_work_items.c.job_id,
            ranked_open_work_items.c.assignee_user_id,
            ranked_open_work_items.c.assignee_role,
            ranked_open_work_items.c.summary,
            ranked_open_work_items.c.deadline_at,
            ranked_open_work_items.c.object_id,
            ranked_open_work_items.c.object_type,
        )
        .where(ranked_open_work_items.c.row_number == 1)
        .subquery("latest_open_work_items")
    )


def _latest_visible_notifications_subquery(
    *,
    company_id: str,
    surface: Literal["desktop", "teams"],
    viewer_ids: Sequence[str],
):
    channel = "desktop" if surface == "desktop" else "team_bot"
    ranked_visible_notifications = (
        select(
            notifications.c.id.label("id"),
            notifications.c.job_id.label("job_id"),
            notifications.c.summary.label("summary"),
            notifications.c.deadline_at.label("deadline_at"),
            notifications.c.required_actor_role.label("required_actor_role"),
            notifications.c.message_version.label("message_version"),
            notifications.c.created_at.label("created_at"),
            func.row_number()
            .over(
                partition_by=notifications.c.job_id,
                order_by=(
                    notifications.c.message_version.desc(),
                    notifications.c.created_at.desc(),
                    notifications.c.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(
            notifications.c.company_id == company_id,
            notifications.c.channel == channel,
            notifications.c.recipient_id.in_(tuple(viewer_ids)),
        )
        .subquery("ranked_visible_notifications")
    )
    return (
        select(
            ranked_visible_notifications.c.id,
            ranked_visible_notifications.c.job_id,
            ranked_visible_notifications.c.summary,
            ranked_visible_notifications.c.deadline_at,
            ranked_visible_notifications.c.required_actor_role,
            ranked_visible_notifications.c.message_version,
            ranked_visible_notifications.c.created_at,
        )
        .where(ranked_visible_notifications.c.row_number == 1)
        .subquery("latest_visible_notifications")
    )


def _build_visible_condition(
    *,
    viewer_ids: Sequence[str],
    viewer_role_alias: str,
    viewer_role_values: Sequence[str],
    target_role: Any,
    open_work_items: Any,
    visible_latest_notifications: Any,
):
    role_queue_visibility = false()
    if viewer_role_alias in {"department_head", "finance", "owner"}:
        role_queue_visibility = target_role.in_(tuple(viewer_role_values))
    return or_(
        jobs.c.initiator_id.in_(tuple(viewer_ids)),
        jobs.c.required_actor_ref.in_(tuple(viewer_ids)),
        visible_latest_notifications.c.id.is_not(None),
        open_work_items.c.assignee_user_id.in_(tuple(viewer_ids)),
        role_queue_visibility,
    )


def _build_search_condition(
    *,
    search: str | None,
    open_work_items: Any,
    target_role: Any,
    visible_latest_notifications: Any,
):
    normalized_search = (search or "").strip().lower()
    if not normalized_search:
        return None
    like_pattern = f"%{normalized_search}%"
    return or_(
        _casefold_like(jobs.c.id, like_pattern),
        _casefold_like(jobs.c.job_type, like_pattern),
        _casefold_like(jobs.c.business_ref_type, like_pattern),
        _casefold_like(jobs.c.business_ref_id, like_pattern),
        _casefold_like(jobs.c.latest_message, like_pattern),
        _casefold_like(target_role, like_pattern),
        _casefold_like(open_work_items.c.summary, like_pattern),
        _casefold_like(open_work_items.c.object_id, like_pattern),
        _casefold_like(visible_latest_notifications.c.summary, like_pattern),
    )


def _casefold_like(column: Any, like_pattern: str):
    return func.lower(func.coalesce(column, "")).like(like_pattern)
