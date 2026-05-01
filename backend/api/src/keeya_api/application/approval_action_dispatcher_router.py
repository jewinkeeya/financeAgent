from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from keeya_api.application.approval_action_dispatcher_validator import (
    invalid_payload,
    string_list,
    string_value,
)
from keeya_teams_bot.action_callback import TeamsActionHandlerResult

REQUEST_MORE_INFO_ACTIONS = frozenset({"approval.request_more_info", "approval.return"})
OWNER_ROLES = frozenset({"owner"})


@dataclass(frozen=True, slots=True)
class ApprovalActionRequest:
    """Teams approval payload 解析后的受控动作参数。"""

    action_type: str
    ticket_id: str
    comment: str | None
    missing_fields: list[str]


def parse_approval_action_request(
    payload: Mapping[str, object],
) -> ApprovalActionRequest | TeamsActionHandlerResult:
    """解析 approval action payload，字段错误在进入 token 校验前拦截。"""

    resolution_payload = payload.get("resolution_payload")
    if not isinstance(resolution_payload, Mapping):
        return invalid_payload(["resolution_payload"])
    action_type = string_value(payload.get("action_type"))
    ticket_id = string_value(
        resolution_payload.get("ticket_id") or resolution_payload.get("approval_ticket_id")
    )
    if not action_type:
        return invalid_payload(["action_type"])
    if not ticket_id:
        return invalid_payload(["resolution_payload.ticket_id"])
    missing_fields = string_list(resolution_payload.get("missing_fields"))
    if action_type == "approval.request_more_info" and not missing_fields:
        return invalid_payload(["resolution_payload.missing_fields"])
    return ApprovalActionRequest(
        action_type=action_type,
        ticket_id=ticket_id,
        comment=string_value(resolution_payload.get("comment")),
        missing_fields=missing_fields,
    )


def is_owner_request_more_info_forbidden(*, action_type: str, actor_role: str) -> bool:
    """PRD11 owner 节点只允许 approve/reject，不能走退回补件路径。"""

    return action_type in REQUEST_MORE_INFO_ACTIONS and actor_role.strip().lower() in OWNER_ROLES


__all__ = [
    "ApprovalActionRequest",
    "REQUEST_MORE_INFO_ACTIONS",
    "is_owner_request_more_info_forbidden",
    "parse_approval_action_request",
]
