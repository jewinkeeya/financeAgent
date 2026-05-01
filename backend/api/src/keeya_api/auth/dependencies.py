"""FastAPI 鉴权依赖与二次授权守卫。

本模块负责把底层 `AuthContextError` 适配为 HTTPException，并提供在
handler 级别做二次权限校验的依赖工厂。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from typing import Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.auth.actor_identity import (
    canonical_company_actor_id,
    expand_company_actor_ids,
)
from keeya_api.auth.policy import (
    PolicyDeny,
    PolicyTarget,
    PolicyTargetType,
    evaluate_secondary_policy,
    normalize_role,
)
from keeya_api.auth.repository import insert_audit_log
from keeya_api.auth.service import AuthContextError, resolve_request_auth_context
from keeya_api.infra.approval_workflow_store import (
    approval_ticket_row_to_payload,
    get_approval_ticket_row,
    get_latest_workflow_context_snapshot,
    list_approval_action_logs,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.posting_allocation_store import list_approval_tickets_for_transaction
from keeya_api.utils.posting import resolve_posting_target
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, LlmViewScope, MaskingPolicy
from migrations.schema import (
    accounting_events,
    jobs,
    journal_entries,
    transactions,
)

ShareMode = Literal["deny", "allow", "require"]
logger = logging.getLogger(__name__)


class _LogPayloadBox:
    """包装日志载荷，保证结构化 payload 的字符串化行为稳定。"""

    def __init__(self, payload: Mapping[str, object]) -> None:
        """保存原始日志载荷，供 logging 延迟格式化时读取。"""

        self._payload = payload

    def __getitem__(self, key: str) -> object:
        """按键返回原始日志载荷中的字段值。"""

        return self._payload[key]

    def __str__(self) -> str:
        """把日志载荷转换为稳定字符串，便于结构化日志输出。"""

        return str(self._payload)


def get_auth_context(request: Request) -> AuthContext:
    """恢复请求鉴权上下文，并把领域错误转换为 HTTP 错误。

    Args:
        request: 当前 FastAPI 请求对象。

    Returns:
        已完成鉴权恢复与策略收口的 `AuthContext`。

    Raises:
        HTTPException: 当请求缺少合法身份信息或 session 不可用时抛出。
    """

    try:
        return resolve_request_auth_context(request)
    except AuthContextError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


AUTH_CONTEXT_DEPENDENCY = Depends(get_auth_context)


def auth_guard(
    *,
    required_actions: Iterable[str] = (),
    allowed_llm_scopes: Iterable[LlmViewScope] = (),
    allowed_masking_policies: Iterable[MaskingPolicy] = (),
    share_mode: ShareMode = "allow",
) -> Callable[[AuthContext], AuthContext]:
    """构建路由级鉴权依赖。

    Args:
        required_actions: 调用该路由必须具备的 action 集合。
        allowed_llm_scopes: 允许通过的 LLM 明细可见范围。
        allowed_masking_policies: 允许通过的数据脱敏策略。
        share_mode: 分享态会话的准入策略。

    Returns:
        一个可直接挂到 FastAPI 路由上的依赖函数；校验通过时原样返回 auth context。
    """

    # 这里做的是二次校验：业务 handler 即使被调用，也必须再次检查
    # allowed_actions / llm_view_scope / masking_policy / share_scope。
    required_actions_tuple = tuple(required_actions)
    allowed_llm_scopes_tuple = tuple(allowed_llm_scopes)
    allowed_masking_policies_tuple = tuple(allowed_masking_policies)

    def dependency(auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY) -> AuthContext:
        """针对已恢复的鉴权上下文校验当前路由的访问约束。"""

        if share_mode == "deny" and auth_context.share_scope is not None:
            raise HTTPException(
                status_code=403,
                detail="share scoped session cannot access this route",
            )
        if share_mode == "require" and auth_context.share_scope is None:
            raise HTTPException(status_code=403, detail="share scope is required")
        if required_actions_tuple and not any(
            action in auth_context.allowed_actions for action in required_actions_tuple
        ):
            raise HTTPException(status_code=403, detail="required action is not allowed")
        if allowed_llm_scopes_tuple and auth_context.llm_view_scope not in allowed_llm_scopes_tuple:
            raise HTTPException(status_code=403, detail="llm view scope is not allowed")
        if (
            allowed_masking_policies_tuple
            and auth_context.masking_policy not in allowed_masking_policies_tuple
        ):
            raise HTTPException(status_code=403, detail="masking policy is not allowed")
        return auth_context

    return dependency


def authorize_secondary_access(
    *,
    request: Request,
    auth_context: AuthContext,
    intent: str,
    required_actions: Iterable[str] = (),
    target: PolicyTarget | None = None,
) -> AuthContext:
    """对需要目标对象解析的路由应用 canonical 二次鉴权守卫。"""

    required_actions_tuple = tuple(required_actions)
    try:
        if target is None:
            return _authorize_base_route_access(
                auth_context=auth_context,
                required_actions=required_actions_tuple,
            )
        return evaluate_secondary_policy(
            auth_context=auth_context,
            target=target,
            intent=intent,
            required_actions=required_actions_tuple,
        )
    except PolicyDeny as exc:
        _emit_policy_deny(
            request=request,
            auth_context=auth_context,
            target=target,
            deny=exc,
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def resolve_approval_policy_target(*, company_id: str, ticket_id: str) -> PolicyTarget:
    """解析审批单据对应的二次鉴权目标。"""

    with get_engine().begin() as connection:
        target = _resolve_approval_target_in_connection(
            connection=connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
    if target is None:
        return _build_unresolved_target(
            object_type=PolicyTargetType.APPROVAL_TICKET,
            object_id=ticket_id,
            company_id=company_id,
        )
    return target


def resolve_posting_link_policy_target(*, company_id: str, ticket_id: str) -> PolicyTarget:
    """解析 posting link 读取场景对应的审批目标。"""

    return resolve_approval_policy_target(company_id=company_id, ticket_id=ticket_id)


def resolve_journal_entry_policy_target(*, company_id: str, entry_id: str) -> PolicyTarget:
    """解析总账分录对应的二次鉴权目标。"""

    with get_engine().begin() as connection:
        entry_row = (
            connection.execute(
                select(journal_entries).where(
                    journal_entries.c.company_id == company_id,
                    journal_entries.c.id == entry_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if entry_row is None:
            return _build_unresolved_target(
                object_type=PolicyTargetType.JOURNAL_ENTRY,
                object_id=entry_id,
                company_id=company_id,
            )
        event_row = (
            connection.execute(
                select(accounting_events).where(
                    accounting_events.c.event_id == entry_row["source_event_id"]
                )
            )
            .mappings()
            .one_or_none()
        )
        if event_row is None:
            return PolicyTarget(
                object_type=PolicyTargetType.JOURNAL_ENTRY,
                object_id=entry_id,
                company_id=company_id,
                resolved=False,
            )
        payload = event_row.get("payload_json")
        if not isinstance(payload, Mapping):
            return PolicyTarget(
                object_type=PolicyTargetType.JOURNAL_ENTRY,
                object_id=entry_id,
                company_id=company_id,
                resolved=False,
            )
        ticket_id = _nullable_str(payload.get("ticket_id"))
        if ticket_id is None:
            return PolicyTarget(
                object_type=PolicyTargetType.JOURNAL_ENTRY,
                object_id=entry_id,
                company_id=company_id,
                resolved=False,
            )
        approval_target = _resolve_approval_target_in_connection(
            connection=connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if approval_target is None:
            return PolicyTarget(
                object_type=PolicyTargetType.JOURNAL_ENTRY,
                object_id=entry_id,
                company_id=company_id,
                resolved=False,
            )
        return PolicyTarget(
            object_type=PolicyTargetType.JOURNAL_ENTRY,
            object_id=entry_id,
            company_id=company_id,
            approval_ticket_id=approval_target.approval_ticket_id,
            approval_required_role=approval_target.approval_required_role,
            approval_required_actor_id=approval_target.approval_required_actor_id,
            applicant_id=approval_target.applicant_id,
        )


def resolve_transaction_policy_target(
    *,
    company_id: str,
    transaction_id: str,
) -> PolicyTarget:
    """解析单笔交易对应的二次鉴权目标。"""

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(transactions).where(
                    transactions.c.company_id == company_id,
                    transactions.c.id == transaction_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return _build_unresolved_target(
                object_type=PolicyTargetType.TRANSACTION,
                object_id=transaction_id,
                company_id=company_id,
            )
        approval_target: PolicyTarget | None = None
        approval_rows = list_approval_tickets_for_transaction(
            connection,
            company_id=company_id,
            transaction_id=transaction_id,
        )
        if len(approval_rows) == 1:
            approval_row = approval_rows[0]
            approval_target = _build_approval_target_from_row(
                connection=connection,
                row=approval_row,
            )
        # AI 编辑注释：一笔交易可能清多张审批单，二次鉴权不能再用 one_or_none
        # 强行把 transaction 解析成单一 approval 上下文。多审批单时保留 transaction
        # 目标本身，由 policy 按交易写权限处理；share/reviewer 这类依赖单审批上下文的
        # 路径仍会因为缺少 approval_ticket_id 被拒绝，避免误放权。
        return PolicyTarget(
            object_type=PolicyTargetType.TRANSACTION,
            object_id=transaction_id,
            company_id=company_id,
            approval_ticket_id=approval_target.approval_ticket_id if approval_target else None,
            approval_required_role=approval_target.approval_required_role
            if approval_target
            else None,
            approval_required_actor_id=(
                approval_target.approval_required_actor_id if approval_target else None
            ),
            applicant_id=approval_target.applicant_id if approval_target else None,
        transaction_id=transaction_id,
    )


def resolve_transaction_collection_policy_target(*, company_id: str) -> PolicyTarget:
    """构造整家公司交易集合的二次鉴权目标。"""

    return PolicyTarget(
        object_type=PolicyTargetType.TRANSACTION_COLLECTION,
        object_id=company_id,
        company_id=company_id,
    )


def resolve_classification_run_policy_target(*, company_id: str) -> PolicyTarget:
    """解析批量分类写操作对应的交易集合目标。"""

    # 批量分类操作面对的是“公司内一组交易”的集合语义。
    # 这里显式复用 `TRANSACTION_COLLECTION` target，让 owner 的写权限拒绝、
    # share deny 日志和 company mismatch 证据都和已有交易集合读取链路保持一致。
    return resolve_transaction_collection_policy_target(company_id=company_id)


def resolve_dashboard_summary_policy_target(*, company_id: str) -> PolicyTarget:
    """构造 dashboard 汇总视图的二次鉴权目标。"""

    return PolicyTarget(
        object_type=PolicyTargetType.DASHBOARD_SUMMARY,
        object_id=company_id,
        company_id=company_id,
    )


def resolve_ocr_job_policy_target(*, company_id: str, job_id: str) -> PolicyTarget:
    """解析 OCR 任务对应的二次鉴权目标。"""

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(jobs).where(
                    jobs.c.company_id == company_id,
                    jobs.c.id == job_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return _build_unresolved_target(
                object_type=PolicyTargetType.OCR_JOB,
                object_id=job_id,
                company_id=company_id,
            )
        required_role = _nullable_str(row.get("required_actor_role"))
        normalized_required_role = (
            normalize_role(required_role) if required_role is not None else None
        )
        return PolicyTarget(
            object_type=PolicyTargetType.OCR_JOB,
            object_id=job_id,
            company_id=company_id,
            required_actor_role=normalized_required_role,
            required_actor_id=_nullable_str(row.get("required_actor_ref")),
            initiator_actor_id=_nullable_str(row.get("initiator_id")),
        )


def resolve_reconciliation_match_policy_target(
    *,
    company_id: str,
    approval_ticket_id: str | None,
    transaction_id: str | None,
) -> PolicyTarget:
    """按审批单或交易优先级解析对账写操作的二次鉴权目标。"""

    if approval_ticket_id is not None:
        return resolve_approval_policy_target(
            company_id=company_id,
            ticket_id=approval_ticket_id,
        )
    if transaction_id is not None:
        return resolve_transaction_policy_target(
            company_id=company_id,
            transaction_id=transaction_id,
        )
    return resolve_transaction_collection_policy_target(company_id=company_id)


def resolve_posting_write_policy_target(
    *,
    company_id: str,
    approval_ticket_id: str | None,
    transaction_id: str | None,
) -> PolicyTarget:
    """按 posting 规则解析写操作目标，并复用统一的二次鉴权入口。"""

    # posting 写入口必须和业务层使用同一套目标解析顺序：
    # 1. request 本身负责保证“恰好一个 target”
    # 2. auth 层按 approval -> transaction 的 canonical 语义解析对象
    # 3. 解析不到实体时返回 unresolved target，交给 secondary guard 统一产出 403
    try:
        target_kind, target_id = resolve_posting_target(
            approval_ticket_id=approval_ticket_id,
            transaction_id=transaction_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if target_kind == "approval":
        return resolve_approval_policy_target(company_id=company_id, ticket_id=target_id)
    return resolve_transaction_policy_target(company_id=company_id, transaction_id=target_id)


def _authorize_base_route_access(
    *,
    auth_context: AuthContext,
    required_actions: tuple[str, ...],
) -> AuthContext:
    """对不依赖具体目标对象的路由执行基础访问校验。"""

    if auth_context.share_scope is not None:
        raise PolicyDeny(
            detail="share scoped session cannot access this route",
            reason_code="share_scope_not_supported",
            event_type="auth.share_scope_denied",
        )
    if required_actions and not any(
        action in auth_context.allowed_actions for action in required_actions
    ):
        raise PolicyDeny(
            detail="required action is not allowed",
            reason_code="missing_required_action",
            event_type="auth.scope_mismatch_denied",
        )
    return auth_context


def _build_unresolved_target(
    *,
    object_type: PolicyTargetType,
    object_id: str,
    company_id: str,
) -> PolicyTarget:
    """构造一个“目标未解析成功”的占位对象。"""

    return PolicyTarget(
        object_type=object_type,
        object_id=object_id,
        company_id=company_id,
        resolved=False,
    )


def _emit_policy_deny(
    *,
    request: Request,
    auth_context: AuthContext,
    target: PolicyTarget | None,
    deny: PolicyDeny,
) -> None:
    """记录二次鉴权拒绝日志，并在需要时补写审计日志。"""

    object_type = target.object_type.value if target is not None else "unknown"
    object_id = target.object_id if target is not None else request.url.path
    share_link_id = (
        auth_context.share_scope.share_link_id if auth_context.share_scope is not None else None
    )
    payload = {
        "event_type": deny.event_type,
        "company_id": auth_context.company_id,
        "actor_id": auth_context.actor_id,
        "role": auth_context.role.value,
        "route": request.url.path,
        "object_type": object_type,
        "object_id": object_id,
        "reason_code": deny.reason_code,
        "share_link_id": share_link_id,
        "channel": auth_context.channel.value,
        "request_source": auth_context.request_source.value,
    }
    logger.info("auth_policy_denied %s", _LogPayloadBox(payload))

    if deny.audit_action is None:
        return
    reason = json.dumps(
        {
            "reason_code": deny.reason_code,
            "channel": auth_context.channel.value,
            "route": request.url.path,
            "share_link_id": share_link_id,
        },
        sort_keys=True,
    )
    with get_engine().begin() as connection:
        insert_audit_log(
            connection=connection,
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            actor_role=auth_context.role.value,
            action=deny.audit_action,
            object_type=object_type,
            object_id=object_id,
            request_source=auth_context.request_source,
            reason=reason,
        )


def _resolve_approval_target_in_connection(
    *,
    connection: Connection,
    company_id: str,
    ticket_id: str,
) -> PolicyTarget | None:
    """在现有连接内解析审批单据目标，供多个入口复用。"""

    row = get_approval_ticket_row(connection, company_id=company_id, ticket_id=ticket_id)
    if row is None:
        return None
    return _build_approval_target_from_row(connection=connection, row=row)

def _build_approval_target_from_row(
    *,
    connection: Connection,
    row: RowMapping,
) -> PolicyTarget:
    """根据审批单行与 workflow snapshot 构造二次鉴权目标。"""

    ticket = approval_ticket_row_to_payload(row)
    workflow_context = get_latest_workflow_context_snapshot(
        connection,
        company_id=str(row["company_id"]),
        ticket_id=str(row["id"]),
    )
    if workflow_context is not None:
        ticket.update(workflow_context)
    status = _nullable_str(ticket.get("status"))
    current_node = _nullable_str(ticket.get("current_node"))
    # 中文注释：secondary policy 需要按“同一公司成员”判断申请人查看权限。
    # 历史审批单里若写入的是 Teams actor_id，这里先归一到公司内 user_id，
    # 让 Desktop/Web 的 canonical user session 也能命中同一申请人。
    applicant_id = canonical_company_actor_id(
        connection,
        company_id=str(row["company_id"]),
        actor_id=ticket.get("applicant_id"),
    )
    # 中文注释：审批详情的 secondary policy 需要和列表页 `reviewed_by_me` 保持同一口径。
    # 这里把已有动作日志里的 approver_id 汇总进 target，后续 policy 才能判断
    # “当前不是节点责任人，但历史上审批过这张单”的回看权限。
    reviewer_ids = tuple(
        sorted(
            expand_company_actor_ids(
                connection,
                company_id=str(row["company_id"]),
                actor_ids=(
                    _nullable_str(log.get("approver_id"))
                    for log in list_approval_action_logs(
                        connection,
                        company_id=str(row["company_id"]),
                        ticket_id=str(row["id"]),
                    )
                ),
            )
        )
    )
    required_actor_id = applicant_id if status == "pending_supplemental" else None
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


def _approval_required_role(*, current_node: str | None) -> AppRole | None:
    """把当前审批节点映射为需要的业务角色。"""

    if current_node == "owner_review":
        return AppRole.OWNER
    if current_node == "department_review":
        return AppRole.DEPARTMENT_HEAD
    if current_node == "finance_review":
        return AppRole.FINANCE
    return None


def _nullable_str(value: object) -> str | None:
    """把可空数据库字段归一为 `str | None`。"""

    if value is None:
        return None
    return str(value)
