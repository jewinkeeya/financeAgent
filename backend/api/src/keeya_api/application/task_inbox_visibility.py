from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, Channel, TaskState

RowData = Mapping[str, Any]
TERMINAL_JOB_STATES = {
    TaskState.SUCCEEDED.value,
    TaskState.FAILED.value,
    TaskState.CANCELLED.value,
    TaskState.EXPIRED.value,
}


class TaskInboxSurfaceMismatchError(ValueError):
    """表示请求 surface 与认证 channel 不兼容。"""


def viewer_ids(auth_context: AuthContext) -> set[str]:
    """返回当前请求可用于匹配任务责任人的用户标识集合。

    Teams session 的 `actor_id` 可能是 Teams 用户 ID，而
    `user_id` 是企业成员 ID；两者都纳入匹配，避免员工只能看见其中一种
    写入来源，同时不会扩展到其他用户。
    """

    ids = {auth_context.actor_id}
    if auth_context.user_id is not None:
        ids.add(auth_context.user_id)
    return ids


def normalize_task_role(raw_role: object) -> str | None:
    """把任务表中的角色写法归一成当前系统使用的 canonical role。"""

    if raw_role is None:
        return None
    value = str(raw_role)
    if value in {"owner", AppRole.OWNER.value}:
        return "owner"
    if value in {"finance", AppRole.FINANCE.value}:
        return "finance"
    if value in {"employee", AppRole.EMPLOYEE.value}:
        return "employee"
    if value in {"department_head", AppRole.DEPARTMENT_HEAD.value}:
        return "department_head"
    if value == AppRole.SYSTEM.value:
        return "system"
    return value


def auth_role_alias(auth_context: AuthContext) -> str:
    """把 AuthContext 的应用角色转换成 Inbox 权限判断的短角色。"""

    return normalize_task_role(auth_context.role.value) or auth_context.role.value


def resolve_surface(surface: str | None, auth_context: AuthContext) -> str:
    """解析调用端表面，默认跟随鉴权上下文 channel。"""

    expected_surface = "teams" if auth_context.channel is Channel.TEAM_BOT else "desktop"
    if surface is None:
        return expected_surface
    if surface in {"desktop", "teams"} and surface == expected_surface:
        return surface
    raise TaskInboxSurfaceMismatchError(
        f"surface={surface} is not compatible with channel={auth_context.channel.value}"
    )


def is_viewer_visible(
    *,
    auth_context: AuthContext,
    surface: str,
    job: RowData,
    notification: RowData | None,
    work_item: RowData | None,
    include_terminal: bool,
) -> bool:
    """判断当前 viewer 能否看见某个任务视图。

    可见性和可执行性严格分离。员工可以跟踪自己发起的财务
    handoff，但不能因此拿到 finance action token；employee 空角色队列
    也不会变成全公司员工列表。
    """

    if not include_terminal and str(job["task_state"]) in TERMINAL_JOB_STATES:
        return False

    ids = viewer_ids(auth_context)
    role = auth_role_alias(auth_context)
    required_ref = _string_or_none(job.get("required_actor_ref"))
    required_role = _job_or_work_required_role(
        job=job,
        work_item=work_item,
        notification=notification,
    )

    if str(job["initiator_id"]) in ids:
        return True
    if required_ref is not None and required_ref in ids:
        return True
    if notification is not None and _notification_matches_viewer(
        notification=notification,
        ids=ids,
        surface=surface,
    ):
        return True
    if work_item is not None and _work_item_matches_viewer(work_item=work_item, ids=ids):
        return True
    if required_role == role and role in {"finance", "owner", "department_head"}:
        return True
    return False


def viewer_can_receive_notification(
    *,
    auth_context: AuthContext,
    surface: str,
    job: RowData,
    notification: RowData,
    work_item: RowData | None,
) -> bool:
    """判断 notification 是否属于当前 viewer 的可见消息集合。"""

    # notification 的“可见消息”判断比任务可见性更窄，只认
    # recipient + channel。任务本身可因角色队列或发起人可见，但不能因此
    # 把发给其他人的更新版本当作当前 viewer 的 latest message。
    _ = job, work_item
    return _notification_matches_viewer(
        notification=notification,
        ids=viewer_ids(auth_context),
        surface=surface,
    )


def can_expose_action_token(
    *,
    auth_context: AuthContext,
    surface: str,
    job: RowData,
    current_item: RowData | None,
    work_item: RowData | None,
    notification: RowData | None,
    requested_is_latest: bool,
    now: datetime,
) -> bool:
    """判断当前响应是否可以暴露一次性 action token。

    这里集中执行 PRD 04 的 current action round 校验。任何旧
    message、终态 job、关闭 work item、过期 token、角色/端口不匹配都只能
    看到只读状态，不能从其他字段旁路拿到 token。
    """

    if not requested_is_latest:
        return False
    if str(job["task_state"]) != TaskState.REQUIRES_USER_ACTION.value:
        return False
    if job.get("superseded_by_job_id") is not None:
        return False
    if current_item is None or work_item is None:
        return False
    if work_item.get("closed_at") is not None:
        return False
    if str(current_item.get("id")) != str(job.get("current_job_item_id")):
        return False
    if str(current_item.get("job_id")) != str(job["id"]):
        return False
    if int(current_item.get("job_version", 0)) != int(job.get("job_version", 0)):
        return False
    if str(current_item.get("task_state")) != TaskState.REQUIRES_USER_ACTION.value:
        return False
    token = _string_or_none(current_item.get("action_token"))
    if token is None:
        return False
    expires_at = _datetime_or_none(current_item.get("action_expires_at"))
    if expires_at is None or expires_at <= now:
        return False

    blocked_action = _string_or_none(current_item.get("blocked_action_type"))
    expected_action = _expected_action(work_item=work_item, notification=notification)
    if blocked_action is None or (
        expected_action is not None and blocked_action != expected_action
    ):
        return False

    if not _actor_matches_action(
        auth_context=auth_context,
        job=job,
        work_item=work_item,
        action_type=blocked_action,
    ):
        return False
    return _surface_allows_action(
        auth_context=auth_context,
        surface=surface,
        job=job,
        action_type=blocked_action,
    )


