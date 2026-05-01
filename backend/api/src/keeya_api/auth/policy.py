"""鉴权策略推导工具。

本模块负责把角色、分享态和 session 标识转换为服务端统一策略对象，
供 `auth.service` 在恢复 `AuthContext` 时复用。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import NamedTuple

from keeya_api.auth.actor_identity import (
    matches_any_auth_actor,
    matches_auth_actor,
)
from keeya_contracts.auth import AuthContext, SessionIdentifierContract, ShareScopeContract
from keeya_domain import (
    ALLOWED_ACTIONS,
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
)

_ROLE_ALIASES = {
    "owner": AppRole.OWNER,
    "finance": AppRole.FINANCE,
    "employee": AppRole.EMPLOYEE,
    "department_head": AppRole.DEPARTMENT_HEAD,
    # 中文注释：旧 `sme_*` 角色值继续在边界层兼容解析，
    # 这样历史会话、旧测试数据和尚未迁移完成的数据库记录不会直接失效。
    "sme_owner": AppRole.OWNER,
    "sme_finance": AppRole.FINANCE,
    "sme_employee": AppRole.EMPLOYEE,
}


class AuthPolicy(NamedTuple):
    """根据角色与 share scope 推导出的标准化授权快照。"""

    data_scope: DataScope
    allowed_actions: list[str]
    llm_view_scope: LlmViewScope
    masking_policy: MaskingPolicy


class PolicyTargetType(str, Enum):
    """二次鉴权阶段支持解析的目标对象类型。"""

    APPROVAL_TICKET = "approval_ticket"
    JOURNAL_ENTRY = "journal_entry"
    TRANSACTION = "transaction"
    TRANSACTION_COLLECTION = "transaction_collection"
    DASHBOARD_SUMMARY = "dashboard_summary"
    OCR_JOB = "ocr_job"


@dataclass(frozen=True, slots=True)
class PolicyTarget:
    """二次鉴权时使用的目标对象快照。"""

    object_type: PolicyTargetType
    object_id: str
    company_id: str
    resolved: bool = True
    approval_ticket_id: str | None = None
    approval_required_role: AppRole | None = None
    approval_required_actor_id: str | None = None
    applicant_id: str | None = None
    approval_reviewer_ids: tuple[str, ...] = ()
    transaction_id: str | None = None
    required_actor_role: AppRole | None = None
    required_actor_id: str | None = None
    initiator_actor_id: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyDeny(Exception):
    """统一描述二次鉴权拒绝原因的异常对象。"""

    detail: str | dict[str, object]
    reason_code: str
    event_type: str
    audit_action: str | None = None
    status_code: int = 403


_OWNER_ACTIONS = [
    "task.view_self",
    "expense.submit",
    "expense.supplement",
    "ocr.confirm",
    "ocr.correct",
    "classification.run",
    "classification.reclassify",
    "reconciliation.run",
    "approval.approve",
    "approval.reject",
    "approval.return",
    "approval.close",
    "posting.view",
    "posting.run",
    "team.manage",
    "share.manage",
    "report.generate",
    "report.export",
    "analysis.query",
    "memory.rule_write",
]

_FINANCE_ACTIONS = [
    "task.view_self",
    "expense.submit",
    "expense.supplement",
    "ocr.confirm",
    "ocr.correct",
    "classification.run",
    "classification.reclassify",
    "reconciliation.run",
    "approval.approve",
    "approval.reject",
    "approval.return",
    "approval.close",
    "posting.view",
    "posting.run",
    "report.generate",
    "report.export",
    "analysis.query",
    "memory.rule_write",
]

_EMPLOYEE_ACTIONS = [
    "task.view_self",
    "expense.submit",
    "expense.supplement",
    "analysis.query",
]

_DEPARTMENT_HEAD_ACTIONS = [
    "task.view_self",
    "expense.submit",
    "expense.supplement",
    "approval.approve",
    "approval.reject",
    "approval.return",
    "analysis.query",
]


def normalize_role(raw_role: str | AppRole) -> AppRole:
    """把简写角色别名归一为领域层的 canonical 角色。"""

    if isinstance(raw_role, AppRole):
        return raw_role
    alias = _ROLE_ALIASES.get(raw_role)
    if alias is not None:
        return alias
    return AppRole(raw_role)


def build_role_policy(role: AppRole, share_scope: ShareScopeContract | None) -> AuthPolicy:
    """为角色或分享上下文构建最终授权策略。

    Args:
        role: 规范化后的应用角色。
        share_scope: 命中的分享范围；存在时优先收敛到 share limited 策略。

    Returns:
        路由守卫、memory scope 和下游业务层都可直接消费的统一权限策略。
    """

    # 分享链路一旦命中，服务端必须强制切换到 share_limited 视图，
    # 不能继续沿用企业成员的原始权限包或明细可见级别。
    if share_scope is not None:
        allowed_actions = [
            action for action in share_scope.permissions if action in ALLOWED_ACTIONS
        ]
        return AuthPolicy(
            data_scope=DataScope.SHARE_LIMITED,
            allowed_actions=allowed_actions or ["task.view_self"],
            llm_view_scope=LlmViewScope.SHARE_LIMITED,
            masking_policy=MaskingPolicy.STRICT_MASK,
        )

    if role is AppRole.OWNER:
        return AuthPolicy(
            data_scope=DataScope.COMPANY_ALL,
            allowed_actions=_OWNER_ACTIONS,
            llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
            masking_policy=MaskingPolicy.NONE,
        )

    if role is AppRole.FINANCE:
        return AuthPolicy(
            data_scope=DataScope.COMPANY_ALL,
            allowed_actions=_FINANCE_ACTIONS,
            llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
            masking_policy=MaskingPolicy.PARTIAL_MASK,
        )

    if role is AppRole.EMPLOYEE:
        return AuthPolicy(
            data_scope=DataScope.SELF_ONLY,
            allowed_actions=_EMPLOYEE_ACTIONS,
            llm_view_scope=LlmViewScope.SUMMARY_ONLY,
            masking_policy=MaskingPolicy.PARTIAL_MASK,
        )

    if role is AppRole.DEPARTMENT_HEAD:
        return AuthPolicy(
            data_scope=DataScope.SELF_ONLY,
            allowed_actions=_DEPARTMENT_HEAD_ACTIONS,
            llm_view_scope=LlmViewScope.SUMMARY_ONLY,
            masking_policy=MaskingPolicy.PARTIAL_MASK,
        )

    if role is AppRole.SYSTEM:
        return AuthPolicy(
            data_scope=DataScope.SYSTEM_SCOPE,
            allowed_actions=list(ALLOWED_ACTIONS),
            llm_view_scope=LlmViewScope.NONE,
            masking_policy=MaskingPolicy.NONE,
        )

    return AuthPolicy(
        data_scope=DataScope.SHARE_LIMITED,
        allowed_actions=["task.view_self"],
        llm_view_scope=LlmViewScope.SHARE_LIMITED,
        masking_policy=MaskingPolicy.STRICT_MASK,
    )


def parse_session_identifier(
    raw_session_id: str,
    channel: Channel,
) -> SessionIdentifierContract:
    """把原始 session 文本解析为结构化 contract（会话标识契约对象）。"""

    # session_id 在 Wave A 里统一收敛为结构化对象，后续 memory scope、
    # 审计和跨端隔离都直接消费这份结构，而不是重新解析原始字符串。
    parts = raw_session_id.split(":")
    if len(parts) >= 3:
        namespace = parts[0]
        subject = parts[1]
        opaque_id = ":".join(parts[2:])
    elif len(parts) == 2:
        namespace = parts[0]
        subject = parts[0]
        opaque_id = parts[1]
    else:
        namespace = "opaque"
        subject = channel.value
        opaque_id = raw_session_id

    return SessionIdentifierContract(
        raw=raw_session_id,
        namespace=namespace,
        channel=channel,
        subject=subject,
        opaque_id=opaque_id,
    )


def infer_actor_type(
    raw_actor_type: str | None,
    *,
    channel: Channel,
    actor_id: str,
    share_scope: ShareScopeContract | None,
) -> ActorType:
    """在 session 行或本地请求头缺少 actor type 时推导执行者类型。

    分享态会话始终优先识别为 reviewer，其次尊重显式 actor_type，
    最后根据 actor_id 形态做保守推断。
    """

    if share_scope is not None or channel is Channel.SHARE:
        return ActorType.REVIEWER
    if raw_actor_type:
        return ActorType(raw_actor_type)
    if "@" in actor_id:
        return ActorType.REVIEWER
    return ActorType.USER


def evaluate_secondary_policy(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
    intent: str,
    required_actions: tuple[str, ...] = (),
) -> AuthContext:
    """针对已解析目标执行路由级二次鉴权策略。"""

    # 这里先处理 share / company / unresolved 的公共拒绝顺序。
    # 新接入的写入口依赖 secondary guard 产出 canonical deny 证据，因此必须先给出
    # “分享态不支持”“company 不匹配”“对象无法稳定解析”，而不是被 required_actions
    # 或后续业务层的 404/403 抢先吞掉。
    if auth_context.share_scope is not None:
        return _evaluate_share_scoped_target(
            auth_context=auth_context,
            target=target,
            intent=intent,
            required_actions=required_actions,
        )
    if target.company_id != auth_context.company_id:
        raise PolicyDeny(
            detail="target company_id does not match auth context",
            reason_code="target_company_mismatch",
            event_type="auth.scope_mismatch_denied",
        )
    if not target.resolved:
        raise PolicyDeny(
            detail="authorization target could not be resolved",
            reason_code="object_target_unresolved",
            event_type="auth.object_target_unresolved",
        )
    _assert_required_actions(auth_context=auth_context, required_actions=required_actions)

    if target.object_type is PolicyTargetType.DASHBOARD_SUMMARY:
        if auth_context.role not in {
            AppRole.OWNER,
            AppRole.FINANCE,
            AppRole.SYSTEM,
        }:
            raise PolicyDeny(
                detail="dashboard summary is not allowed for this actor",
                reason_code="dashboard_summary_scope_mismatch",
                event_type="auth.scope_mismatch_denied",
            )
        return _update_auth_context(
            auth_context,
            data_scope=DataScope.SUMMARY_ONLY,
            llm_view_scope=LlmViewScope.SUMMARY_ONLY,
            is_current_node_actor=False,
        )

    if target.object_type is PolicyTargetType.TRANSACTION_COLLECTION:
        # `classification.run` 是 company-scoped 的批量写动作。
        # 这里复用现有 `TRANSACTION_COLLECTION` target，避免把整批交易错误记录成某一笔
        # transaction 的 deny 日志；同时继续保持 finance/system 才能触发批量写。
        # owner 现在允许进入交易列表与详情页，但不放开 company-scoped 批量写入口，
        # 这样可以满足“可看交易”的产品预期，同时保持批量分类的职责边界不变。
        if intent == "classification.batch.write":
            if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
                return auth_context
            raise PolicyDeny(
                detail="write access is restricted for this target",
                reason_code="write_scope_restricted",
                event_type="auth.object_write_denied",
                audit_action="auth.object_write_denied",
            )
        return auth_context

    if target.object_type is PolicyTargetType.TRANSACTION:
        return _evaluate_transaction_target(
            auth_context=auth_context,
            target=target,
            intent=intent,
        )

    if target.object_type is PolicyTargetType.APPROVAL_TICKET:
        return _evaluate_approval_target(
            auth_context=auth_context,
            target=target,
            intent=intent,
        )

    if target.object_type is PolicyTargetType.JOURNAL_ENTRY:
        return _evaluate_journal_entry_target(
            auth_context=auth_context,
            target=target,
        )

    if target.object_type is PolicyTargetType.OCR_JOB:
        return _evaluate_ocr_job_target(
            auth_context=auth_context,
            target=target,
        )

    return auth_context


def _assert_required_actions(
    *,
    auth_context: AuthContext,
    required_actions: tuple[str, ...],
) -> None:
    """校验当前鉴权上下文是否具备至少一个必需 action。"""

    if required_actions and not any(
        action in auth_context.allowed_actions for action in required_actions
    ):
        raise PolicyDeny(
            detail="required action is not allowed",
            reason_code="missing_required_action",
            event_type="auth.scope_mismatch_denied",
        )


def _evaluate_transaction_target(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
    intent: str,
) -> AuthContext:
    """评估交易对象的二次鉴权规则。"""

    # 中文注释：finance/system 继续保留现有交易对象的全能力入口，避免影响既有人工分类、
    # 对账与过账写链路；owner 只补开读权限，不参与逐笔交易写操作。
    if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
        return auth_context
    if auth_context.role is AppRole.OWNER and intent not in {
        "transaction.classify.write",
        "reconciliation.match.write",
        "posting.prepare.write",
        "posting.run.write",
    }:
        return auth_context
    if intent in {
        "transaction.classify.write",
        "reconciliation.match.write",
        "posting.prepare.write",
        "posting.run.write",
    }:
        raise PolicyDeny(
            detail="write access is restricted for this target",
            reason_code="write_scope_restricted",
            event_type="auth.object_write_denied",
            audit_action="auth.object_write_denied",
        )
    raise PolicyDeny(
        detail="detail access is not allowed for this target",
        reason_code="transaction_scope_mismatch",
        event_type="auth.scope_mismatch_denied",
    )


def _evaluate_share_scoped_target(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
    intent: str,
    required_actions: tuple[str, ...],
) -> AuthContext:
    """评估 share/reviewer 在最小批准范围内的对象级访问。"""

    share_scope = auth_context.share_scope
    if share_scope is None:
        raise PolicyDeny(
            detail="share scoped session cannot access this route",
            reason_code="share_scope_not_supported",
            event_type="auth.share_scope_denied",
        )
    if intent != "transaction.classify.write":
        raise PolicyDeny(
            detail="share scoped session cannot access this route",
            reason_code="share_scope_not_supported",
            event_type="auth.share_scope_denied",
        )
    if share_scope.scope_code != "approval_context_only":
        # 中文注释：这里虽然能识别出 share scope，但对当前写入口来说仍属于
        # “分享态整体不支持”的拒绝分支，因此要复用全仓统一的 canonical detail，
        # 避免测试、审计聚合和前端提示因为文案漂移被拆成两个语义。
        raise PolicyDeny(
            detail="share scoped session cannot access this route",
            reason_code="share_scope_not_supported",
            event_type="auth.share_scope_denied",
        )
    if target.company_id != auth_context.company_id:
        raise PolicyDeny(
            detail="target company_id does not match auth context",
            reason_code="target_company_mismatch",
            event_type="auth.scope_mismatch_denied",
        )
    if not target.resolved:
        raise PolicyDeny(
            detail="authorization target could not be resolved",
            reason_code="object_target_unresolved",
            event_type="auth.object_target_unresolved",
        )
    _assert_required_actions(auth_context=auth_context, required_actions=required_actions)
    # 中文注释：reviewer 进入分类写入口时，仍然必须先具备最小可见权限，
    # 避免分享链接仅授予了“动作按钮”却没有当前对象的查看语义。
    if "task.view_self" not in auth_context.allowed_actions:
        raise PolicyDeny(
            detail="share scoped session cannot access this route",
            reason_code="share_scope_not_supported",
            event_type="auth.share_scope_denied",
        )
    if target.object_type is not PolicyTargetType.TRANSACTION or target.approval_ticket_id is None:
        raise PolicyDeny(
            detail="approval context is required for this target",
            reason_code="approval_context_required",
            event_type="auth.scope_mismatch_denied",
        )
    if share_scope.resource_ids and not _share_scope_matches_transaction_target(
        share_scope=share_scope,
        target=target,
    ):
        raise PolicyDeny(
            detail="share scope does not include this target",
            reason_code="share_scope_target_mismatch",
            event_type="auth.share_scope_denied",
        )
    return _update_auth_context(
        auth_context,
        data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
        is_current_node_actor=True,
    )


def _share_scope_matches_transaction_target(
    *,
    share_scope: ShareScopeContract,
    target: PolicyTarget,
) -> bool:
    """判断 share scope 的资源列表是否覆盖当前交易写目标。"""

    candidate_ids = {
        target.object_id,
        target.transaction_id,
        target.approval_ticket_id,
    }
    return any(resource_id in candidate_ids for resource_id in share_scope.resource_ids)


def _evaluate_approval_target(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
    intent: str,
) -> AuthContext:
    """评估审批对象的二次鉴权规则。"""

    if intent in {
        "reconciliation.match.write",
        "posting.prepare.write",
        "posting.run.write",
    }:
        if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=_matches_approval_context(
                    auth_context=auth_context,
                    target=target,
                ),
            )
        raise PolicyDeny(
            detail="write access is restricted for this target",
            reason_code="write_scope_restricted",
            event_type="auth.object_write_denied",
            audit_action="auth.object_write_denied",
        )

    if intent == "approval.close":
        if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=False,
            )
        if matches_auth_actor(auth_context, target.approval_required_actor_id):
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=True,
            )
        raise PolicyDeny(
            detail=_approval_actor_mismatch_detail(
                auth_context=auth_context,
                target=target,
            ),
            reason_code="approval_context_actor_mismatch",
            event_type="auth.approval_node_denied",
            audit_action="auth.approval_node_denied",
        )

    if intent == "approval.read":
        if matches_auth_actor(auth_context, target.applicant_id):
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=False,
            )
        # 中文注释：审批详情需要支持“我审批过的”只读回看。
        # 这里不把历史审批人提升为当前节点 actor，只放开详情读取；
        # 真正的 approve/reject/return 仍然继续走当前节点匹配，避免历史审批人误操作。
        if matches_any_auth_actor(auth_context, target.approval_reviewer_ids):
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=False,
            )
        if auth_context.role is AppRole.FINANCE:
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=_matches_approval_context(
                    auth_context=auth_context,
                    target=target,
                ),
            )
        if auth_context.role is AppRole.SYSTEM:
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=False,
            )
        if _matches_approval_context(auth_context=auth_context, target=target):
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=True,
            )
        raise PolicyDeny(
            detail=_approval_actor_mismatch_detail(
                auth_context=auth_context,
                target=target,
            ),
            reason_code="approval_context_actor_mismatch",
            event_type="auth.approval_node_denied",
            audit_action="auth.approval_node_denied",
        )

    if intent == "posting.link.read":
        if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM}:
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=_matches_approval_context(
                    auth_context=auth_context,
                    target=target,
                ),
            )
        if auth_context.role is AppRole.OWNER and not _matches_approval_context(
            auth_context=auth_context,
            target=target,
        ):
            raise PolicyDeny(
                detail="owner requires dashboard summary route for this resource",
                reason_code="owner_summary_only",
                event_type="auth.owner_summary_only_denied",
            )
        if _matches_approval_context(auth_context=auth_context, target=target):
            return _update_auth_context(
                auth_context,
                data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
                llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
                is_current_node_actor=True,
            )
        raise PolicyDeny(
            detail=_approval_actor_mismatch_detail(
                auth_context=auth_context,
                target=target,
            ),
            reason_code="approval_context_actor_mismatch",
            event_type="auth.approval_node_denied",
            audit_action="auth.approval_node_denied",
        )

    if _matches_approval_context(auth_context=auth_context, target=target):
        return _update_auth_context(
            auth_context,
            data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
            llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
            is_current_node_actor=True,
        )

    raise PolicyDeny(
        detail=_approval_actor_mismatch_detail(
            auth_context=auth_context,
            target=target,
        ),
        reason_code="approval_context_actor_mismatch",
        event_type="auth.approval_node_denied",
        audit_action="auth.approval_node_denied",
    )


def _evaluate_journal_entry_target(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
) -> AuthContext:
    """评估总账分录对象的二次鉴权规则。"""

    if target.approval_ticket_id is None:
        raise PolicyDeny(
            detail="authorization target could not be resolved",
            reason_code="object_target_unresolved",
            event_type="auth.object_target_unresolved",
        )
    if auth_context.role is AppRole.OWNER and not _matches_approval_context(
        auth_context=auth_context,
        target=target,
    ):
        raise PolicyDeny(
            detail="owner requires dashboard summary route for this resource",
            reason_code="owner_summary_only",
            event_type="auth.owner_summary_only_denied",
        )
    if auth_context.role in {AppRole.FINANCE, AppRole.SYSTEM} or _matches_approval_context(
        auth_context=auth_context,
        target=target,
    ):
        return _update_auth_context(
            auth_context,
            data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
            llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
            is_current_node_actor=_matches_approval_context(
                auth_context=auth_context,
                target=target,
            ),
        )
    raise PolicyDeny(
        detail=_approval_actor_mismatch_detail(
            auth_context=auth_context,
            target=target,
        ),
        reason_code="approval_context_actor_mismatch",
        event_type="auth.approval_node_denied",
        audit_action="auth.approval_node_denied",
    )


def _evaluate_ocr_job_target(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
) -> AuthContext:
    """评估 OCR 任务对象的二次鉴权规则。"""

    if target.required_actor_id is not None:
        if auth_context.actor_id != target.required_actor_id:
            raise PolicyDeny(
                detail="current actor is not allowed to access this OCR task",
                reason_code="requires_user_action_actor_mismatch",
                event_type="auth.requires_user_action_denied",
                audit_action="auth.requires_user_action_denied",
            )
        return _update_auth_context(
            auth_context,
            data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
            llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
            is_current_node_actor=True,
        )
    if target.required_actor_role is not None:
        if (
            auth_context.role is not target.required_actor_role
            and not _has_ocr_finance_capability(
                auth_context=auth_context,
                required_actor_role=target.required_actor_role,
            )
        ):
            raise PolicyDeny(
                detail="current actor is not allowed to access this OCR task",
                reason_code="requires_user_action_role_mismatch",
                event_type="auth.requires_user_action_denied",
                audit_action="auth.requires_user_action_denied",
            )
        return _update_auth_context(
            auth_context,
            data_scope=DataScope.APPROVAL_CONTEXT_ONLY,
            llm_view_scope=LlmViewScope.APPROVAL_CONTEXT,
            is_current_node_actor=True,
        )
    if target.initiator_actor_id == auth_context.actor_id or auth_context.role is AppRole.SYSTEM:
        return _update_auth_context(auth_context, is_current_node_actor=False)
    raise PolicyDeny(
        detail="ocr task is only visible to the initiating actor",
        reason_code="initiator_actor_mismatch",
        event_type="auth.scope_mismatch_denied",
    )


def _has_ocr_finance_capability(
    *,
    auth_context: AuthContext,
    required_actor_role: AppRole,
) -> bool:
    """判断当前用户是否能承接 OCR finance 队列任务。

    AI 编辑注释：permission package 移除后，OCR finance 队列的特例放行必须
    直接依赖正式角色和 `ocr.confirm` 动作，而不能再绕回 `finance_access` 这个
    中间抽象。当前仍保持 demo 里的兼容口径：finance 与 owner 只要持有
    `ocr.confirm` 且来自 desktop，会话就可以承接 finance 队列的 OCR 确认。
    """

    if required_actor_role is not AppRole.FINANCE:
        return False
    return (
        auth_context.role in {AppRole.FINANCE, AppRole.OWNER}
        and "ocr.confirm" in set(auth_context.allowed_actions)
        and auth_context.channel is Channel.DESKTOP
    )


def _matches_approval_context(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
) -> bool:
    """判断当前执行者是否命中审批节点要求的 actor 或角色。"""

    if target.approval_required_actor_id is not None:
        return matches_auth_actor(auth_context, target.approval_required_actor_id)
    if target.approval_required_role is not None:
        return auth_context.role is target.approval_required_role
    return False


def _approval_actor_mismatch_detail(
    *,
    auth_context: AuthContext,
    target: PolicyTarget,
) -> dict[str, object]:
    """构造审批节点 actor/role 不匹配时的结构化错误详情。"""

    required_role = (
        target.approval_required_role.value
        if target.approval_required_role is not None
        else None
    )
    required_roles = [required_role] if required_role is not None else []
    detail: dict[str, object] = {
        "reason_code": "approval_context_actor_mismatch",
        "message": "approval context does not allow this actor",
        "current_role": auth_context.role.value,
        "required_roles": required_roles,
    }
    if required_role is not None:
        detail["required_role"] = required_role
    if target.approval_required_actor_id is not None:
        detail["required_actor_id"] = target.approval_required_actor_id
    if target.approval_ticket_id is not None:
        detail["approval_ticket_id"] = target.approval_ticket_id
    return detail


def _update_auth_context(
    auth_context: AuthContext,
    *,
    data_scope: DataScope | None = None,
    llm_view_scope: LlmViewScope | None = None,
    is_current_node_actor: bool | None = None,
) -> AuthContext:
    """基于原始 `AuthContext` 生成局部收窄后的副本。"""

    return auth_context.model_copy(
        update={
            "data_scope": data_scope or auth_context.data_scope,
            "llm_view_scope": llm_view_scope or auth_context.llm_view_scope,
            "is_current_node_actor": is_current_node_actor,
        }
    )
