"""审批详情读取的轻量聚合查询。

本模块专门服务 `GET /api/approvals/{ticket_id}` 首屏读取：先在同一条数据库
连接里拿到审批单、workflow 快照和动作日志，再用这份快照完成二次鉴权和详情组装。
这样可以避免路由层鉴权查一遍、应用层详情又查一遍的串行往返。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.approval import (
    _assert_can_view,
    _normalize_detail_evidence_context_for_review,
)
from keeya_api.application.approval_detail_actions import build_detail_action_context
from keeya_api.application.approval_evidence import resolve_detail_evidence_context
from keeya_api.application.approval_response_mapper import (
    nullable_str as _nullable_str,
)
from keeya_api.application.approval_response_mapper import (
    to_action_log_contract as _to_action_log_contract,
)
from keeya_api.application.approval_response_mapper import (
    to_approval_ticket_contract as _to_approval_ticket_contract,
)
from keeya_api.application.approval_response_mapper import (
    to_rule_hit_contract as _to_rule_hit_contract,
)
from keeya_api.application.approval_submission_intake import (
    refresh_approval_draft_ocr_context,
)
from keeya_api.application.approval_timeline_context import (
    build_timeline_actor_labels,
    resolve_timeline_user_labels,
)
from keeya_api.auth.actor_identity import (
    canonical_company_actor_id_map,
    expand_company_actor_ids,
)
from keeya_api.auth.policy import PolicyTarget, PolicyTargetType
from keeya_api.infra.approval_list_store import SOFT_DELETED_DRAFT_APPROVAL_STATUS
from keeya_api.infra.approval_workflow_store import (
    _WORKFLOW_CONTEXT_RULE_CODE,
    approval_ticket_row_to_payload,
    get_approval_ticket_row,
    list_approval_action_logs,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ApprovalTicketDetailResponseContract
from keeya_domain import AppRole
from migrations.schema import approval_rule_hits

_APPROVAL_DRAFT_STATUS = "draft"


@dataclass(frozen=True)
class _ApprovalDetailBase:
    """详情读取的基础快照，复用给鉴权和响应组装。"""

    action_logs: list[Mapping[str, object] | RowMapping]
    policy_target: PolicyTarget
    raw_action_logs: list[RowMapping]
    rule_hits: list[RowMapping]
    ticket: dict[str, object]
    workflow_context: dict[str, object]


def get_expense_approval_detail_for_route(
    *,
    auth_context: AuthContext,
    ticket_id: str,
    authorize: Callable[[PolicyTarget], AuthContext],
) -> ApprovalTicketDetailResponseContract:
    """为 HTTP 详情路由读取审批详情，并复用同一份快照完成二次鉴权。"""

    with get_engine().begin() as connection:
        base = _load_approval_detail_base(
            connection=connection,
            auth_context=auth_context,
            ticket_id=ticket_id,
        )
        if base is None:
            authorize(
                _build_unresolved_policy_target(
                    company_id=auth_context.company_id,
                    ticket_id=ticket_id,
                )
            )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )
        guarded_context = authorize(base.policy_target)
        if _nullable_str(base.ticket.get("status")) == SOFT_DELETED_DRAFT_APPROVAL_STATUS:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )
        if _nullable_str(base.ticket.get("status")) != _APPROVAL_DRAFT_STATUS:
            return _build_detail_response(
                connection=connection,
                auth_context=guarded_context,
                base=base,
            )

    # draft 详情需要先同步 OCR 最新快照；非 draft 不能为这个轮询逻辑多打一轮主表查询。
    refresh_approval_draft_ocr_context(auth_context=guarded_context, ticket_id=ticket_id)
    with get_engine().begin() as connection:
        refreshed_base = _load_approval_detail_base(
            connection=connection,
            auth_context=guarded_context,
            ticket_id=ticket_id,
        )
        if refreshed_base is None or (
            _nullable_str(refreshed_base.ticket.get("status"))
            == SOFT_DELETED_DRAFT_APPROVAL_STATUS
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="approval ticket not found",
            )
        return _build_detail_response(
            connection=connection,
            auth_context=guarded_context,
            base=refreshed_base,
        )


def _load_approval_detail_base(
    *,
    connection: Connection,
    auth_context: AuthContext,
    ticket_id: str,
) -> _ApprovalDetailBase | None:
    row = get_approval_ticket_row(
        connection,
        company_id=auth_context.company_id,
        ticket_id=ticket_id,
    )
    if row is None:
        return None
    ticket = approval_ticket_row_to_payload(row)
    rule_hits, workflow_context = _load_rule_hits_and_latest_workflow_context(
        connection=connection,
        company_id=auth_context.company_id,
        ticket_id=ticket_id,
    )
    if workflow_context:
        ticket.update(workflow_context)

    raw_action_logs = list(
        list_approval_action_logs(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
    )
    actor_id_map = canonical_company_actor_id_map(
        connection,
        company_id=auth_context.company_id,
        actor_ids=[
            ticket.get("applicant_id"),
            *[row.get("approver_id") for row in raw_action_logs],
        ],
    )
    applicant_id = _nullable_str(ticket.get("applicant_id"))
    if applicant_id is not None:
        ticket["applicant_id"] = actor_id_map.get(applicant_id, applicant_id)
    action_logs = _canonicalize_action_logs(
        action_logs=raw_action_logs,
        actor_id_map=actor_id_map,
    )
    return _ApprovalDetailBase(
        action_logs=action_logs,
        policy_target=_build_policy_target(
            connection=connection,
            row=row,
            ticket=ticket,
            raw_action_logs=raw_action_logs,
        ),
        raw_action_logs=raw_action_logs,
        rule_hits=rule_hits,
        ticket=ticket,
        workflow_context={str(key): value for key, value in workflow_context.items()},
    )


def _build_detail_response(
    *,
    connection: Connection,
    auth_context: AuthContext,
    base: _ApprovalDetailBase,
) -> ApprovalTicketDetailResponseContract:
    _assert_can_view(
        ticket=base.ticket,
        auth_context=auth_context,
        action_logs=base.action_logs,
    )
    workflow_context = dict(base.workflow_context)
    evidence_context = resolve_detail_evidence_context(
        connection=connection,
        auth_context=auth_context,
        ticket=base.ticket,
    )
    evidence_context = _normalize_detail_evidence_context_for_review(
        evidence_context=evidence_context,
        workflow_context=workflow_context,
    )
    workflow_context.update(evidence_context)
    workflow_context.update(
        build_detail_action_context(ticket=base.ticket, auth_context=auth_context)
    )

    timeline_user_ids = [
        user_id
        for user_id in (
            _nullable_str(base.ticket.get("applicant_id")),
            *[_nullable_str(log.get("approver_id")) for log in base.action_logs],
        )
        if user_id is not None
    ]
    timeline_user_labels = resolve_timeline_user_labels(
        connection,
        user_ids=timeline_user_ids,
    )
    applicant_label = _nullable_str(workflow_context.get("applicant_label")) or (
        timeline_user_labels.get(_nullable_str(base.ticket.get("applicant_id")) or "")
    )
    if applicant_label is not None:
        workflow_context.setdefault("applicant_label", applicant_label)
    timeline_actor_labels = build_timeline_actor_labels(
        ticket=base.ticket,
        action_logs=base.action_logs,
        applicant_label=applicant_label,
        user_labels_by_id=timeline_user_labels,
    )
    if timeline_actor_labels:
        workflow_context["timeline_actor_labels"] = timeline_actor_labels
    return ApprovalTicketDetailResponseContract(
        ticket=_to_approval_ticket_contract(base.ticket),
        action_logs=[_to_action_log_contract(row) for row in base.action_logs],
        rule_hits=[_to_rule_hit_contract(row) for row in base.rule_hits],
        workflow_context=workflow_context,
    )


def _load_rule_hits_and_latest_workflow_context(
    *,
    connection: Connection,
    company_id: str,
    ticket_id: str,
) -> tuple[list[RowMapping], dict[str, object]]:
    rows = list(
        connection.execute(
            approval_rule_hits.select()
            .where(
                approval_rule_hits.c.company_id == company_id,
                approval_rule_hits.c.ticket_id == ticket_id,
            )
            .order_by(
                approval_rule_hits.c.created_at.asc(),
                approval_rule_hits.c.id.asc(),
            )
        )
        .mappings()
        .all()
    )
    visible_rule_hits: list[RowMapping] = []
    latest_workflow_context: dict[str, object] = {}
    for row in rows:
        if _nullable_str(row.get("rule_code")) != _WORKFLOW_CONTEXT_RULE_CODE:
            visible_rule_hits.append(row)
            continue
        snapshot_json = row.get("snapshot_json")
        if isinstance(snapshot_json, Mapping):
            latest_workflow_context = {
                str(key): value for key, value in snapshot_json.items()
            }
    return visible_rule_hits, latest_workflow_context


def _canonicalize_action_logs(
    *,
    action_logs: Sequence[RowMapping],
    actor_id_map: Mapping[str, str],
) -> list[Mapping[str, object] | RowMapping]:
    normalized_logs: list[Mapping[str, object] | RowMapping] = []
    for row in action_logs:
        approver_id = _nullable_str(row.get("approver_id"))
        canonical_approver_id = actor_id_map.get(approver_id or "")
        if canonical_approver_id is None:
            normalized_logs.append(row)
            continue
        mutable_row = {str(key): value for key, value in row.items()}
        mutable_row["approver_id"] = canonical_approver_id
        normalized_logs.append(mutable_row)
    return normalized_logs


def _build_policy_target(
    *,
    connection: Connection,
    row: RowMapping,
    ticket: Mapping[str, object],
    raw_action_logs: Sequence[RowMapping],
) -> PolicyTarget:
    reviewer_ids = tuple(
        sorted(
            expand_company_actor_ids(
                connection,
                company_id=str(row["company_id"]),
                actor_ids=(
                    _nullable_str(log.get("approver_id")) for log in raw_action_logs
                ),
            )
        )
    )
    status_value = _nullable_str(ticket.get("status"))
    current_node = _nullable_str(ticket.get("current_node"))
    applicant_id = _nullable_str(ticket.get("applicant_id"))
    required_actor_id = applicant_id if status_value == "pending_supplemental" else None
    return PolicyTarget(
        object_type=PolicyTargetType.APPROVAL_TICKET,
        object_id=str(row["id"]),
        company_id=str(row["company_id"]),
        approval_ticket_id=str(row["id"]),
        approval_required_role=_approval_required_role(current_node=current_node),
        approval_required_actor_id=required_actor_id,
        applicant_id=applicant_id,
        approval_reviewer_ids=reviewer_ids,
        transaction_id=_nullable_str(ticket.get("matched_transaction_id")),
    )


def _build_unresolved_policy_target(*, company_id: str, ticket_id: str) -> PolicyTarget:
    return PolicyTarget(
        object_type=PolicyTargetType.APPROVAL_TICKET,
        object_id=ticket_id,
        company_id=company_id,
        resolved=False,
    )


def _approval_required_role(*, current_node: str | None) -> AppRole | None:
    if current_node == "owner_review":
        return AppRole.OWNER
    if current_node == "finance_review":
        return AppRole.FINANCE
    if current_node == "department_review":
        return AppRole.DEPARTMENT_HEAD
    return None
