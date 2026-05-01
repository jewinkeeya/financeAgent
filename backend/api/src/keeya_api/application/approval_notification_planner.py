"""审批节点邮件通知计划构造。

本模块只负责把“审批单已经流转到哪个人工节点”转换成邮件通知计划；
真正投递、失败重试和日志留痕仍由 `approval_mail_delivery` 负责。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import Connection

from keeya_contracts.shared import ApprovalNotificationPlanContract
from migrations.schema import user_company_access, users

_APPROVER_ROLE_BY_NODE = {
    "department_review": "department_head",
    "finance_review": "finance",
    "owner_review": "owner",
}
_EVENT_TYPE_BY_NODE = {
    "department_review": "approval.pending_department_head",
    "finance_review": "approval.pending_finance",
    "owner_review": "approval.pending_owner",
}
_STATUS_BY_NODE = {
    "department_review": "pending_department_head",
    "finance_review": "pending_finance",
    "owner_review": "pending_owner",
}


def build_approval_node_email_notifications(
    *,
    connection: Connection,
    company_id: str,
    ticket: Mapping[str, object],
    state_transition: Mapping[str, object] | None,
    handled_by: str,
    handled_at: datetime | None = None,
) -> list[ApprovalNotificationPlanContract]:
    """为新到达的审批人节点构造邮件通知计划。"""

    current_node = _string_or_none(ticket.get("current_node"))
    current_status = _string_or_none(ticket.get("status"))
    if current_node is None or current_status != _STATUS_BY_NODE.get(current_node):
        return []
    if not _is_new_approver_node(state_transition, current_node=current_node):
        return []

    approver_role = _APPROVER_ROLE_BY_NODE.get(current_node)
    event_type = _EVENT_TYPE_BY_NODE.get(current_node)
    if approver_role is None or event_type is None:
        return []

    # 同一个公司内同一审批角色可能有多人，例如多个 finance 或多个 owner。
    # 待审批节点通知必须发给这个角色下的全部有效成员；这和结果通知不同，结果通知
    # 只发给单据上的 applicant_id，因为一个审批单只有一个申请人。
    receiver_ids = _load_company_user_ids_by_role(
        connection=connection,
        company_id=company_id,
        role=approver_role,
    )
    if not receiver_ids:
        return []

    sent_at = _isoformat_z(handled_at or datetime.now(UTC))
    return [
        ApprovalNotificationPlanContract(
            notification_id=f"approval_node_notice:{uuid4()}",
            ticket_id=_string_or_none(ticket.get("ticket_id")) or "",
            event_type=event_type,
            channel="email",
            receiver=receiver_id,
            status="queued",
            retry_count=0,
            sent_at=sent_at,
            summary=_node_summary(ticket=ticket, current_node=current_node),
            ticket_type=_string_or_none(ticket.get("ticket_type")),
            amount_minor=_int_or_none(ticket.get("amount_minor")),
            currency=_string_or_none(ticket.get("currency")) or "EUR",
            current_status=current_status,
            handler_id=handled_by,
            handled_at=sent_at,
            next_action="review_approval_request",
            locale=_string_or_none(ticket.get("locale")),
        )
        for receiver_id in receiver_ids
    ]


def _is_new_approver_node(
    state_transition: Mapping[str, object] | None,
    *,
    current_node: str,
) -> bool:
    if state_transition is None:
        return False
    to_node = _string_or_none(state_transition.get("to_node"))
    from_node = _string_or_none(state_transition.get("from_node"))
    return to_node == current_node and from_node != current_node


def _load_company_user_ids_by_role(
    *,
    connection: Connection,
    company_id: str,
    role: str,
) -> list[str]:
    statement = (
        select(user_company_access.c.user_id)
        .join(users, users.c.id == user_company_access.c.user_id)
        .where(
            user_company_access.c.company_id == company_id,
            user_company_access.c.role == role,
            users.c.is_active.is_(True),
        )
        .order_by(user_company_access.c.user_id.asc())
    )
    rows = connection.execute(statement).mappings().all()
    return [
        user_id
        for row in rows
        if (user_id := _string_or_none(row.get("user_id"))) is not None
    ]


def _node_summary(*, ticket: Mapping[str, object], current_node: str) -> str:
    ticket_id = _string_or_none(ticket.get("ticket_id")) or "approval"
    label = {
        "department_review": "department head review",
        "finance_review": "finance review",
        "owner_review": "owner review",
    }.get(current_node, "approval review")
    return f"{ticket_id} is waiting for {label}."


def _string_or_none(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _isoformat_z(value: datetime) -> str:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
