"""
审批 Skill 的业务实现层。

`service.py` 是审批状态机的核心：
1) 接收"当前 ticket + 动作参数"；
2) 计算状态流转、规则命中、通知计划；
3) 返回结构化 payload（供 API 层落库）。

可类比 Java 里的 Service + DomainService：这里不直接访问数据库，
只负责纯业务决策，外层再做持久化。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import uuid4

from keeya_skills.context import SkillContext

SKILL_NAME = "approvals"
EXPENSE_TICKET_TYPE = "expense"
EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE = "external_service_purchase"
CUSTOMER_COLLECTION_TICKET_TYPE = "customer_collection"
DEFAULT_APPROVAL_LOCALE = "en-US"
FRENCH_APPROVAL_LOCALE = "fr-FR"
DEFAULT_OWNER_APPROVAL_AMOUNT_LIMIT_MINOR = 200_000
DEFAULT_OWNER_APPROVAL_RISK_TAGS: tuple[str, ...] = (
    "duplicate_claim",
    "high_risk_category",
    "policy_violation",
    "account_mismatch",
)
DEFAULT_EXTERNAL_SERVICE_OWNER_APPROVAL_AMOUNT_LIMIT_MINOR = 100_000
DEFAULT_EXTERNAL_SERVICE_OWNER_APPROVAL_RISK_TAGS: tuple[str, ...] = (
    "first_payee",
    "account_changed",
    "budget_anomaly",
    "high_risk_category",
    "policy_violation",
    "account_mismatch",
)
EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS: tuple[str, ...] = (
    "payee_account_number",
    "payee_bank_code",
    "contract_ref",
    "quote_ref",
    "service_type",
)
DEFAULT_CUSTOMER_COLLECTION_OWNER_APPROVAL_AMOUNT_LIMIT_MINOR = 50_000
DEFAULT_CUSTOMER_COLLECTION_OWNER_APPROVAL_RISK_TAGS: tuple[str, ...] = (
    "large_write_off", "bad_debt", "amount_mismatch", "customer_anomaly"
)

ALLOWED_TICKET_STATUSES: tuple[str, ...] = (
    "draft",
    "pending_department_head",
    "pending_finance",
    "pending_owner",
    "approved",
    "rejected",
    "pending_supplemental",
    "closed",
)


def build_placeholder_message(function_name: str) -> str:
    """生成占位提示文案（尚未实现的 skill 函数统一返回格式）。"""
    return (
        f"{function_name} is scaffolded in the {SKILL_NAME} skill and must be "
        "implemented with approval state, risk rules, and payment orchestration."
    )


def build_submit_expense_payload(
    context: SkillContext, arguments: Mapping[str, object]
) -> dict[str, object]:
    """处理报销提交动作并生成状态机输出。
    Args:
        context: 运行上下文（公司、角色、渠道、操作者）。
        arguments: 提交参数，包括金额、预审结果、风险标签等。
    Returns:
        dict[str, object]: 状态流转、规则命中、动作日志、通知计划。
    """
    # 报销入口固定为 expense，避免上层误传 ticket_type 导致流程混入其它审批类型。
    normalized_arguments = dict(arguments)
    normalized_arguments["ticket_type"] = EXPENSE_TICKET_TYPE
    return _build_submit_payload(context=context, arguments=normalized_arguments)


def build_submit_external_service_purchase_payload(
    context: SkillContext, arguments: Mapping[str, object]
) -> dict[str, object]:
    """处理外部服务购买提交动作并生成状态机输出。
    Args:
        context: 运行上下文（公司、角色、渠道、操作者）。
        arguments: 提交参数，包括金额、预审结果、风险标签等。
    Returns:
        dict[str, object]: 状态流转、规则命中、动作日志、通知计划。
    """
    # 外部服务购买入口固定为 external_service_purchase，确保命中 11.5 专用升级口径。
    normalized_arguments = dict(arguments)
    normalized_arguments["ticket_type"] = EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE
    return _build_submit_payload(context=context, arguments=normalized_arguments)


def build_submit_customer_collection_payload(
    context: SkillContext, arguments: Mapping[str, object]
) -> dict[str, object]:
    """处理回款申请提交动作，ticket_type 固定为 customer_collection（11.6 专用升级口径）。"""
    normalized_arguments = dict(arguments)
    normalized_arguments["ticket_type"] = CUSTOMER_COLLECTION_TICKET_TYPE
    return _build_submit_payload(context=context, arguments=normalized_arguments)


def _build_submit_payload(
    *, context: SkillContext, arguments: Mapping[str, object]
) -> dict[str, object]:
    """处理提交动作的公共状态机逻辑。
    Args:
        context: 运行上下文（公司、角色、渠道、操作者）。
        arguments: 提交参数，必须包含 ticket_type。
    Returns:
        dict[str, object]: 状态流转、规则命中、动作日志、通知计划。
    """
    # 提交动作会统一先走"预审快照 + 规则命中"：
    # 1) 预审失败/缺材料 => 直接进入 pending_supplemental；
    # 2) 预审通过 => 进入待审批主链路。
    ticket = _build_initial_ticket(context=context, arguments=arguments)
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    locale = _normalize_locale(_nullable_str(ticket.get("locale")))
    precheck = _build_precheck_snapshot(arguments)
    rule_hits = _build_precheck_rule_hits(ticket=ticket, precheck=precheck)

    from_status = _nullable_str(ticket["status"])
    from_node = _nullable_str(ticket["current_node"])
    verification_status = str(precheck["verification_status"])
    missing_fields = _string_list(precheck.get("missing_fields"))

    if missing_fields or verification_status == "FAIL":
        # 退回补件必须立即触发结果通知（邮件必发，Teams 来源追加 Teams）。
        to_status = "pending_supplemental"
        to_node = "applicant_supplement"
        ticket["status"] = to_status
        ticket["current_node"] = to_node
        action = _submit_action(ticket_type)
        action_comment = _build_supplement_comment(missing_fields, locale)
        notifications = _build_result_notifications(
            ticket=ticket,
            event_type="approval.pending_supplemental",
            include_teams=ticket["source_channel"] == "team_bot",
            summary=_pending_supplemental_summary(ticket_type, locale),
        )
    else:
        # Demo 阶段按 PRD 增加"部门负责人"节点，再进入财务审批节点。
        to_node = (
            "department_review"
            if bool(ticket["requires_department_review"])
            else "finance_review"
        )
        to_status = _pending_status_for_node(to_node)
        ticket["status"] = to_status
        ticket["current_node"] = to_node
        action = _submit_action(ticket_type)
        action_comment = _submitted_comment(ticket_type, locale)
        notifications = []

    action_log = _build_action_log_entry(
        context=context,
        ticket=ticket,
        action=action,
        comment=action_comment,
    )

    return {
        "message": "approval submission processed",
        "result_status": "ok",
        "ticket": ticket,
        "state_transition": _build_state_transition(
            from_status=from_status,
            to_status=to_status,
            from_node=from_node,
            to_node=to_node,
        ),
        "precheck": precheck,
        "rule_hits": rule_hits,
        "action_log": action_log,
        "notifications": notifications,
    }


def build_supplement_expense_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """处理补件动作并恢复审批流程。
    Args:
        context: 运行上下文。
        arguments: 当前 ticket 与补件列表。
    Returns:
        dict[str, object]: 合法时更新材料并保持或恢复待审批；非法时返回统一错误结构。
    """
    # 输入：当前 ticket + 补件列表。
    # 输出：更新后的 ticket；若非法状态则返回 invalid_transition。
    ticket = _read_ticket(arguments)
    if ticket is None:
        return _invalid_payload(
            message="ticket is required for supplement_expense",
            result_status="invalid_input",
        )

    from_status = str(ticket["status"])
    from_node = _nullable_str(ticket["current_node"])
    locale = _normalize_locale(_nullable_str(ticket.get("locale")))
    if from_status not in {
        "pending_supplemental",
        "pending_department_head",
        "pending_finance",
    }:
        return _invalid_payload(
            message=(
                "supplement can only be applied on pending_supplemental "
                "or active approval tickets"
            ),
            result_status="invalid_transition",
            ticket=ticket,
        )
    if not _is_valid_status_node_pair(status=from_status, node=from_node):
        return _invalid_status_node_payload(ticket=ticket, status=from_status, node=from_node)

    supplement_items = _string_list(arguments.get("supplement_items"))
    if not supplement_items:
        return _invalid_payload(
            message="supplement_items cannot be empty",
            result_status="invalid_input",
            ticket=ticket,
        )

    # 退回补件场景：恢复到退回前节点；主动补充场景：保持当前审批节点不变。
    if from_status == "pending_supplemental":
        resume_node = _resolve_resume_node(ticket)
        ticket["status"] = _pending_status_for_node(resume_node)
        ticket["current_node"] = resume_node
        ticket.pop("resume_node", None)
    else:
        resume_node = _nullable_str(ticket.get("current_node")) or "finance_review"
        ticket["status"] = _pending_status_for_node(resume_node)
        ticket["current_node"] = resume_node
    ticket["last_supplement_items"] = supplement_items

    action_log = _build_action_log_entry(
        context=context,
        ticket=ticket,
        node_code=from_node,
        action="expense.supplement",
        comment=_supplement_accepted_comment(supplement_items, locale),
    )
    return {
        "message": "supplement material accepted",
        "result_status": "ok",
        "ticket": ticket,
        "state_transition": _build_state_transition(
            from_status=from_status,
            to_status=str(ticket["status"]),
            from_node=from_node,
            to_node=resume_node,
        ),
        "action_log": action_log,
        "rule_hits": [],
        "notifications": [],
    }


def build_approve_request_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """处理审批通过动作。
    Args:
        context: 运行上下文。
        arguments: 当前 ticket 与可选升级参数（阈值、风险标签）。
    Returns:
        dict[str, object]: 节点推进结果，可能为 pending_owner 或 approved。
    """
    # 输入：当前 ticket + 可选的升级规则参数。
    # 输出：按节点推进后的 ticket、规则命中、通知计划。
    ticket = _read_ticket(arguments)
    if ticket is None:
        return _invalid_payload(
            message="ticket is required for approve_request",
            result_status="invalid_input",
        )

    from_status = str(ticket["status"])
    from_node = _nullable_str(ticket["current_node"])
    if from_status not in {"pending_department_head", "pending_finance", "pending_owner"}:
        return _invalid_payload(
            message=(
                "approve_request can only be applied on pending_department_head, "
                "pending_finance, or pending_owner"
            ),
            result_status="invalid_transition",
            ticket=ticket,
        )

    notifications: list[dict[str, object]] = []
    rule_hits: list[dict[str, object]] = []
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    locale = _normalize_locale(_nullable_str(ticket.get("locale")))
    ticket["last_handler_id"] = _context_actor_id(context)
    ticket["last_handled_at"] = _now_iso()

    if not _is_valid_status_node_pair(status=from_status, node=from_node):
        return _invalid_status_node_payload(ticket=ticket, status=from_status, node=from_node)

    if from_status == "pending_department_head":
        # 部门负责人通过后，才把状态推进到真正的财务待审批。
        ticket["status"] = "pending_finance"
        ticket["current_node"] = "finance_review"
    elif from_status == "pending_finance":
        if _should_escalate_to_owner(ticket=ticket, arguments=arguments):
            # 财务节点命中升级规则时，必须转老板审批并留痕可解释的规则快照。
            ticket["status"] = "pending_owner"
            ticket["current_node"] = "owner_review"
            rule_hits.append(
                _build_rule_hit(
                    ticket=ticket,
                    rule_code="owner_escalation",
                    hit_result="hit",
                    reason="amount_or_risk_triggered_owner_review",
                    snapshot_json={
                        "amount_minor": ticket["amount_minor"],
                        "owner_approval_amount_limit": ticket["owner_approval_amount_limit"],
                        "risk_tags": ticket["risk_tags"],
                        "owner_approval_risk_tags": ticket["owner_approval_risk_tags"],
                    },
                )
            )
        else:
            # 财务节点未命中升级规则时，审批结论已经成立。
            # 后端直接归档，避免前端再要求财务人工点击一次关闭。
            ticket["status"] = "closed"
            ticket["current_node"] = "archived"
            notifications = _build_result_notifications(
                ticket=ticket,
                event_type="approval.approved",
                include_teams=ticket["source_channel"] == "team_bot",
                summary=_approved_summary(ticket_type, locale),
            )
    else:
        # 老板节点通过后就是最终审批结论；归档由后端自动完成。
        ticket["status"] = "closed"
        ticket["current_node"] = "archived"
        notifications = _build_result_notifications(
            ticket=ticket,
            event_type="approval.approved",
            include_teams=ticket["source_channel"] == "team_bot",
            summary=_approved_summary(ticket_type, locale),
        )

    action_log = _build_action_log_entry(
        context=context,
        ticket=ticket,
        node_code=from_node,
        action="approval.approve",
        comment=_nullable_str(arguments.get("comment")) or _default_approve_comment(locale),
    )
    return {
        "message": "approval decision applied",
        "result_status": "ok",
        "ticket": ticket,
        "state_transition": _build_state_transition(
            from_status=from_status,
            to_status=str(ticket["status"]),
            from_node=from_node,
            to_node=_nullable_str(ticket["current_node"]),
        ),
        "action_log": action_log,
        "rule_hits": rule_hits,
        "notifications": notifications,
    }


def build_reject_request_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """处理审批驳回动作。
    Args:
        context: 运行上下文。
        arguments: 当前 ticket 与驳回原因。
    Returns:
        dict[str, object]: 状态进入 rejected，并生成通知计划。
    """
    # 驳回动作必须提供 comment，避免"无原因驳回"无法审计。
    ticket = _read_ticket(arguments)
    if ticket is None:
        return _invalid_payload(
            message="ticket is required for reject_request",
            result_status="invalid_input",
        )
    from_status = str(ticket["status"])
    from_node = _nullable_str(ticket["current_node"])
    if from_status not in {"pending_department_head", "pending_finance", "pending_owner"}:
        return _invalid_payload(
            message=(
                "reject_request can only be applied on pending_department_head, "
                "pending_finance, or pending_owner"
            ),
            result_status="invalid_transition",
            ticket=ticket,
        )
    if not _is_valid_status_node_pair(status=from_status, node=from_node):
        return _invalid_status_node_payload(ticket=ticket, status=from_status, node=from_node)

    comment = _nullable_str(arguments.get("comment"))
    if not comment:
        return _invalid_payload(
            message="reject_request requires non-empty comment",
            result_status="invalid_input",
            ticket=ticket,
        )
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    locale = _normalize_locale(_nullable_str(ticket.get("locale")))
    ticket["last_handler_id"] = _context_actor_id(context)
    ticket["last_handled_at"] = _now_iso()

    # 驳回同样是终局决策，后端自动把流程归档为 closed。
    ticket["status"] = "closed"
    ticket["current_node"] = "archived"
    action_log = _build_action_log_entry(
        context=context,
        ticket=ticket,
        node_code=from_node,
        action="approval.reject",
        comment=comment,
    )
    return {
        "message": "approval request rejected",
        "result_status": "ok",
        "ticket": ticket,
        "state_transition": _build_state_transition(
            from_status=from_status,
            to_status="closed",
            from_node=from_node,
            to_node="archived",
        ),
        "action_log": action_log,
        "rule_hits": [],
        "notifications": _build_result_notifications(
            ticket=ticket,
            event_type="approval.rejected",
            include_teams=ticket["source_channel"] == "team_bot",
            summary=_rejected_summary(ticket_type, comment, locale),
        ),
    }


def build_return_for_supplement_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """处理退回补件动作。
    Args:
        context: 运行上下文。
        arguments: 当前 ticket、退回原因、缺失项。
    Returns:
        dict[str, object]: 状态进入 pending_supplemental，并记录 resume_node。
    """
    # 退回补件会记录 resume_node，保证补件后能回到正确审批节点。
    ticket = _read_ticket(arguments)
    if ticket is None:
        return _invalid_payload(
            message="ticket is required for return_for_supplement",
            result_status="invalid_input",
        )

    from_status = str(ticket["status"])
    from_node = _nullable_str(ticket["current_node"])
    if from_status not in {"pending_department_head", "pending_finance"}:
        return _invalid_payload(
            message=(
                "return_for_supplement can only be applied on pending_department_head "
                "or pending_finance"
            ),
            result_status="invalid_transition",
            ticket=ticket,
        )
    if not _is_valid_status_node_pair(status=from_status, node=from_node):
        return _invalid_status_node_payload(ticket=ticket, status=from_status, node=from_node)
    # PRD 约束：老板节点不允许"退回补件"，只能通过或驳回。
    if from_node == "owner_review":
        return _invalid_payload(
            message="owner node does not support return_for_supplement",
            result_status="invalid_transition",
            ticket=ticket,
        )

    comment = _nullable_str(arguments.get("comment"))
    if not comment:
        return _invalid_payload(
            message="return_for_supplement requires non-empty comment",
            result_status="invalid_input",
            ticket=ticket,
        )
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    locale = _normalize_locale(_nullable_str(ticket.get("locale")))
    ticket["last_handler_id"] = _context_actor_id(context)
    ticket["last_handled_at"] = _now_iso()

    missing_fields = _string_list(arguments.get("missing_fields"))
    return_target_node = _resolve_return_target_node(
        ticket=ticket,
        from_node=from_node,
        raw_target=arguments.get("return_target_node"),
    )
    if return_target_node is None:
        return _invalid_payload(
            message="return_target_node is not a previous reachable approval node",
            result_status="invalid_transition",
            ticket=ticket,
        )

    # 中文注释：Return 可以回到申请人补件，也可以从财务退回部门负责人复审。
    # 状态和 current_node 必须同步表达"现在等谁处理"，不能只改展示文案。
    ticket["return_target_node"] = return_target_node
    if return_target_node == "department_review":
        ticket["status"] = "pending_department_head"
        ticket["current_node"] = "department_review"
        ticket.pop("resume_node", None)
        ticket.pop("missing_fields", None)
    else:
        ticket["status"] = "pending_supplemental"
        ticket["current_node"] = "applicant_supplement"
        ticket["resume_node"] = from_node or "finance_review"
        if missing_fields:
            ticket["missing_fields"] = missing_fields

    action_log = _build_action_log_entry(
        context=context,
        ticket=ticket,
        node_code=from_node,
        action="approval.return",
        comment=comment,
    )
    return {
        "message": _return_action_message(return_target_node),
        "result_status": "ok",
        "ticket": ticket,
        "state_transition": _build_state_transition(
            from_status=from_status,
            to_status=str(ticket["status"]),
            from_node=from_node,
            to_node=str(ticket["current_node"]),
        ),
        "action_log": action_log,
        "rule_hits": [],
        "notifications": _build_result_notifications(
            ticket=ticket,
            event_type=_return_event_type(return_target_node),
            include_teams=ticket["source_channel"] == "team_bot",
            summary=_return_summary(
                ticket_type, comment, missing_fields, locale, return_target_node
            ),
        ),
    }


def build_close_approval_payload(
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """处理审批归档动作。
    Args:
        context: 运行上下文。
        arguments: 当前 ticket 与归档备注。
    Returns:
        dict[str, object]: 可关闭状态进入 closed。
    """
    # close 是终态动作：财务归档 approved/rejected，申请人可终止已退回的补件流程。
    ticket = _read_ticket(arguments)
    if ticket is None:
        return _invalid_payload(
            message="ticket is required for close_approval",
            result_status="invalid_input",
        )

    from_status = str(ticket["status"])
    from_node = _nullable_str(ticket["current_node"])
    locale = _normalize_locale(_nullable_str(ticket.get("locale")))
    if from_status not in {"approved", "rejected", "pending_supplemental"}:
        return _invalid_payload(
            message="close_approval can only be applied on approved, rejected, or returned tickets",
            result_status="invalid_transition",
            ticket=ticket,
        )

    ticket["status"] = "closed"
    ticket["current_node"] = "archived"
    action_log = _build_action_log_entry(
        context=context,
        ticket=ticket,
        node_code=from_node,
        action="approval.close",
        comment=_nullable_str(arguments.get("comment")) or _default_close_comment(locale),
    )
    return {
        "message": "approval request closed",
        "result_status": "ok",
        "ticket": ticket,
        "state_transition": _build_state_transition(
            from_status=from_status,
            to_status="closed",
            from_node=from_node,
            to_node="archived",
        ),
        "action_log": action_log,
        "rule_hits": [],
        "notifications": [],
    }


def _build_initial_ticket(
    *,
    context: SkillContext,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """构建提交时的 ticket 快照。
    Args:
        context: 运行上下文。
        arguments: 调用方提交参数。
    Returns:
        dict[str, object]: 归一化后的 ticket 初始结构。
    """
    # 新建审批单时把升级规则参数与风险标签一并固化到 ticket，
    # 后续节点推进优先使用这份快照，避免每个调用方重复传参与口径漂移。
    ticket_id = _nullable_str(arguments.get("ticket_id")) or f"approval:{uuid4()}"
    amount_minor = _int_arg(arguments.get("amount_minor")) or 0
    ticket_type = _normalize_ticket_type(_nullable_str(arguments.get("ticket_type")))
    source_doc_id = _nullable_str(arguments.get("source_doc_id")) or ""
    source_channel = _nullable_str(arguments.get("source_channel")) or context.channel
    risk_tags = _string_list(arguments.get("risk_tags"))
    is_first_payee = _bool_arg(arguments.get("is_first_payee"), default=False)
    is_account_changed = _bool_arg(arguments.get("is_account_changed"), default=False)
    has_budget_anomaly = _bool_arg(arguments.get("has_budget_anomaly"), default=False)
    if _string_list(arguments.get("duplicate_ticket_ids")):
        risk_tags = sorted(set([*risk_tags, "duplicate_claim"]))
    # 外部服务购买支持用布尔输入补充风险标签，减少上层在不同端重复拼接字符串。
    # Java 语境可类比把"枚举策略"下沉到服务层，Controller 只传语义字段。
    if _is_external_service_purchase(ticket_type):
        if is_first_payee:
            risk_tags = sorted(set([*risk_tags, "first_payee"]))
        if is_account_changed:
            risk_tags = sorted(set([*risk_tags, "account_changed"]))
        if has_budget_anomaly:
            risk_tags = sorted(set([*risk_tags, "budget_anomaly"]))
    owner_approval_amount_limit = (
        _int_arg(arguments.get("owner_approval_amount_limit"))
        or _default_owner_approval_amount_limit(ticket_type)
    )
    owner_approval_risk_tags = (
        _string_list(arguments.get("owner_approval_risk_tags"))
        or list(_default_owner_approval_risk_tags(ticket_type))
    )

    ticket = {
        "ticket_id": ticket_id,
        "company_id": context.company_id,
        "ticket_type": ticket_type,
        "source_doc_id": source_doc_id,
        "status": "draft",
        "current_node": "draft",
        "applicant_id": _nullable_str(arguments.get("applicant_id"))
        or _nullable_str(context.metadata.get("actor_id"))
        or _nullable_str(context.metadata.get("user_id"))
        or "unknown_applicant",
        "amount_minor": amount_minor,
        "currency": _nullable_str(arguments.get("currency")) or "EUR",
        "counterparty_name": _nullable_str(arguments.get("counterparty_name")),
        "expected_date": _nullable_str(arguments.get("expected_date")),
        "due_date": _nullable_str(arguments.get("due_date")),
        "external_reference": _nullable_str(arguments.get("external_reference")),
        "locale": _normalize_locale(_nullable_str(context.locale)),
        "source_channel": source_channel,
        "risk_tags": risk_tags,
        "is_first_payee": is_first_payee,
        "is_account_changed": is_account_changed,
        "has_budget_anomaly": has_budget_anomaly,
        "owner_approval_amount_limit": owner_approval_amount_limit,
        "owner_approval_risk_tags": owner_approval_risk_tags,
        "requires_department_review": _bool_arg(
            arguments.get("requires_department_review"),
            default=True,
        ),
        "evidence_source_file_ids": _string_list(arguments.get("evidence_source_file_ids")),
        "manual_payment_ref": _nullable_str(arguments.get("manual_payment_ref")),
        # AI 编辑注释：`purpose_description` 是申请人在提交前填写的用途说明，
        # 下游审批详情和列表都只从 workflow context 快照读取它。这里必须跟随
        # 状态机输出 ticket 一起落入快照，避免正式提交后最新快照把草稿里的用途覆盖为空。
        "purpose_description": _nullable_str(arguments.get("purpose_description")),
        # ticket_version 从 1 起步；后续每次申请人补充材料都会递增。
        "ticket_version": 1,
        "last_handler_id": _context_actor_id(context),
        "last_handled_at": _now_iso(),
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    if _is_external_service_purchase(ticket_type):
        ticket.update({key: _nullable_str(arguments.get(key)) for key in EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS})  # noqa: E501
    if ticket["status"] not in ALLOWED_TICKET_STATUSES:
        ticket["status"] = "draft"
    return ticket


def _read_ticket(arguments: Mapping[str, object]) -> dict[str, object] | None:
    """读取并归一化入参中的 ticket。
    Args:
        arguments: 动作入参，需包含 `ticket` 对象。
    Returns:
        dict[str, object] | None: 归一化 ticket；未提供时返回 None。
    """
    payload = _mapping_arg(arguments, "ticket")
    if payload is None:
        return None

    # 读取外部传入 ticket 时做一次容错归一：
    # status/channel/阈值/风险标签都回到可计算格式，避免脏数据把状态机带偏。
    ticket: dict[str, object] = dict(payload)
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    status = _nullable_str(ticket.get("status")) or "draft"
    if status not in ALLOWED_TICKET_STATUSES:
        status = "draft"
    ticket["ticket_type"] = ticket_type
    ticket["status"] = status
    ticket["current_node"] = _nullable_str(ticket.get("current_node")) or "draft"
    ticket["source_channel"] = _nullable_str(ticket.get("source_channel")) or "desktop"
    ticket["locale"] = _normalize_locale(_nullable_str(ticket.get("locale")))
    ticket["risk_tags"] = _string_list(ticket.get("risk_tags"))
    ticket["is_first_payee"] = _bool_arg(ticket.get("is_first_payee"), default=False)
    ticket["is_account_changed"] = _bool_arg(ticket.get("is_account_changed"), default=False)
    ticket["has_budget_anomaly"] = _bool_arg(ticket.get("has_budget_anomaly"), default=False)
    ticket["owner_approval_amount_limit"] = (
        _int_arg(ticket.get("owner_approval_amount_limit"))
        or _default_owner_approval_amount_limit(ticket_type)
    )
    ticket["owner_approval_risk_tags"] = (
        _string_list(ticket.get("owner_approval_risk_tags"))
        or list(_default_owner_approval_risk_tags(ticket_type))
    )
    ticket["requires_department_review"] = _bool_arg(
        ticket.get("requires_department_review"),
        default=True,
    )
    ticket["amount_minor"] = _int_arg(ticket.get("amount_minor")) or 0
    ticket["ticket_id"] = _nullable_str(ticket.get("ticket_id")) or f"approval:{uuid4()}"
    ticket["applicant_id"] = _nullable_str(ticket.get("applicant_id")) or "unknown_applicant"
    # ticket_version 缺失或非法时回退到 1。
    ticket["ticket_version"] = _normalize_ticket_version(ticket.get("ticket_version"))
    ticket["updated_at"] = _now_iso()
    return ticket


def _build_precheck_snapshot(arguments: Mapping[str, object]) -> dict[str, object]:
    """构建提交阶段的预审快照。
    Args:
        arguments: 提交动作入参。
    Returns:
        dict[str, object]: 包含 verification_status、缺失项、重复项等信息。
    """
    # 预审快照是"提交时刻"的证据，不等同于最终审批结论。
    missing_fields = _string_list(arguments.get("missing_fields"))
    duplicate_ticket_ids = _string_list(arguments.get("duplicate_ticket_ids"))
    risk_tags = _string_list(arguments.get("risk_tags"))
    if _bool_arg(arguments.get("is_first_payee"), default=False):
        risk_tags = sorted(set([*risk_tags, "first_payee"]))
    if _bool_arg(arguments.get("is_account_changed"), default=False):
        risk_tags = sorted(set([*risk_tags, "account_changed"]))
    if _bool_arg(arguments.get("has_budget_anomaly"), default=False):
        risk_tags = sorted(set([*risk_tags, "budget_anomaly"]))
    verification_status = (_nullable_str(arguments.get("verification_status")) or "PASS").upper()
    if verification_status not in {"PASS", "WARN", "FAIL"}:
        verification_status = "PASS"

    return {
        "verification_status": verification_status,
        "missing_fields": missing_fields,
        "duplicate_ticket_ids": duplicate_ticket_ids,
        "risk_tags": risk_tags,
    }


def _build_precheck_rule_hits(
    *,
    ticket: Mapping[str, object],
    precheck: Mapping[str, object],
) -> list[dict[str, object]]:
    """根据预审快照生成规则命中列表。
    Args:
        ticket: 当前审批单快照。
        precheck: 预审快照。
    Returns:
        list[dict[str, object]]: 结构化 rule_hit 列表。
    """
    # 规则命中统一结构化，后续可直接用于审批解释和审计追溯。
    hits: list[dict[str, object]] = []

    missing_fields = _string_list(precheck.get("missing_fields"))
    if missing_fields:
        hits.append(
            _build_rule_hit(
                ticket=ticket,
                rule_code="missing_materials",
                hit_result="hit",
                reason=f"missing fields: {', '.join(missing_fields)}",
                snapshot_json={"missing_fields": missing_fields},
            )
        )

    duplicate_ticket_ids = _string_list(precheck.get("duplicate_ticket_ids"))
    if duplicate_ticket_ids:
        hits.append(
            _build_rule_hit(
                ticket=ticket,
                rule_code="duplicate_claim",
                hit_result="hit",
                reason="possible duplicate approval ticket",
                snapshot_json={"duplicate_ticket_ids": duplicate_ticket_ids},
            )
        )

    if str(precheck.get("verification_status")) == "FAIL":
        hits.append(
            _build_rule_hit(
                ticket=ticket,
                rule_code="precheck_failed",
                hit_result="hit",
                reason="precheck verification failed",
                snapshot_json={"verification_status": "FAIL"},
            )
        )

    for risk_tag in _string_list(precheck.get("risk_tags")):
        hits.append(
            _build_rule_hit(
                ticket=ticket,
                rule_code=f"risk_tag:{risk_tag}",
                hit_result="hit",
                reason="risk tag matched",
                snapshot_json={"risk_tag": risk_tag},
            )
        )

    return hits


def _build_rule_hit(
    *,
    ticket: Mapping[str, object],
    rule_code: str,
    hit_result: str,
    reason: str,
    snapshot_json: Mapping[str, object],
) -> dict[str, object]:
    """构造单条规则命中记录。
    Args:
        ticket: 当前审批单。
        rule_code: 规则编码。
        hit_result: 命中结果（如 hit/context）。
        reason: 命中原因说明。
        snapshot_json: 规则判定快照。
    Returns:
        dict[str, object]: 可落库/可审计的规则命中结构。
    """
    # 规则命中记录是审批解释和审计追溯的最小单元。
    return {
        "id": f"rule_hit:{uuid4()}",
        "ticket_id": _nullable_str(ticket.get("ticket_id")) or "",
        "rule_code": rule_code,
        "hit_result": hit_result,
        "reason": reason,
        "snapshot_json": dict(snapshot_json),
        "created_at": _now_iso(),
    }


def _should_escalate_to_owner(
    *,
    ticket: Mapping[str, object],
    arguments: Mapping[str, object],
) -> bool:
    """判断是否需要升级到老板审批。
    Args:
        ticket: 当前审批单快照。
        arguments: 本次动作入参，允许覆盖阈值/风险标签。
    Returns:
        bool: True 表示必须进入 pending_owner。
    """
    # 这里使用"并集"策略合并 risk_tags：
    # 调用时新增的风险标签 + ticket 历史标签都参与判断，避免漏判。
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    amount_minor = _int_arg(arguments.get("amount_minor"))
    if amount_minor is None:
        amount_minor = _int_arg(ticket.get("amount_minor")) or 0

    owner_limit = _int_arg(arguments.get("owner_approval_amount_limit"))
    if owner_limit is None:
        owner_limit = _int_arg(ticket.get("owner_approval_amount_limit")) or (
            _default_owner_approval_amount_limit(ticket_type)
        )

    incoming_risk_tags = _string_list(arguments.get("risk_tags"))
    risk_tags = sorted(set([*incoming_risk_tags, *_string_list(ticket.get("risk_tags"))]))

    owner_risk_tags = _string_list(arguments.get("owner_approval_risk_tags"))
    if not owner_risk_tags:
        owner_risk_tags = _string_list(ticket.get("owner_approval_risk_tags"))
    if not owner_risk_tags:
        owner_risk_tags = list(_default_owner_approval_risk_tags(ticket_type))

    # 升级规则：金额超阈值，或命中高风险标签；两者只要任一命中就升级老板审批。
    amount_triggered = amount_minor > owner_limit
    risk_triggered = bool(set(risk_tags).intersection(owner_risk_tags))
    return amount_triggered or risk_triggered


def _build_result_notifications(
    *,
    ticket: Mapping[str, object],
    event_type: str,
    include_teams: bool,
    summary: str,
) -> list[dict[str, object]]:
    """构建通知计划列表（仅计划，不负责实际发送）。"""
    # 通知策略：邮件是必达通道；Teams 仅在来源为 team_bot 时追加。
    channels = ["email"]
    if include_teams:
        channels.append("team_bot")
    return [
        {
            "notification_id": f"approval_notice:{uuid4()}",
            "ticket_id": _nullable_str(ticket.get("ticket_id")) or "",
            "event_type": event_type,
            "channel": channel,
            "receiver": _nullable_str(ticket.get("applicant_id")) or "unknown_applicant",
            "status": "queued",
            "retry_count": 0,
            "sent_at": _now_iso(),
            "summary": summary,
            "ticket_type": _normalize_ticket_type(_nullable_str(ticket.get("ticket_type"))),
            "amount_minor": _int_arg(ticket.get("amount_minor")) or 0,
            "currency": _nullable_str(ticket.get("currency")) or "EUR",
            "current_status": _nullable_str(ticket.get("status")),
            "handler_id": _nullable_str(ticket.get("last_handler_id")) or _nullable_str(ticket.get("applicant_id")),  # noqa: E501
            "handled_at": _nullable_str(ticket.get("last_handled_at")) or _now_iso(),
            "next_action": _notification_next_action(event_type, ticket),
            "locale": _normalize_locale(_nullable_str(ticket.get("locale"))),
        }
        for channel in channels
    ]


def _context_actor_id(context: SkillContext) -> str:
    return _nullable_str(context.metadata.get("actor_id")) or _nullable_str(context.metadata.get("user_id")) or "system"  # noqa: E501


def _notification_next_action(event_type: str, ticket: Mapping[str, object]) -> str:
    ticket_type = _normalize_ticket_type(_nullable_str(ticket.get("ticket_type")))
    if event_type == "approval.approved" and _is_external_service_purchase(ticket_type):
        return "complete_fund_transfer"
    if event_type == "approval.rejected":
        return "review_rejection"
    return "provide_supplemental_material" if event_type == "approval.pending_supplemental" else "review_approval_status"  # noqa: E501


def _build_action_log_entry(
    *,
    context: SkillContext,
    ticket: Mapping[str, object],
    action: str,
    comment: str,
    node_code: str | None = None,
) -> dict[str, object]:
    """构建审批动作日志。
    Args:
        context: 运行上下文。
        ticket: 当前审批单快照。
        action: 动作编码。
        comment: 动作说明。
    Returns:
        dict[str, object]: 可用于审计留痕的动作日志结构。
    """
    # actor_id 优先从上下文 metadata 取值，兼容 API / worker / 测试不同入口。
    # 审批动作的 node_code 必须记录"动作发生时的节点"，而不是状态机推进后的
    # 下一个节点；否则部门负责人审批时间会显示到财务节点，财务审批时间会显示到终点。
    return {
        "id": f"approval_action:{uuid4()}",
        "ticket_id": _nullable_str(ticket.get("ticket_id")) or "",
        "node_code": (
            _nullable_str(node_code) or _nullable_str(ticket.get("current_node")) or "unknown"
        ),
        "approver_id": _nullable_str(context.metadata.get("actor_id"))
        or _nullable_str(context.metadata.get("user_id"))
        or "system",
        "action": action,
        "comment": comment,
        "acted_at": _now_iso(),
    }


def _build_state_transition(
    *,
    from_status: str | None,
    to_status: str,
    from_node: str | None,
    to_node: str | None,
) -> dict[str, object]:
    """构建状态迁移结构。
    Args:
        from_status: 迁移前状态。
        to_status: 迁移后状态。
        from_node: 迁移前节点。
        to_node: 迁移后节点。
    Returns:
        dict[str, object]: 前后状态/节点快照。
    """
    # 固定输出 from/to，便于前端直接画时间线，不需要自己推断。
    return {
        "from_status": from_status,
        "to_status": to_status,
        "from_node": from_node,
        "to_node": to_node,
    }


def _resolve_return_target_node(
    *,
    ticket: Mapping[str, object],
    from_node: str | None,
    raw_target: object,
) -> str | None:
    """解析退回目标节点。
    Args:
        ticket: 当前审批单快照。
        from_node: 执行动作时所在审批节点。
        raw_target: 前端或 Teams 传入的目标节点。
    Returns:
        str | None: 合法目标节点；非法时返回 None。
    """
    # 默认目标是申请人补件，保持旧 Web/Teams 客户端不传目标时的行为。
    # 部门复审只允许从财务节点退回，并且该单据必须本来就经过部门负责人节点。
    target = _nullable_str(raw_target) or "applicant_supplement"
    if target == "applicant":
        target = "applicant_supplement"
    if target == "applicant_supplement":
        return target
    if (
        target == "department_review"
        and from_node == "finance_review"
        and bool(ticket.get("requires_department_review"))
    ):
        return target
    return None


def _return_action_message(return_target_node: str) -> str:
    """返回退回动作结果文案。"""
    if return_target_node == "department_review":
        return "approval request returned to department review"
    return "approval request returned for supplement"


def _return_event_type(return_target_node: str) -> str:
    """返回退回后对应的通知事件类型。"""
    if return_target_node == "department_review":
        return "approval.pending_department_head"
    return "approval.pending_supplemental"


def _resolve_resume_node(ticket: Mapping[str, object]) -> str:
    """解析补件后应恢复的审批节点。
    Args:
        ticket: 当前审批单快照。
    Returns:
        str: `department_review` 或 `finance_review`。
    """
    # 退回补件后优先回到当次退回时记录的 resume_node；
    # 若没有记录值，按 requires_department_review 决定落点。
    resume_node = _nullable_str(ticket.get("resume_node"))
    if resume_node in {"department_review", "finance_review"}:
        return resume_node
    if bool(ticket.get("requires_department_review")):
        return "department_review"
    return "finance_review"


def _pending_status_for_node(node: str | None) -> str:
    """按当前审批节点返回对应的待处理状态。

    Args:
        node: 审批节点编码，例如 `department_review` 或 `finance_review`。
    Returns:
        str: 与节点一致的业务状态。
    """
    # 状态表达"现在等谁处理"，节点表达"处理步骤在哪里"。
    # 两者必须同步，否则前端和审计会把部门负责人节点误读为财务待审。
    if node == "department_review":
        return "pending_department_head"
    if node == "owner_review":
        return "pending_owner"
    return "pending_finance"


def _is_valid_status_node_pair(*, status: str, node: str | None) -> bool:
    """校验审批状态和当前节点是否一致。

    Args:
        status: 审批单业务状态，例如 `pending_department_head`。
        node: 当前审批节点，例如 `department_review`。
    Returns:
        bool: True 表示状态和节点是一组合法组合。
    """
    # 状态必须表达"现在等谁处理"，节点必须表达同一个处理步骤；
    # 二者不一致时直接阻断动作，避免把审批单推进到错误角色。
    if status == "pending_supplemental":
        return node == "applicant_supplement"
    if status == "pending_department_head":
        return node == "department_review"
    if status == "pending_finance":
        return node == "finance_review"
    if status == "pending_owner":
        return node == "owner_review"
    return True


def _invalid_status_node_payload(
    *,
    ticket: Mapping[str, object],
    status: str,
    node: str | None,
) -> dict[str, object]:
    """返回状态/节点错配的统一非法流转响应。"""
    return _invalid_payload(
        message=f"approval status and current_node are inconsistent: {status}/{node}",
        result_status="invalid_transition",
        ticket=ticket,
    )


def _normalize_ticket_type(raw_ticket_type: str | None) -> str:
    """归一化审批单类型，允许 expense / external_service_purchase / customer_collection。"""
    if raw_ticket_type == EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE:
        return EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE
    if raw_ticket_type == CUSTOMER_COLLECTION_TICKET_TYPE:
        return CUSTOMER_COLLECTION_TICKET_TYPE
    return EXPENSE_TICKET_TYPE


def _is_external_service_purchase(ticket_type: str) -> bool:
    """判断是否是外部服务购买审批单。"""
    return ticket_type == EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE


def _is_customer_collection(ticket_type: str) -> bool:
    return ticket_type == CUSTOMER_COLLECTION_TICKET_TYPE


def _normalize_locale(raw_locale: str | None) -> str:
    """归一化审批流程语言，支持 en-US 和 fr-FR，默认 en-US。"""
    if raw_locale is None:
        return DEFAULT_APPROVAL_LOCALE
    normalized = raw_locale.strip().lower().replace("_", "-")
    if normalized.startswith("fr"):
        return FRENCH_APPROVAL_LOCALE
    return DEFAULT_APPROVAL_LOCALE


def _is_french_locale(locale: str) -> bool:
    """判断是否应输出法语文案。"""
    return _normalize_locale(locale).startswith("fr")


def _default_owner_approval_amount_limit(ticket_type: str) -> int:
    """返回审批单类型对应的老板审批金额阈值。"""
    if _is_external_service_purchase(ticket_type):
        # 11.5 明确外部服务购买风险更高，默认阈值比报销更敏感。
        return DEFAULT_EXTERNAL_SERVICE_OWNER_APPROVAL_AMOUNT_LIMIT_MINOR
    if _is_customer_collection(ticket_type):
        return DEFAULT_CUSTOMER_COLLECTION_OWNER_APPROVAL_AMOUNT_LIMIT_MINOR
    return DEFAULT_OWNER_APPROVAL_AMOUNT_LIMIT_MINOR


def _default_owner_approval_risk_tags(ticket_type: str) -> tuple[str, ...]:
    """返回审批单类型对应的老板升级风险标签。"""
    if _is_external_service_purchase(ticket_type):
        # 11.5 升级条件：首次收款方、账户变更、预算异常和高风险标签。
        return DEFAULT_EXTERNAL_SERVICE_OWNER_APPROVAL_RISK_TAGS
    if _is_customer_collection(ticket_type):
        return DEFAULT_CUSTOMER_COLLECTION_OWNER_APPROVAL_RISK_TAGS
    return DEFAULT_OWNER_APPROVAL_RISK_TAGS


def _submit_action(ticket_type: str) -> str:
    """返回提交动作编码，用于动作日志审计。"""
    if _is_external_service_purchase(ticket_type):
        return "external_service.submit"
    if _is_customer_collection(ticket_type):
        return "collection.submit"
    return "expense.submit"


def _submitted_comment(ticket_type: str, locale: str) -> str:
    """返回提交成功时的动作日志文案。"""
    if _is_french_locale(locale):
        if _is_external_service_purchase(ticket_type):
            return "Demande d'achat de service externe soumise, en attente d'approbation."
        if _is_customer_collection(ticket_type):
            return "Demande d'encaissement client soumise, en attente d'approbation."
        return "Demande de remboursement soumise, en attente d'approbation."
    if _is_external_service_purchase(ticket_type):
        return "External service purchase request submitted and awaiting approval."
    if _is_customer_collection(ticket_type):
        return "Customer collection request submitted and awaiting approval."
    return "Expense reimbursement request submitted and awaiting approval."


def _pending_supplemental_summary(ticket_type: str, locale: str) -> str:
    """返回预审失败后的通知摘要文案。"""
    if _is_french_locale(locale):
        if _is_external_service_purchase(ticket_type):
            return (
                "Demande d'achat de service externe incomplète ou compte anormal. "
                "Merci de compléter les informations puis de soumettre à nouveau."
            )
        if _is_customer_collection(ticket_type):
            return (
                "Demande d'encaissement incomplète ou justificatif manquant. "
                "Merci de compléter les informations puis de soumettre à nouveau."
            )
        return (
            "Demande de remboursement incomplète. "
            "Merci de compléter les informations puis de soumettre à nouveau."
        )
    if _is_external_service_purchase(ticket_type):
        return (
            "External service purchase request is incomplete or has account anomalies. "
            "Please supplement and resubmit."
        )
    if _is_customer_collection(ticket_type):
        return (
            "Customer collection request is incomplete or missing payment evidence. "
            "Please supplement and resubmit."
        )
    return "Expense reimbursement request is incomplete. Please supplement and resubmit."


def _approved_summary(ticket_type: str, locale: str) -> str:
    """返回审批通过通知文案。"""
    if _is_french_locale(locale):
        if _is_external_service_purchase(ticket_type):
            return (
                "L'achat de service externe est approuvé. "
                "Veuillez effectuer le virement selon la politique de l'entreprise."
            )
        if _is_customer_collection(ticket_type):
            return (
                "L'encaissement client est approuvé. "
                "Veuillez procéder à la comptabilisation selon la politique de l'entreprise."
            )
        return (
            "Le remboursement est approuvé. "
            "Veuillez procéder au décaissement selon la politique de l'entreprise."
        )
    if _is_external_service_purchase(ticket_type):
        return (
            "External service purchase approval passed. "
            "Please complete the fund transfer according to company policy."
        )
    if _is_customer_collection(ticket_type):
        return (
            "Customer collection approval passed. "
            "Please complete the receivable posting per company policy."
        )
    return (
        "Expense reimbursement approval passed. "
        "Please complete the payout per company policy."
    )


def _rejected_summary(ticket_type: str, comment: str, locale: str) -> str:
    """返回驳回通知文案。"""
    if _is_french_locale(locale):
        if _is_external_service_purchase(ticket_type):
            return f"Demande d'achat de service externe rejetée : {comment}"
        if _is_customer_collection(ticket_type):
            return f"Demande d'encaissement client rejetée : {comment}"
        return f"Demande de remboursement rejetée : {comment}"
    if _is_external_service_purchase(ticket_type):
        return f"External service purchase approval rejected: {comment}"
    if _is_customer_collection(ticket_type):
        return f"Customer collection approval rejected: {comment}"
    return f"Expense reimbursement approval rejected: {comment}"


def _return_for_supplement_summary(
    ticket_type: str, comment: str, missing_fields: Sequence[str], locale: str
) -> str:
    """返回退回补件通知文案。"""
    if _is_french_locale(locale):
        if not missing_fields:
            if _is_external_service_purchase(ticket_type):
                return f"Achat de service externe renvoyé pour complément : {comment}"
            if _is_customer_collection(ticket_type):
                return f"Encaissement client renvoyé pour complément : {comment}"
            return f"Remboursement renvoyé pour complément : {comment}"
        suffix = ", ".join(missing_fields)
        if _is_external_service_purchase(ticket_type):
            return f"Achat de service externe renvoyé, pièces manquantes : {suffix}"
        if _is_customer_collection(ticket_type):
            return f"Encaissement client renvoyé, pièces manquantes : {suffix}"
        return f"Remboursement renvoyé, pièces manquantes : {suffix}"
    if not missing_fields:
        if _is_external_service_purchase(ticket_type):
            return f"External service purchase returned for supplement: {comment}"
        if _is_customer_collection(ticket_type):
            return f"Customer collection returned for supplement: {comment}"
        return f"Expense reimbursement returned for supplement: {comment}"
    suffix = ", ".join(missing_fields)
    if _is_external_service_purchase(ticket_type):
        return f"External service purchase returned. Missing fields: {suffix}"
    if _is_customer_collection(ticket_type):
        return f"Customer collection returned. Missing fields: {suffix}"
    return f"Expense reimbursement returned. Missing fields: {suffix}"


def _return_summary(
    ticket_type: str,
    comment: str,
    missing_fields: Sequence[str],
    locale: str,
    return_target_node: str,
) -> str:
    """按退回目标生成通知摘要。"""
    if return_target_node == "department_review":
        return _return_to_department_summary(ticket_type, comment, locale)
    return _return_for_supplement_summary(ticket_type, comment, missing_fields, locale)


def _return_to_department_summary(ticket_type: str, comment: str, locale: str) -> str:
    """返回退回部门负责人复审通知文案。"""
    if _is_french_locale(locale):
        if _is_external_service_purchase(ticket_type):
            return f"Achat de service externe renvoyé en revue département : {comment}"
        if _is_customer_collection(ticket_type):
            return f"Encaissement client renvoyé en revue département : {comment}"
        return f"Remboursement renvoyé en revue département : {comment}"
    if _is_external_service_purchase(ticket_type):
        return f"External service purchase returned to department review: {comment}"
    if _is_customer_collection(ticket_type):
        return f"Customer collection returned to department review: {comment}"
    return f"Expense reimbursement returned to department review: {comment}"


def _build_supplement_comment(missing_fields: Sequence[str], locale: str) -> str:
    """构建补件提示文案。
    Args:
        missing_fields: 缺失字段列表。
    Returns:
        str: 可直接展示给申请人的补件说明。
    """
    if _is_french_locale(locale):
        if not missing_fields:
            return "Informations incomplètes. Merci de compléter puis soumettre à nouveau."
        return f"Pièces manquantes : {', '.join(missing_fields)}"
    if not missing_fields:
        return "Incomplete information. Please supplement and resubmit."
    return f"Missing materials: {', '.join(missing_fields)}"


def _supplement_accepted_comment(supplement_items: Sequence[str], locale: str) -> str:
    """返回补件提交成功的动作日志文案。"""
    joined_items = ", ".join(supplement_items)
    if _is_french_locale(locale):
        return f"Pièces complémentaires fournies : {joined_items}"
    return f"Supplemental materials submitted: {joined_items}"


def _default_approve_comment(locale: str) -> str:
    """返回审批通过默认备注。"""
    if _is_french_locale(locale):
        return "Approuvé"
    return "Approved"


def _default_close_comment(locale: str) -> str:
    """返回归档默认备注。"""
    if _is_french_locale(locale):
        return "Ticket d'approbation archivé"
    return "Approval ticket archived"


def _invalid_payload(
    *,
    message: str,
    result_status: str,
    ticket: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """构建统一错误 payload，结构固定，便于上层统一处理。"""
    # 统一错误返回结构，避免上层因为字段缺失而写多套分支处理。
    return {
        "message": message,
        "result_status": result_status,
        "ticket": dict(ticket) if ticket is not None else None,
        "state_transition": None,
        "action_log": None,
        "rule_hits": [],
        "notifications": [],
    }


def _mapping_arg(arguments: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    """安全读取 Mapping 参数。
    Args:
        arguments: 入参字典。
        key: 目标键。
    Returns:
        Mapping[str, object] | None: 目标值是 Mapping 时返回，否则返回 None。
    """
    value = arguments.get(key)
    if isinstance(value, Mapping):
        return value
    return None


def _nullable_str(value: object) -> str | None:
    """将任意输入归一化为可空字符串。
    Args:
        value: 原始输入。
    Returns:
        str | None: 空白字符串会归一为 None。
    """
    # 常见误区：把空字符串当有效值。这里统一把 "" 归一成 None。
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return str(value)


def _int_arg(value: object) -> int | None:
    """将任意输入归一化为整数。
    Args:
        value: 原始输入。
    Returns:
        int | None: 转换失败返回 None。
    示例:
        `_int_arg("1000") -> 1000`
        `_int_arg("1000.0") -> 1000`
    """
    # 兼容 "1000" / "1000.0" / 1000 三种输入，降低调用方对类型严格性的负担。
    # Python 与 Java 常见差异：Python 里 bool 是 int 的子类。
    # 所以这里必须先判断 bool，再判断 int，避免把 True/False 当普通整数误处理。
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(float(stripped))
        except ValueError:
            return None
    return None


def _normalize_ticket_version(value: object) -> int:
    """归一化审批单并发版本号。
    Args:
        value: 原始版本号输入。
    Returns:
        int: 小于 1 或无法解析时回退到 1。
    """
    parsed = _int_arg(value)
    if parsed is None or parsed < 1:
        return 1
    return parsed


def _bool_arg(value: object, *, default: bool) -> bool:
    """将任意输入归一化为布尔值。
    Args:
        value: 原始输入。
        default: 无法识别时的默认值。
    Returns:
        bool: 归一化布尔值。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "y"}:
            return True
        if lowered in {"0", "false", "no", "n"}:
            return False
    return default


def _string_list(value: object) -> list[str]:
    """将输入归一化为字符串列表。
    Args:
        value: 原始输入，支持 str / Sequence / None。
    Returns:
        list[str]: 去空白、去空项后的字符串列表。
    示例:
        `_string_list("risk_a") -> ["risk_a"]`
        `_string_list(["a", " ", "b"]) -> ["a", "b"]`
    """
    # 兼容单字符串与数组输入；并剔除空白项，避免后续规则判断噪音。
    # Python 与 Java 常见差异：Python 中 str 也实现了 Sequence 接口。
    # 所以必须先判断 str，再判断 Sequence；否则 "abc" 会被误拆成 ["a", "b", "c"]。
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence):
        output: list[str] = []
        for item in value:
            if isinstance(item, str):
                normalized = item.strip()
                if normalized:
                    output.append(normalized)
            elif item is not None:
                output.append(str(item))
        return output
    return []


def _now_iso() -> str:
    """获取当前 UTC 时间的 ISO 字符串。
    Returns:
        str: 以 `Z` 结尾的 UTC 时间，如 `2026-04-14T08:00:00Z`。
    """
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
