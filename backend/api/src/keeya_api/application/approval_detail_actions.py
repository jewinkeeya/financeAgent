from __future__ import annotations

from collections.abc import Mapping

from keeya_api.application.approval_response_mapper import nullable_str
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole


def build_detail_action_context(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
) -> dict[str, object]:
    """为审批详情页补充后端判定的当前可操作动作。

    中文说明：
    Web、Desktop 与 Teams 详情只能消费后端返回的动作集合，不能根据本地按钮顺序、
    ticket 状态文本或角色自行推断。这里不暴露 raw action token；提交时仍由
    action token validator 和审批状态机做最终门禁。
    """

    available_actions: list[str] = []
    if _detail_can_decide(ticket=ticket, auth_context=auth_context, action="approval.approve"):
        available_actions.append("approval.approve")
    if _detail_can_decide(
        ticket=ticket,
        auth_context=auth_context,
        action="approval.request_more_info",
    ):
        available_actions.append("approval.request_more_info")
    if _detail_can_decide(ticket=ticket, auth_context=auth_context, action="approval.reject"):
        available_actions.append("approval.reject")
    if _detail_can_close(ticket=ticket, auth_context=auth_context):
        available_actions.append("approval.close")
    return {
        "available_actions": available_actions,
        "action_token_valid": bool(available_actions),
    }


def _detail_can_decide(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    action: str,
) -> bool:
    if not _has_allowed_action(auth_context=auth_context, action=action):
        return False
    current_node = nullable_str(ticket.get("current_node")) or ""
    ticket_status = nullable_str(ticket.get("status")) or ""
    if current_node == "owner_review":
        return (
            action != "approval.request_more_info"
            and ticket_status == "pending_owner"
            and auth_context.role is AppRole.OWNER
        )
    if current_node == "department_review":
        return (
            ticket_status == "pending_department_head"
            and auth_context.role is AppRole.DEPARTMENT_HEAD
        )
    if current_node == "finance_review":
        return ticket_status == "pending_finance" and auth_context.role is AppRole.FINANCE
    return False


def _detail_can_close(*, ticket: Mapping[str, object], auth_context: AuthContext) -> bool:
    if not (
        _has_allowed_action(auth_context=auth_context, action="approval.close")
        or _has_allowed_action(auth_context=auth_context, action="expense.supplement")
    ):
        return False
    ticket_status = nullable_str(ticket.get("status")) or ""
    if (
        ticket_status == "pending_supplemental"
        and nullable_str(ticket.get("current_node")) == "applicant_supplement"
    ):
        return nullable_str(ticket.get("applicant_id")) == auth_context.actor_id
    return False


def _has_allowed_action(*, auth_context: AuthContext, action: str) -> bool:
    allowed_actions = set(auth_context.allowed_actions)
    if action in allowed_actions:
        return True
    if action == "approval.request_more_info":
        return "approval.return" in allowed_actions
    return False