def filter_deeplink(
    *,
    auth_context: AuthContext,
    surface: str,
    deeplink_url: str | None,
    target_role: str | None,
) -> str | None:
    """按端口规则过滤 deeplink。

    员工 Teams 只能看轻量任务或跟踪状态，不能通过 Inbox 获得
    desktop 深链继续复杂 OCR 修正；owner 是 Teams 到 desktop 的唯一例外。
    """

    if deeplink_url is None:
        return None
    if surface == "teams" and deeplink_url.startswith("/app/"):
        # Teams 到 desktop 深链的例外只属于当前认证身份就是 owner
        # 的 viewer；任务目标角色是 owner 不能让 employee 发起人或旁观者拿到
        # `/app/...` 链接，否则会绕过 Teams 轻量任务边界。
        _ = target_role
        if auth_context.role is AppRole.OWNER and auth_context.channel is Channel.TEAM_BOT:
            return deeplink_url
        return None
    return deeplink_url


def _notification_matches_viewer(*, notification: RowData, ids: set[str], surface: str) -> bool:
    channel = str(notification.get("channel"))
    if surface == "desktop" and channel != Channel.DESKTOP.value:
        return False
    if surface == "teams" and channel != Channel.TEAM_BOT.value:
        return False
    return str(notification.get("recipient_id")) in ids


def _work_item_matches_viewer(*, work_item: RowData, ids: set[str]) -> bool:
    assignee = _string_or_none(work_item.get("assignee_user_id"))
    return assignee is not None and assignee in ids


def _actor_matches_action(
    *,
    auth_context: AuthContext,
    job: RowData,
    work_item: RowData,
    action_type: str,
) -> bool:
    ids = viewer_ids(auth_context)
    role = auth_role_alias(auth_context)
    required_ref = _string_or_none(job.get("required_actor_ref")) or _string_or_none(
        work_item.get("assignee_user_id")
    )
    required_role = _job_or_work_required_role(job=job, work_item=work_item, notification=None)
    if required_role is None:
        return False
    role_matches = required_role == role or _finance_capability_matches_action(
        auth_context=auth_context,
        required_role=required_role,
        action_type=action_type,
    )
    if not role_matches:
        return False
    if required_ref is not None:
        return required_ref in ids

    if required_role == "employee":
        return False
    return True


def _surface_allows_action(
    *,
    auth_context: AuthContext,
    surface: str,
    job: RowData,
    action_type: str,
) -> bool:
    required_role = normalize_task_role(job.get("required_actor_role"))
    role = auth_role_alias(auth_context)
    if required_role == "employee":
        return (
            role in {"employee", "department_head"}
            and surface == "teams"
            and auth_context.channel is Channel.TEAM_BOT
        )
    if required_role == "finance":
        finance_capability = role == "finance" or _finance_capability_matches_action(
            auth_context=auth_context,
            required_role=required_role,
            action_type=action_type,
        )
        return (
            finance_capability
            and surface == "desktop"
            and auth_context.channel is Channel.DESKTOP
        )
    if required_role == "owner":
        return (
            role == "owner"
            and auth_context.role is AppRole.OWNER
            and (
                (surface == "desktop" and auth_context.channel is Channel.DESKTOP)
                or (surface == "teams" and auth_context.channel is Channel.TEAM_BOT)
            )
        )
    return surface == "desktop" and auth_context.channel is Channel.DESKTOP


def _finance_capability_matches_action(
    *,
    auth_context: AuthContext,
    required_role: str,
    action_type: str,
) -> bool:
    """判断非 finance 审计角色是否具备本次 OCR finance 动作能力。

    AI 编辑注释：permission package 移除后，任务收件箱里的 finance 特例也要
    直接复用正式角色和动作集合。这里仍只覆盖 `confirm_fields`，避免把 owner
    的管理身份泛化成全部 finance 队列动作；其余动作继续依赖精确角色匹配或
    后续专项规则。
    """

    if required_role != "finance" or action_type != "confirm_fields":
        return False
    return (
        auth_context.role in {AppRole.FINANCE, AppRole.OWNER}
        and "ocr.confirm" in set(auth_context.allowed_actions)
    )


def _job_or_work_required_role(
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


def _expected_action(*, work_item: RowData | None, notification: RowData | None) -> str | None:
    if notification is not None and notification.get("next_action") is not None:
        return str(notification["next_action"])
    if work_item is not None and work_item.get("required_action_type") is not None:
        return str(work_item["required_action_type"])
    return None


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


def _string_or_none(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    value = str(raw_value)
    return value if value else None
