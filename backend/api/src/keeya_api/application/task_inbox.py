from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import select, tuple_
from sqlalchemy.engine import Connection

from keeya_api.application.task_inbox_models import (
    TaskInboxActionState,
    TaskInboxBlockerSurface,
    TaskInboxItemContract,
    TaskInboxListResponseContract,
    TaskInboxRecommendedAction,
    TaskInboxSurface,
)
from keeya_api.application.task_inbox_ocr_projection import (
    build_task_inbox_ocr_candidate_from_record,
    load_task_inbox_ocr_records_by_job_source,
)
from keeya_api.application.task_inbox_visibility import (
    TERMINAL_JOB_STATES,
    auth_role_alias,
    can_expose_action_token,
    filter_deeplink,
    is_viewer_visible,
    normalize_task_role,
    resolve_surface,
    viewer_can_receive_notification,
    viewer_ids,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.task_inbox_store import (
    TaskInboxAssigneeScope,
    TaskInboxListPage,
    TaskInboxSnapshot,
    list_task_inbox_page,
    load_task_inbox_snapshot,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import TaskState
from migrations.schema import job_check_results

RowData = Mapping[str, Any]
RefType = Literal["notification", "job", "work_item"]
InboxItemStatusFilter = Literal["abnormal"]


class TaskInboxItemNotFoundError(LookupError):
    """表示请求的 Inbox item 不属于当前 company 或当前 viewer 不可见。"""


def list_task_inbox(
    *,
    auth_context: AuthContext,
    surface: str | None,
    item_status: InboxItemStatusFilter | None = None,
    page: int = 1,
    page_size: int | None = None,
    job_type: str | None = None,
    assignee_scope: TaskInboxAssigneeScope | None = None,
    search: str | None = None,
) -> TaskInboxListResponseContract:
    """返回当前 viewer 可见的 Task Inbox 列表。

    列表只暴露当前 open/actionable/trackable 任务；历史 notification
    只能通过详情接口按旧链接查看，避免 Pending/Teams 列表重新展示过期入口。
    """

    resolved_surface = resolve_surface(surface, auth_context)
    normalized_job_type = job_type.strip() or None if job_type is not None else None
    normalized_search = search.strip() or None if search is not None else None
    should_page_after_action_filter = item_status is None and page_size is not None
    with get_engine().begin() as connection:
        # 中文注释：`/tasks/inbox` 首屏会连续读取分页切片、snapshot、checker 和 OCR 投影。
        # 这里统一复用同一条连接，减少连接池借还与事务反复创建带来的固定耗时。
        # 审批单列表已由 `/api/approvals` 独立承接，不能再在 Task Inbox 中补造
        # approval_ticket 待办，否则 Pending 与 Approvals 两个分支会重复展示同一审批对象。
        list_page = _load_list_page(
            auth_context=auth_context,
            surface=resolved_surface,
            item_status=item_status,
            page=1 if should_page_after_action_filter else page,
            page_size=None if should_page_after_action_filter else page_size,
            job_type=normalized_job_type,
            assignee_scope=assignee_scope,
            search=normalized_search,
            connection=connection,
        )
        snapshot = load_task_inbox_snapshot(
            auth_context.company_id,
            job_ids=list_page.job_ids if list_page is not None else None,
            connection=connection,
        )
        visible_latest_notifications = _latest_visible_notifications(
            auth_context=auth_context,
            surface=resolved_surface,
            snapshot=snapshot,
        )
        # 中文注释：Pending 列表一次通常会渲染多个 item；若每条 item 都单独查询
        # `job_check_results`，会在首屏形成明显的 N+1 开销。
        # 这里先按当前页 job 批量预取 checker 结果，再把结构化详情复用给每条 read model。
        check_details_by_job_id = _load_latest_check_result_details_by_job_id(
            tuple(snapshot.jobs_by_id.values()),
            connection=connection,
        )
        ocr_records_by_job_source = _load_ocr_records_for_snapshot(
            company_id=auth_context.company_id,
            snapshot=snapshot,
            check_details_by_job_id=check_details_by_job_id,
            connection=connection,
        )
    now = datetime.now(UTC)
    items: list[TaskInboxItemContract] = []

    for job_id, job in snapshot.jobs_by_id.items():
        work_item = snapshot.open_work_items_by_job_id.get(job_id)
        notification = visible_latest_notifications.get(job_id)
        # AI 编辑注释：当前产品要求 Teams `/tasks` 与 Web `Pending` 共用同一套
        # “有效待办”口径。默认列表不再因为 surface=teams 就额外保留 terminal
        # 任务；终态、过期和旧入口仍然只通过 abnormal/detail 回看，避免 Teams
        # 和 Web 在同一账号下出现不同的默认队列定义。
        include_terminal = item_status == "abnormal"
        if not is_viewer_visible(
            auth_context=auth_context,
            surface=resolved_surface,
            job=job,
            notification=notification,
            work_item=work_item,
            include_terminal=include_terminal,
        ):
            continue
        if (
            item_status is None
            and resolved_surface == "desktop"
            and str(job["task_state"]) in TERMINAL_JOB_STATES
        ):
            continue
        item = _build_item(
            auth_context=auth_context,
            surface=resolved_surface,
            snapshot=snapshot,
            job=job,
            notification=notification,
            visible_latest_notification=notification,
            visible_latest_notifications_by_job_id=visible_latest_notifications,
            work_item=work_item,
            check_details_by_job_id=check_details_by_job_id,
            ocr_records_by_job_source=ocr_records_by_job_source,
            requested_message_version=_message_version(notification),
            requested_ref_type=None,
            now=now,
        )
        if item_status == "abnormal":
            # 中文说明：abnormal 过滤服务于 token 失效、WARN/FAIL 结果和终态异常刷新。
            # 它基于 job/check/action projection 判断，不读取 latest_message 文案，
            # 避免把通知文本误当业务真相。
            if _is_abnormal_inbox_item(item):
                items.append(item)
            continue
        # 中文注释：默认 Pending 列表的产品语义是“当前用户/角色可以推进的有效待办”。
        # `readonly`、`not_allowed`、`expired`、`open_latest` 仍允许通过详情或 abnormal
        # 入口回看，但不能进入当前待办队列，否则用户会把历史/异常/旁观状态误解成自己要处理的事项。
        if _should_include_default_inbox_item(
            surface=resolved_surface,
            item=item,
        ):
            items.append(item)

    items.sort(key=_sort_item)
    total = (
        len(items)
        if item_status is None
        else (list_page.total if list_page is not None else len(items))
    )
    if should_page_after_action_filter:
        assert page_size is not None
        start_index = (page - 1) * page_size
        items = items[start_index : start_index + page_size]
    return TaskInboxListResponseContract(
        items=items,
        count=len(items),
        total=total,
        page=page if page_size is not None else None,
        page_size=page_size if page_size is not None else None,
    )

def _is_abnormal_inbox_item(item: TaskInboxItemContract) -> bool:
    if item.job_state in {
        TaskState.REQUIRES_USER_ACTION.value,
        TaskState.FAILED.value,
        TaskState.EXPIRED.value,
    }:
        return True
    if item.job_state == TaskState.SUCCEEDED.value and item.verification_status in {
        "WARN",
        "FAIL",
    }:
        return True
    return item.action_state in {"expired", "open_latest"}


def _should_include_default_inbox_item(
    *,
    surface: str,
    item: TaskInboxItemContract,
) -> bool:
    """判断默认列表是否应保留该 Inbox 条目。

    中文说明：
    - 当前默认列表统一表示“当前登录人可以继续推进的有效待办”。
      `readonly`、`not_allowed`、`expired`、`open_latest` 与终态记录一律留给
      详情页或 abnormal 入口回看，避免 Web Pending 与 Teams Tasks 对同一账号
      呈现出两套不同的默认队列定义。
    """

    return item.action_state == "actionable"


def get_task_inbox_item(
    *,
    auth_context: AuthContext,
    item_id: str,
    surface: str | None,
    ref_type: RefType | None,
    message_version: int | None,
) -> TaskInboxItemContract:
    """按 notification/job/work_item 解析 Inbox 详情。

    旧卡片和旧 deeplink 可能只带 job_id 或 work_item_id；详情接口
    允许 fallback，但所有解析都在当前 company snapshot 内完成，解析失败统一
    返回 not found，避免泄漏跨租户对象是否存在。
    """

    resolved_surface = resolve_surface(surface, auth_context)
    with get_engine().begin() as connection:
        # 中文注释：详情页同样会连续读取 snapshot/checker/OCR；复用单连接可避免
        # 每个步骤单独开事务造成的额外 RTT。
        snapshot = load_task_inbox_snapshot(
            auth_context.company_id,
            connection=connection,
        )
        resolved = _resolve_item_reference(snapshot=snapshot, item_id=item_id, ref_type=ref_type)
        if resolved is None:
            raise TaskInboxItemNotFoundError(item_id)

        job, work_item, notification, resolved_ref_type = resolved
        if notification is not None and not viewer_can_receive_notification(
            auth_context=auth_context,
            surface=resolved_surface,
            job=job,
            notification=notification,
            work_item=work_item,
        ):
            raise TaskInboxItemNotFoundError(item_id)
        if message_version is not None:
            version_notification = _visible_notification_for_version(
                auth_context=auth_context,
                surface=resolved_surface,
                snapshot=snapshot,
                job_id=str(job["id"]),
                message_version=message_version,
            )
            if version_notification is not None:
                notification = version_notification

        if not is_viewer_visible(
            auth_context=auth_context,
            surface=resolved_surface,
            job=job,
            notification=notification,
            work_item=work_item,
            include_terminal=True,
        ):
            raise TaskInboxItemNotFoundError(item_id)

        requested_version = (
            message_version if message_version is not None else _message_version(notification)
        )
        visible_latest_notifications = _latest_visible_notifications(
            auth_context=auth_context,
            surface=resolved_surface,
            snapshot=snapshot,
        )
        visible_latest_notification = visible_latest_notifications.get(str(job["id"]))
        # 中文注释：详情页一次只会解析一个 job，因此这里仍然只批量预取这一个 job
        # 的 checker 结果，避免详情读取时又把整家公司所有 job 的 check_result
        # 一并扫进来。
        check_details_by_job_id = _load_latest_check_result_details_by_job_id(
            (job,),
            connection=connection,
        )
        ocr_records_by_job_source = _load_ocr_records_for_snapshot(
            company_id=auth_context.company_id,
            snapshot=snapshot,
            check_details_by_job_id=check_details_by_job_id,
            job_ids=(str(job["id"]),),
            connection=connection,
        )
    return _build_item(
        auth_context=auth_context,
        surface=resolved_surface,
        snapshot=snapshot,
        job=job,
        notification=notification,
        visible_latest_notification=visible_latest_notification,
        visible_latest_notifications_by_job_id=visible_latest_notifications,
        work_item=work_item,
        check_details_by_job_id=check_details_by_job_id,
        ocr_records_by_job_source=ocr_records_by_job_source,
        requested_message_version=requested_version,
        requested_ref_type=resolved_ref_type,
        now=datetime.now(UTC),
    )


def _latest_visible_notifications(
    *,
    auth_context: AuthContext,
    surface: str,
    snapshot: TaskInboxSnapshot,
) -> dict[str, RowData]:
    latest_by_job: dict[str, RowData] = {}
    for notification in snapshot.notifications:
        job = snapshot.jobs_by_id.get(str(notification["job_id"]))
        if job is None:
            continue
        work_item = snapshot.open_work_items_by_job_id.get(str(job["id"]))
        if not viewer_can_receive_notification(
            auth_context=auth_context,
            surface=surface,
            job=job,
            notification=notification,
            work_item=work_item,
        ):
            continue
        current = latest_by_job.get(str(notification["job_id"]))
        if current is None or (
            _notification_sort_key(notification) > _notification_sort_key(current)
        ):
            latest_by_job[str(notification["job_id"])] = notification
    return latest_by_job


def _visible_notification_for_version(
    *,
    auth_context: AuthContext,
    surface: str,
    snapshot: TaskInboxSnapshot,
    job_id: str,
    message_version: int,
) -> RowData | None:
    candidates = [
        notification
        for notification in snapshot.notifications
        if str(notification["job_id"]) == job_id
        and int(notification["message_version"]) == message_version
    ]
    for notification in candidates:
        job = snapshot.jobs_by_id[job_id]
        work_item = snapshot.open_work_items_by_job_id.get(job_id)
        if viewer_can_receive_notification(
            auth_context=auth_context,
            surface=surface,
            job=job,
            notification=notification,
            work_item=work_item,
        ):
            return notification
    return None


def _resolve_item_reference(
    *,
    snapshot: TaskInboxSnapshot,
    item_id: str,
    ref_type: RefType | None,
) -> tuple[RowData, RowData | None, RowData | None, RefType] | None:
    lookup_order: tuple[RefType, ...]
    if ref_type is not None:
        lookup_order = (ref_type,)
    else:
        lookup_order = ("notification", "job", "work_item")

    for candidate_type in lookup_order:
        if candidate_type == "notification":
            notification = snapshot.notifications_by_id.get(item_id)
            if notification is None:
                continue
            job = snapshot.jobs_by_id.get(str(notification["job_id"]))
            if job is None:
                continue
            return (
                job,
                snapshot.open_work_items_by_job_id.get(str(job["id"])),
                notification,
                "notification",
            )
        if candidate_type == "job":
            job = snapshot.jobs_by_id.get(item_id)
            if job is None:
                continue
            # job fallback 只用于定位同 company 的任务主体，不能顺手
            # 带出全局最新 notification；最新消息必须在 `_build_item` 中按当前
            # viewer/channel 重新筛选，避免角色可见任务泄漏其他收件人的消息版本。
            return (
                job,
                snapshot.open_work_items_by_job_id.get(item_id),
                None,
                "job",
            )
        work_item = snapshot.work_items_by_id.get(item_id)
        if work_item is None or work_item.get("job_id") is None:
            continue
        job = snapshot.jobs_by_id.get(str(work_item["job_id"]))
        if job is None:
            continue
        # work_item fallback 同样只解析任务和当前 open work item；
        # notification 字段保持为空，由后续可见性策略决定当前用户能看到哪条消息。
        return (
            job,
            work_item if work_item.get("closed_at") is None else None,
            None,
            "work_item",
        )
    return None


def _build_item(
    *,
    auth_context: AuthContext,
    surface: str,
    snapshot: TaskInboxSnapshot,
    job: RowData,
    notification: RowData | None,
    visible_latest_notification: RowData | None,
    visible_latest_notifications_by_job_id: Mapping[str, RowData],
    work_item: RowData | None,
    check_details_by_job_id: Mapping[str, Mapping[str, object]],
    ocr_records_by_job_source: Mapping[tuple[str, str], RowData],
    requested_message_version: int | None,
    requested_ref_type: RefType | None,
    now: datetime,
) -> TaskInboxItemContract:
    visible_latest = visible_latest_notification
    # latest_for_state 只允许使用当前 viewer 可见的最新消息，
    # 或当前请求本身已经通过收件人/channel 校验的 notification；不能回退到
    # company 内全局最新消息，否则会把其他角色/端口的 message_version 泄漏给前端。
    latest_for_state = visible_latest or notification
    latest_message_version = _message_version(latest_for_state)
    is_latest_message = (
        requested_message_version is None
        or latest_message_version is None
        or requested_message_version == latest_message_version
    )
    latest_job_id = str(job["id"])
    latest_deeplink_source = latest_for_state or notification
    stale_reason: str | None = None

    if job.get("superseded_by_job_id") is not None:
        latest_job_id = str(job["superseded_by_job_id"])
        stale_reason = "superseded"
        superseding_notification = visible_latest_notifications_by_job_id.get(latest_job_id)
        if superseding_notification is not None:
            latest_for_state = superseding_notification
            latest_deeplink_source = superseding_notification
            latest_message_version = _message_version(superseding_notification)
    elif not is_latest_message:
        stale_reason = "stale_message"

    target_role = _target_role(job=job, work_item=work_item, notification=notification)
    current_item = snapshot.current_items_by_job_id.get(str(job["id"]))
    token_allowed = can_expose_action_token(
        auth_context=auth_context,
        surface=surface,
        job=job,
        current_item=current_item,
        work_item=work_item,
        notification=latest_for_state or notification,
        requested_is_latest=is_latest_message and stale_reason is None,
        now=now,
    )
    check_details = dict(check_details_by_job_id.get(str(job["id"]), {}))
    blocker_projection = _blocker_projection(
        job=job,
        work_item=work_item,
        check_details=check_details,
    )
    action_state = _action_state(
        job=job,
        current_item=current_item,
        work_item=work_item,
        token_allowed=token_allowed,
        stale_reason=stale_reason,
        readonly_blocker=_is_tokenless_readonly_blocker(
            blocker_projection=blocker_projection,
            work_item=work_item,
        ),
        now=now,
    )
    action_token = str(current_item["action_token"]) if token_allowed and current_item else None
    action_expires_at = (
        current_item.get("action_expires_at") if token_allowed and current_item else None
    )
    deeplink = _first_string(
        work_item.get("deeplink_url") if work_item else None,
        notification.get("deeplink_url") if notification else None,
    )
    latest_deeplink = _first_string(
        latest_deeplink_source.get("deeplink_url") if latest_deeplink_source else None,
        deeplink,
    )
    filtered_deeplink = filter_deeplink(
        auth_context=auth_context,
        surface=surface,
        deeplink_url=deeplink,
        target_role=target_role,
    )
    filtered_latest_deeplink = filter_deeplink(
        auth_context=auth_context,
        surface=surface,
        deeplink_url=latest_deeplink,
        target_role=target_role,
    )
    source_file_id = blocker_projection["source_file_id"]
    ocr_candidate = build_task_inbox_ocr_candidate_from_record(
        job_type=str(job["job_type"]),
        record=(
            ocr_records_by_job_source.get((str(job["id"]), source_file_id))
            if source_file_id is not None
            else None
        ),
        check_details=check_details,
    )

    return TaskInboxItemContract(
        item_id=_item_id(job=job, notification=notification, work_item=work_item),
        item_ref_type=(
            requested_ref_type or ("notification" if notification is not None else "work_item")
        ),
        job_id=str(job["id"]),
        job_type=str(job["job_type"]),
        job_state=str(job["task_state"]),
        job_version=int(job["job_version"]),
        verification_status=str(job["verification_status"]),
        business_ref_type=str(job["business_ref_type"]),
        business_ref_id=str(job["business_ref_id"]),
        business_title=None,
        business_context=None,
        submitter_label=None,
        submitted_at=None,
        source_file_id=blocker_projection["source_file_id"],
        blocker_surface=cast(
            TaskInboxBlockerSurface | None,
            blocker_projection["blocker_surface"],
        ),
        recommended_action=cast(
            TaskInboxRecommendedAction | None,
            blocker_projection["recommended_action"],
        ),
        reason_code=blocker_projection["reason_code"],
        reason_message=blocker_projection["reason_message"],
        ocr_candidate=ocr_candidate,
        work_item_id=str(work_item["id"]) if work_item is not None else None,
        work_item_state=str(work_item["shell_state"]) if work_item is not None else None,
        latest_notification_id=(
            str(latest_for_state["id"]) if latest_for_state is not None else None
        ),
        message_version=_message_version(notification),
        requested_message_version=requested_message_version,
        is_latest_message=is_latest_message,
        message_status="current" if is_latest_message else "stale",
        required_actor_role=target_role,
        required_actor_ref=_first_string(job.get("required_actor_ref")),
        next_action=_first_string(
            latest_for_state.get("next_action") if latest_for_state else None,
            work_item.get("required_action_type") if work_item else None,
            blocker_projection["next_action"],
        ),
        action_round=_action_round(job=job, notification=latest_for_state),
        deeplink_url=filtered_deeplink,
        latest_deeplink_url=filtered_latest_deeplink,
        deadline_at=_first_datetime(
            work_item.get("deadline_at") if work_item else None,
            latest_for_state.get("deadline_at") if latest_for_state else None,
            job.get("deadline_at"),
        ),
        action_state=action_state,
        action_token=action_token,
        action_expires_at=action_expires_at,
        latest_job_id=latest_job_id,
        stale_reason=stale_reason,
        display_summary=_summary(
            job=job,
            notification=latest_for_state or notification,
            work_item=work_item,
        ),
        latest_message=_first_string(job.get("latest_message")),
    )


def _blocker_projection(
    *,
    job: RowData,
    work_item: RowData | None,
    check_details: Mapping[str, object],
) -> dict[str, str | None]:
    """从持久化任务事实派生 Pending 阻断字段。

    AI 编辑注释：`work_items` 当前没有 metadata 列，且本任务禁止 migration。
    因此 Inbox read model 只能从已有事实低敏派生字段：open work item 的对象引用、
    当前 job 的 business ref、当前版本 check_result.details_json 和 failure JSON。
    解析失败一律返回 null，不读取聊天文本，也不把 raw provider output 暴露给前端。
    """

    failure_details = _json_mapping(job.get("failure_reason"))
    return {
        "source_file_id": _first_string(
            _source_file_id_from_work_item(work_item),
            _source_file_id_from_job(job),
            check_details.get("source_file_id"),
            failure_details.get("source_file_id"),
        ),
        "blocker_surface": _allowed_value(
            _first_string(
                check_details.get("blocker_surface"),
                failure_details.get("blocker_surface"),
            ),
            {"verifier", "checker", "storage", "parser"},
        ),
        "recommended_action": _allowed_value(
            _normalized_recommended_action(
                _first_string(
                    check_details.get("recommended_action"),
                    failure_details.get("recommended_action"),
                )
            ),
            {"retry_after_fix", "mark_invalid", "contact_admin"},
        ),
        "reason_code": _first_string(
            check_details.get("reason_code"),
            failure_details.get("reason_code"),
        ),
        "reason_message": _first_string(
            check_details.get("reason_message"),
            check_details.get("summary"),
            failure_details.get("reason_message"),
            failure_details.get("summary"),
        ),
        "next_action": _allowed_value(
            _first_string(
                check_details.get("next_action"),
                failure_details.get("next_action"),
            ),
            {"open_task_detail"},
        ),
    }


def _load_ocr_records_for_snapshot(
    *,
    company_id: str,
    snapshot: TaskInboxSnapshot,
    check_details_by_job_id: Mapping[str, Mapping[str, object]],
    job_ids: Sequence[str] | None = None,
    connection: Connection | None = None,
) -> dict[tuple[str, str], RowData]:
    """批量预取当前 Inbox 投影需要的 OCR 记录。"""

    selected_job_ids = tuple(job_ids) if job_ids is not None else tuple(snapshot.jobs_by_id)
    job_source_pairs: list[tuple[str, str]] = []
    for job_id in selected_job_ids:
        job = snapshot.jobs_by_id.get(job_id)
        if job is None or str(job["job_type"]) != "invoice_ocr":
            continue
        work_item = snapshot.open_work_items_by_job_id.get(job_id)
        check_details = check_details_by_job_id.get(job_id, {})
        # AI 编辑注释：source_file_id 的推导口径必须和 `_build_item` 完全一致；
        # 这里复用 `_blocker_projection`，避免列表预取和单条渲染在 work_item /
        # job / checker details 的优先级上产生偏差。
        source_file_id = _blocker_projection(
            job=job,
            work_item=work_item,
            check_details=check_details,
        )["source_file_id"]
        if source_file_id is not None:
            job_source_pairs.append((job_id, source_file_id))
    return load_task_inbox_ocr_records_by_job_source(
        company_id=company_id,
        job_source_pairs=job_source_pairs,
        connection=connection,
    )


def _load_latest_check_result_details_by_job_id(
    jobs_to_load: Sequence[RowData],
    connection: Connection | None = None,
) -> dict[str, dict[str, object]]:
    version_pairs = tuple(
        (str(job["id"]), int(job["job_version"]))
        for job in jobs_to_load
    )
    if not version_pairs:
        return {}

    connection_scope = (
        nullcontext(connection)
        if connection is not None
        else get_engine().begin()
    )
    with connection_scope as active_connection:
        rows = (
            active_connection.execute(
                select(job_check_results)
                .where(
                    tuple_(
                        job_check_results.c.job_id,
                        job_check_results.c.checked_version,
                    ).in_(version_pairs)
                )
                .order_by(
                    job_check_results.c.job_id.asc(),
                    job_check_results.c.checked_version.asc(),
                    job_check_results.c.checked_at.desc(),
                    job_check_results.c.created_at.desc(),
                    job_check_results.c.id.desc(),
                )
            )
            .mappings()
            .all()
        )

    details_by_job_id: dict[str, dict[str, object]] = {}
    for row in rows:
        job_id = str(row["job_id"])
        if job_id in details_by_job_id:
            continue
        details = _mapping_or_empty(row.get("details_json"))
        details.setdefault("reason_code", row.get("reason_code"))
        details.setdefault("reason_message", row.get("summary"))
        details.setdefault("summary", row.get("summary"))
        details_by_job_id[job_id] = details
    return details_by_job_id


def _latest_check_result_details(job: RowData) -> dict[str, object]:
    # 中文注释：保留这个单 job 入口给历史调用方使用，但内部已经复用批量查询逻辑，
    # 避免后续有人再次把它放回列表循环里时悄悄引入 N+1 回归。
    return dict(_load_latest_check_result_details_by_job_id((job,)).get(str(job["id"]), {}))


def _source_file_id_from_work_item(work_item: RowData | None) -> str | None:
    if work_item is None:
        return None
    object_type = str(work_item.get("object_type") or "")
    if object_type in {"source_file", "bank_statement_candidate", "invoice_candidate"}:
        return _first_string(work_item.get("object_id"))
    return None


def _source_file_id_from_job(job: RowData) -> str | None:
    if str(job.get("business_ref_type") or "") == "source_file":
        return _first_string(job.get("business_ref_id"))
    return None


def _mapping_or_empty(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _string_list_values(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [str(item) for item in value if isinstance(item, str) and item]


def _json_mapping(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    if isinstance(parsed, Mapping):
        return {str(key): item for key, item in parsed.items()}
    return {}


def _allowed_value(value: str | None, allowed: set[str]) -> str | None:
    if value in allowed:
        return value
    return None


def _normalized_recommended_action(value: str | None) -> str | None:
    # AI 编辑注释：storage guard 旧实现可能把重新上传写成 reupload。
    # Inbox 合同只允许三种 recommended_action，这里在读取端做向后兼容归一化。
    if value == "reupload":
        return "retry_after_fix"
    return value


def _is_tokenless_readonly_blocker(
    *,
    blocker_projection: Mapping[str, str | None],
    work_item: RowData | None,
) -> bool:
    """判断 open work_item 是否是无 token 的 Verifier 只读阻断事项。"""

    # AI 编辑注释：requires_user_action 过去默认意味着可消费 action token；
    # Verifier/provider 不可用是例外，它需要出现在 Pending 中，但下一步只能打开详情
    # 或联系管理员，不能把旧 token 泄漏给前端，也不能展示“无权限执行”。
    if work_item is None or work_item.get("closed_at") is not None:
        return False
    if work_item.get("required_action_type") is not None:
        return False
    return (
        blocker_projection.get("blocker_surface") == "verifier"
        and blocker_projection.get("next_action") == "open_task_detail"
    )


def _action_state(
    *,
    job: RowData,
    current_item: RowData | None,
    work_item: RowData | None,
    token_allowed: bool,
    stale_reason: str | None,
    readonly_blocker: bool,
    now: datetime,
) -> TaskInboxActionState:
    if stale_reason is not None:
        return "open_latest"
    if str(job["task_state"]) == TaskState.EXPIRED.value:
        return "expired"
    if str(job["task_state"]) in TERMINAL_JOB_STATES:
        return "readonly"
    if current_item is not None and _is_expired(current_item.get("action_expires_at"), now):
        return "expired"
    if token_allowed:
        return "actionable"
    if readonly_blocker:
        return "readonly"
    if work_item is None or work_item.get("closed_at") is not None:
        return "readonly"
    return "not_allowed"


def _notification_sort_key(notification: RowData) -> tuple[int, str]:
    return (int(notification["message_version"]), str(notification.get("created_at") or ""))


def _sort_item(item: TaskInboxItemContract) -> tuple[str, str, int]:
    deadline = item.deadline_at.isoformat() if item.deadline_at else "9999"
    return (deadline, item.job_id, item.message_version or 0)


def _load_list_page(
    *,
    auth_context: AuthContext,
    surface: str,
    item_status: InboxItemStatusFilter | None,
    page: int,
    page_size: int | None,
    job_type: str | None,
    assignee_scope: TaskInboxAssigneeScope | None,
    search: str | None,
    connection: Connection | None = None,
) -> TaskInboxListPage | None:
    if item_status == "abnormal":
        return None
    if page_size is None and job_type is None and assignee_scope is None and search is None:
        return None
    # 中文注释：这里把“谁能看到哪条 Pending 列表记录”的第一轮判断前移到 store，
    # 只把当前页命中的 job 主键拉回 application，再继续复用既有 action token、
    # stale message 与 OCR 投影逻辑，避免为了提速而复制第二套状态机。
    role_alias = auth_role_alias(auth_context)
    role_values = tuple(
        dict.fromkeys(
            value
            for value in (
                role_alias,
                auth_context.role.value,
            )
            if value
        )
    )
    return list_task_inbox_page(
        company_id=auth_context.company_id,
        surface=cast(TaskInboxSurface, surface),
        viewer_ids=tuple(viewer_ids(auth_context)),
        viewer_role_alias=role_alias,
        viewer_role_values=role_values,
        page=page,
        page_size=page_size,
        job_type=job_type,
        assignee_scope=assignee_scope,
        search=search,
        connection=connection,
    )


def _message_version(notification: RowData | None) -> int | None:
    if notification is None:
        return None
    return int(notification["message_version"])


def _item_id(*, job: RowData, notification: RowData | None, work_item: RowData | None) -> str:
    if notification is not None:
        return str(notification["id"])
    if work_item is not None:
        return str(work_item["id"])
    return str(job["id"])


def _target_role(
    *,
    job: RowData,
    work_item: RowData | None,
    notification: RowData | None,
) -> str | None:
    return (
        normalize_task_role(job.get("required_actor_role"))
        or normalize_task_role(work_item.get("assignee_role") if work_item else None)
        or normalize_task_role(notification.get("required_actor_role") if notification else None)
    )


def _action_round(*, job: RowData, notification: RowData | None) -> str | None:
    version = _message_version(notification)
    if version is None:
        return None
    return f"{job['job_version']}:{version}"


def _summary(*, job: RowData, notification: RowData | None, work_item: RowData | None) -> str:
    return _first_string(
        notification.get("summary") if notification else None,
        work_item.get("summary") if work_item else None,
        job.get("latest_message"),
        str(job["job_type"]),
    ) or str(job["job_type"])


def _is_expired(raw_value: object, now: datetime) -> bool:
    value = _datetime_or_none(raw_value)
    return value is not None and value <= now


def _datetime_or_none(raw_value: object) -> datetime | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        if raw_value.tzinfo is None:
            return raw_value.replace(tzinfo=UTC)
        return raw_value.astimezone(UTC)
    parsed = datetime.fromisoformat(str(raw_value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _first_datetime(*values: object) -> datetime | None:
    for value in values:
        parsed = _datetime_or_none(value)
        if parsed is not None:
            return parsed
    return None


def _first_string(*values: object) -> str | None:
    for value in values:
        if value is None:
            continue
        text = str(value)
        if text:
            return text
    return None
