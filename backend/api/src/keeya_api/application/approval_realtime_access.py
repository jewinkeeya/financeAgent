"""审批实时订阅的轻量授权。

WebSocket 订阅只决定“能不能收到某张审批单的事件”，不需要组装详情页的
规则命中、凭证证据、时间线展示名等完整数据。这里把授权查询压到最小：
先查审批单主表，只有非财务角色确实需要回看判断时才读取动作日志。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.approval_response_mapper import nullable_str as _nullable_str
from keeya_api.auth.actor_identity import (
    canonical_company_actor_id,
    expand_company_actor_ids,
    matches_any_auth_actor,
    matches_auth_actor,
)
from keeya_api.infra.approval_list_store import SOFT_DELETED_DRAFT_APPROVAL_STATUS
from keeya_api.infra.approval_workflow_store import (
    approval_ticket_row_to_payload,
    get_approval_ticket_row,
    list_approval_action_logs,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole


def assert_can_subscribe_approval_events(
    *,
    auth_context: AuthContext,
    ticket_id: str,
) -> None:
    """校验当前用户是否可以订阅审批单实时事件。"""

    with get_engine().begin() as connection:
        row = get_approval_ticket_row(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )

        ticket = approval_ticket_row_to_payload(row)
        if _nullable_str(ticket.get("status")) == SOFT_DELETED_DRAFT_APPROVAL_STATUS:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )

        # 财务和系统角色可查看当前公司内审批单；订阅授权到这里即可结束，
        # 不再读取 workflow snapshot、OCR 证据或动作日志，避免影响详情首屏。
        if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
            return

        if _matches_current_review_role(auth_context=auth_context, ticket=ticket):
            return

        applicant_id = _nullable_str(ticket.get("applicant_id"))
        if matches_auth_actor(auth_context, applicant_id):
            return

        canonical_applicant_id = (
            canonical_company_actor_id(
                connection,
                company_id=auth_context.company_id,
                actor_id=applicant_id,
            )
            if applicant_id is not None
            else None
        )
        if matches_auth_actor(auth_context, canonical_applicant_id):
            return

        # 历史审批人拥有只读回看权限；只有前面几类快速判断都未命中时，
        # 才读取动作日志并展开同一人的 Teams/Web 身份别名。
        action_logs = list_approval_action_logs(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        reviewer_ids = _expand_reviewer_ids(
            connection=connection,
            auth_context=auth_context,
            action_logs=action_logs,
        )
        if matches_any_auth_actor(auth_context, reviewer_ids):
            return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="approval ticket is not visible to current actor",
    )


def _matches_current_review_role(
    *,
    auth_context: AuthContext,
    ticket: Mapping[str, object],
) -> bool:
    current_node = _nullable_str(ticket.get("current_node"))
    return (
        (auth_context.role is AppRole.OWNER and current_node == "owner_review")
        or (
            auth_context.role is AppRole.DEPARTMENT_HEAD
            and current_node == "department_review"
        )
        or (auth_context.role is AppRole.FINANCE and current_node == "finance_review")
    )


def _expand_reviewer_ids(
    *,
    connection: Connection,
    auth_context: AuthContext,
    action_logs: Sequence[RowMapping],
) -> tuple[str, ...]:
    return expand_company_actor_ids(
        connection,
        company_id=auth_context.company_id,
        actor_ids=(_nullable_str(log.get("approver_id")) for log in action_logs),
    )
