from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

APPROVAL_ACTION_STATES = (
    "PENDING",
    "APPROVING",
    "APPROVED",
    "REJECTED",
    "ESCALATED",
    "EXPIRED",
    "WITHDRAWN",
)
APPROVAL_ACTION_EVENTS = (
    "approve",
    "reject",
    "delegate",
    "timeout",
    "withdraw",
    "system_override",
)
_APPROVAL_ACTION_TRANSITIONS: dict[tuple[str, str], str] = {
    ("PENDING", "approve"): "APPROVED",
    ("PENDING", "reject"): "REJECTED",
    ("PENDING", "delegate"): "ESCALATED",
    ("PENDING", "timeout"): "EXPIRED",
    ("PENDING", "withdraw"): "WITHDRAWN",
    ("PENDING", "system_override"): "APPROVING",
    ("APPROVING", "approve"): "APPROVED",
    ("APPROVING", "reject"): "REJECTED",
    ("APPROVING", "delegate"): "ESCALATED",
    ("APPROVING", "timeout"): "EXPIRED",
    ("APPROVING", "withdraw"): "WITHDRAWN",
    ("APPROVING", "system_override"): "APPROVING",
    ("APPROVED", "system_override"): "APPROVING",
    ("REJECTED", "system_override"): "APPROVING",
    ("ESCALATED", "approve"): "APPROVED",
    ("ESCALATED", "reject"): "REJECTED",
    ("ESCALATED", "timeout"): "EXPIRED",
    ("ESCALATED", "withdraw"): "WITHDRAWN",
    ("ESCALATED", "system_override"): "APPROVING",
    ("EXPIRED", "system_override"): "APPROVING",
    ("WITHDRAWN", "system_override"): "APPROVING",
}

_ALLOWED_TRANSITIONS: dict[tuple[str, str], str] = {
    ("pending", "start_review"): "under_review",
    ("under_review", "approve"): "approved",
    ("under_review", "reject"): "rejected",
    ("under_review", "request_more_info"): "needs_more_info",
    ("needs_more_info", "supplement_complete"): "pending",
}
_REQUIRED_MORE_INFO_ITEMS = frozenset({"receipt", "amount", "evidence"})


class InvalidApprovalTransition(ValueError):
    """本地 approval action 状态矩阵错误，携带稳定 reason_code 和 details。"""

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        details: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.details = details or {}


class ApprovalStateTransitionError(ValueError):
    """审批状态迁移错误，携带稳定 reason_code 供 Teams/API 映射。"""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class ApprovalStateTransitionResult:
    """审批状态迁移结果和审计载荷。

    中文说明：
    这个模块不替代 PRD11 现有七状态审批服务；它提供 Teams/action-token
    smoke 使用的五状态安全抽象，确保每次迁移都强制带上 reason_code、actor_id
    和 channel。调用方可把 audit 写入日志或验证文档，但不能把它当数据库 schema。
    """

    from_state: str
    to_state: str
    action: str
    audit: dict[str, str]


@dataclass(frozen=True, slots=True)
class ApprovalActionTransitionResult:
    """本地 approval action 矩阵迁移结果。

    中文说明：
    这组 7 x 6 矩阵只用于 action-token / Teams callback 的本地断言和验证文档。
    它不新增产品动作、不写入 domain enum，也不替代任务系统的过期/恢复语义。
    """

    from_state: str
    to_state: str
    event: str
    audit: dict[str, str]


def apply_approval_action_transition(
    *,
    current_state: str,
    event: str,
    actor_id: str,
    channel: str,
    reason_code: str,
) -> ApprovalActionTransitionResult:
    """执行本地 approval action lifecycle 矩阵断言。

    中文说明：
    dispatcher 可在业务服务调用前使用该函数断言 action event 是受控集合；
    这里返回的状态只作为本地校验/audit payload，不应被调用方当作持久审批状态。
    """

    from_state = _normalize_action_state(current_state)
    normalized_event = _normalize_action_event(event)
    normalized_actor_id = _normalize_required("actor_id", actor_id)
    normalized_channel = _normalize_required("channel", channel)
    normalized_reason_code = _normalize_required("reason_code", reason_code)

    to_state = _APPROVAL_ACTION_TRANSITIONS.get((from_state, normalized_event))
    if to_state is None:
        raise InvalidApprovalTransition(
            "approval_transition_not_allowed",
            f"transition {from_state}:{normalized_event} is not allowed",
            details={"from_state": from_state, "event": normalized_event},
        )

    return ApprovalActionTransitionResult(
        from_state=from_state,
        to_state=to_state,
        event=normalized_event,
        audit={
            "from": from_state,
            "to": to_state,
            "event": normalized_event,
            "reason_code": normalized_reason_code,
            "actor_id": normalized_actor_id,
            "channel": normalized_channel,
        },
    )


def apply_approval_transition(
    *,
    current_state: str,
    action: str,
    actor_id: str,
    channel: str,
    reason_code: str,
    missing_items: Sequence[str] | None = None,
) -> ApprovalStateTransitionResult:
    """执行五状态审批抽象迁移。

    中文说明：
    Teams callback 的真实写入仍由 `approval.py` 和 skill 状态机完成；这里
    只收束端到端 smoke 需要的状态语义和审计字段，避免测试或验证文档自行拼接
    不一致的 reason/actor/channel 结构。
    """

    from_state = _normalize_required("current_state", current_state)
    normalized_action = _normalize_required("action", action)
    normalized_actor_id = _normalize_required("actor_id", actor_id)
    normalized_channel = _normalize_required("channel", channel)
    normalized_reason_code = _normalize_required("reason_code", reason_code)

    if normalized_action == "request_more_info":
        _assert_more_info_items_complete(missing_items)

    to_state = _ALLOWED_TRANSITIONS.get((from_state, normalized_action))
    if to_state is None:
        raise ApprovalStateTransitionError(
            "approval_transition_not_allowed",
            f"transition {from_state}:{normalized_action} is not allowed",
        )

    return ApprovalStateTransitionResult(
        from_state=from_state,
        to_state=to_state,
        action=normalized_action,
        audit={
            "from": from_state,
            "to": to_state,
            "action": normalized_action,
            "reason_code": normalized_reason_code,
            "actor_id": normalized_actor_id,
            "channel": normalized_channel,
        },
    )


def _assert_more_info_items_complete(missing_items: Sequence[str] | None) -> None:
    normalized_items = {str(item).strip() for item in missing_items or () if str(item).strip()}
    if _REQUIRED_MORE_INFO_ITEMS.issubset(normalized_items):
        return
    raise ApprovalStateTransitionError(
        "approval_missing_items_incomplete",
        "request_more_info requires receipt, amount, and evidence items",
    )


def _normalize_required(field_name: str, value: str) -> str:
    normalized = value.strip()
    if normalized:
        return normalized
    raise ApprovalStateTransitionError(
        "approval_transition_field_missing",
        f"{field_name} is required",
    )


def _normalize_action_state(value: str) -> str:
    normalized = _normalize_required("current_state", value).upper()
    if normalized in APPROVAL_ACTION_STATES:
        return normalized
    raise InvalidApprovalTransition(
        "approval_state_unknown",
        f"approval action state {normalized} is not supported",
        details={"from_state": normalized},
    )


def _normalize_action_event(value: str) -> str:
    normalized = _normalize_required("event", value).lower()
    if normalized in APPROVAL_ACTION_EVENTS:
        return normalized
    raise InvalidApprovalTransition(
        "approval_event_unknown",
        f"approval action event {normalized} is not supported",
        details={"event": normalized},
    )
