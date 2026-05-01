"""审批 Skill 测试。

这个文件验证审批状态机的关键分支：
1. 提交后退回补件。
2. 金额触发老板审批升级。
3. 老板节点不允许退回补件。
4. 驳回必须提供原因。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult


def _payload(result: SkillResult) -> Mapping[str, object]:
    """提取 SkillResult.payload，减少测试重复代码。"""
    return result.payload


def _ticket(payload: Mapping[str, object]) -> dict[str, object]:
    """从 payload 中读取 ticket，并断言类型正确。"""
    ticket = payload["ticket"]
    assert isinstance(ticket, dict)
    return cast(dict[str, object], ticket)


def _notifications(payload: Mapping[str, object]) -> list[dict[str, object]]:
    """从 payload 中读取通知计划列表，并断言类型正确。"""
    notifications = payload["notifications"]
    assert isinstance(notifications, list)
    return cast(list[dict[str, object]], notifications)


def test_submit_expense_returns_pending_supplemental_when_precheck_fails() -> None:
    """预审失败时，提交动作应落到 pending_supplemental 并生成通知。"""
    context = SkillContext(
        company_id="company-demo",
        role="employee",
        channel="team_bot",
        metadata={"actor_id": "user_employee_1"},
    )

    result = dispatch_tool_call(
        "submit_expense",
        context,
        {
            "ticket_id": "approval_expense_1",
            "amount_minor": 108_500,
            "currency": "EUR",
            "source_doc_id": "invoice_demo_1",
            "missing_fields": ["invoice_number", "receipt_image"],
            "verification_status": "FAIL",
            "risk_tags": ["high_risk_category"],
        },
    )

    payload = _payload(result)
    ticket = _ticket(payload)
    notifications = _notifications(payload)
    channels = {str(item["channel"]) for item in notifications}

    assert result.skill == "approvals"
    assert result.action == "submit_expense"
    assert result.status == "ok"
    assert ticket["status"] == "pending_supplemental"
    assert ticket["current_node"] == "applicant_supplement"
    assert len(notifications) == 2
    assert channels == {"email", "team_bot"}
    assert any(
        "Expense reimbursement request is incomplete." in str(item.get("summary", ""))
        for item in notifications
    )


def test_external_service_purchase_escalates_owner_by_first_payee_tag() -> None:
    """外部服务购买在首次收款方风险下应升级到 pending_owner。"""
    employee_context = SkillContext(
        company_id="company-demo",
        role="employee",
        channel="team_bot",
        locale="fr-FR",
        metadata={"actor_id": "user_employee_1"},
    )
    finance_context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"actor_id": "user_finance_1"},
    )
    owner_context = SkillContext(
        company_id="company-demo",
        role="owner",
        channel="team_bot",
        locale="fr-FR",
        metadata={"actor_id": "user_owner_1"},
    )

    submit_result = dispatch_tool_call(
        "submit_external_service_purchase",
        employee_context,
        {
            "ticket_id": "approval_purchase_1",
            "amount_minor": 90_000,
            "currency": "EUR",
            "source_doc_id": "service_purchase_quote_1",
            "verification_status": "PASS",
            "risk_tags": ["first_payee"],
            "requires_department_review": False,
        },
    )
    submit_payload = _payload(submit_result)
    submit_ticket = _ticket(submit_payload)
    assert submit_result.action == "submit_external_service_purchase"
    assert submit_ticket["ticket_type"] == "external_service_purchase"
    assert submit_ticket["status"] == "pending_finance"
    assert submit_ticket["current_node"] == "finance_review"

    finance_approved = dispatch_tool_call(
        "approve_request",
        finance_context,
        {
            "ticket": submit_ticket,
            "comment": "首次收款方，提交老板审批",
        },
    )
    finance_payload = _payload(finance_approved)
    finance_ticket = _ticket(finance_payload)
    assert finance_ticket["status"] == "pending_owner"
    assert finance_ticket["current_node"] == "owner_review"

    owner_approved = dispatch_tool_call(
        "approve_request",
        owner_context,
        {
            "ticket": finance_ticket,
            "comment": "老板审批通过",
        },
    )
    owner_payload = _payload(owner_approved)
    owner_ticket = _ticket(owner_payload)
    notifications = _notifications(owner_payload)
    channels = {str(item["channel"]) for item in notifications}

    assert owner_ticket["status"] == "approved"
    assert any(
        "L'achat de service externe est approuvé." in str(item.get("summary", ""))
        for item in notifications
    )
    assert channels == {"email", "team_bot"}


def test_expense_flow_escalates_to_owner_and_supports_close() -> None:
    """大额报销应升级老板审批，并且最终支持 close 归档。"""
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="en-US",
        metadata={"actor_id": "user_finance_1"},
    )

    submit_result = dispatch_tool_call(
        "submit_expense",
        context,
        {
            "ticket_id": "approval_expense_2",
            "amount_minor": 380_000,
            "currency": "EUR",
            "source_doc_id": "invoice_demo_2",
            "verification_status": "PASS",
            "risk_tags": [],
            "requires_department_review": True,
            "owner_approval_amount_limit": 200_000,
        },
    )
    submit_ticket = _ticket(_payload(submit_result))
    assert submit_ticket["status"] == "pending_department_head"
    assert submit_ticket["current_node"] == "department_review"

    # 第一次 approve 是“部门负责人节点通过”，通过后才进入财务待审。
    department_approved = dispatch_tool_call(
        "approve_request",
        context,
        {
            "ticket": submit_ticket,
            "comment": "部门负责人确认业务必要性",
        },
    )
    department_ticket = _ticket(_payload(department_approved))
    assert department_ticket["status"] == "pending_finance"
    assert department_ticket["current_node"] == "finance_review"
    department_action_log = _payload(department_approved)["action_log"]
    assert isinstance(department_action_log, dict)
    assert department_action_log["node_code"] == "department_review"

    # 第二次 approve 是“财务节点通过”，金额超阈值后升级为 pending_owner。
    finance_approved = dispatch_tool_call(
        "approve_request",
        context,
        {
            "ticket": department_ticket,
            "comment": "财务复核通过，金额触发老板审批",
        },
    )
    finance_payload = _payload(finance_approved)
    finance_ticket = _ticket(finance_payload)
    assert finance_ticket["status"] == "pending_owner"
    assert finance_ticket["current_node"] == "owner_review"
    finance_action_log = finance_payload["action_log"]
    assert isinstance(finance_action_log, dict)
    assert finance_action_log["node_code"] == "finance_review"
    rule_hits = finance_payload["rule_hits"]
    assert isinstance(rule_hits, list)
    typed_rule_hits = cast(list[dict[str, object]], rule_hits)
    assert any(item.get("rule_code") == "owner_escalation" for item in typed_rule_hits)

    owner_approved = dispatch_tool_call(
        "approve_request",
        SkillContext(
            company_id="company-demo",
            role="owner",
            channel="team_bot",
            locale="en-US",
            metadata={"actor_id": "user_owner_1"},
        ),
        {
            "ticket": finance_ticket,
            "comment": "老板审批通过",
        },
    )
    owner_payload = _payload(owner_approved)
    owner_ticket = _ticket(owner_payload)
    owner_notifications = _notifications(owner_payload)

    assert owner_ticket["status"] == "approved"
    assert owner_ticket["current_node"] == "approval_completed"
    assert any(
        "Expense reimbursement approval passed." in str(item.get("summary", ""))
        for item in owner_notifications
    )

    close_result = dispatch_tool_call(
        "close_approval",
        context,
        {
            "ticket": owner_ticket,
            "comment": "审批完成并归档",
        },
    )
    close_ticket = _ticket(_payload(close_result))
    assert close_ticket["status"] == "closed"
    assert close_ticket["current_node"] == "archived"


def test_owner_node_cannot_return_for_supplement() -> None:
    """老板节点不允许执行 return_for_supplement，应返回 invalid_transition。"""
    context = SkillContext(
        company_id="company-demo",
        role="owner",
        channel="desktop",
        locale="en-US",
        metadata={"actor_id": "user_owner_1"},
    )

    result = dispatch_tool_call(
        "return_for_supplement",
        context,
        {
            "ticket": {
                "ticket_id": "approval_expense_3",
                "status": "pending_owner",
                "current_node": "owner_review",
                "source_channel": "desktop",
                "risk_tags": [],
                "owner_approval_risk_tags": [],
                "owner_approval_amount_limit": 200_000,
                "amount_minor": 50_000,
                "applicant_id": "user_employee_1",
            },
            "comment": "老板节点不允许退回补件",
            "missing_fields": ["contract_file"],
        },
    )

    assert result.status == "invalid_transition"
    payload = _payload(result)
    assert payload["state_transition"] is None
    assert payload["notifications"] == []


def test_reject_request_requires_comment() -> None:
    """reject_request 在 comment 为空白时必须返回 invalid_input。"""
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="en-US",
        metadata={"actor_id": "user_finance_1"},
    )

    result = dispatch_tool_call(
        "reject_request",
        context,
        {
            "ticket": {
                "ticket_id": "approval_expense_4",
                "status": "pending_department_head",
                "current_node": "department_review",
                "source_channel": "desktop",
                "risk_tags": [],
                "owner_approval_risk_tags": [],
                "owner_approval_amount_limit": 200_000,
                "amount_minor": 80_000,
                "applicant_id": "user_employee_1",
            },
            "comment": "  ",
        },
    )

    assert result.status == "invalid_input"


def test_status_node_mismatch_is_invalid_transition() -> None:
    """状态和节点错配时必须阻断，不能按任一字段猜测下一步。"""
    context = SkillContext(
        company_id="company-demo",
        role="department_head",
        channel="desktop",
        locale="en-US",
        metadata={"actor_id": "user_department_head_1"},
    )

    result = dispatch_tool_call(
        "approve_request",
        context,
        {
            "ticket": {
                "ticket_id": "approval_expense_mismatch_1",
                "status": "pending_finance",
                "current_node": "department_review",
                "source_channel": "desktop",
                "risk_tags": [],
                "owner_approval_risk_tags": [],
                "owner_approval_amount_limit": 200_000,
                "amount_minor": 80_000,
                "applicant_id": "user_employee_1",
            },
            "comment": "错配状态不能继续审批",
        },
    )

    assert result.status == "invalid_transition"
    assert "status and current_node are inconsistent" in str(_payload(result)["message"])


# ---------------------------------------------------------------------------
# customer_collection 状态机测试（task 20260428-02）
# ---------------------------------------------------------------------------


def _collection_context(role: str = "employee") -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role=role,
        channel="desktop",
        locale="en-US",
        metadata={"actor_id": f"user_{role}_1"},
    )


def _submit_collection(
    context: SkillContext, arguments: dict[str, object]
) -> Mapping[str, object]:
    """直接调用 service 层，无需 dispatch（skill 函数注册在 task 03 完成）。"""
    from keeya_skills.approvals.service import build_submit_customer_collection_payload

    return build_submit_customer_collection_payload(context, arguments)


def test_submit_customer_collection_returns_ok_status() -> None:
    """build_submit_customer_collection_payload 对有效输入返回 result_status=ok。"""
    payload = _submit_collection(
        _collection_context(),
        {
            "ticket_id": "collection-test-001",
            "amount_minor": 30_000,
            "currency": "EUR",
            "counterparty_name": "ACME Corp",
            "evidence_source_file_ids": ["file-receipt-001"],
            "precheck_passed": True,
        },
    )
    assert payload["result_status"] == "ok"
    ticket = cast(dict[str, object], payload["ticket"])
    assert ticket["ticket_type"] == "customer_collection"
    assert ticket["status"] in {"pending_department_head", "pending_finance"}


def test_submit_customer_collection_precheck_fail_returns_pending_supplemental() -> None:
    """预审失败时 customer_collection 也进入 pending_supplemental。"""
    payload = _submit_collection(
        _collection_context(),
        {
            "ticket_id": "collection-test-002",
            "amount_minor": 10_000,
            "currency": "EUR",
            "counterparty_name": "Test Client",
            "evidence_source_file_ids": [],
            "verification_status": "FAIL",
            "missing_fields": ["received_amount", "bank_reference"],
        },
    )
    assert payload["result_status"] == "ok"
    ticket = cast(dict[str, object], payload["ticket"])
    assert ticket["status"] == "pending_supplemental"


def test_customer_collection_owner_escalation_by_amount() -> None:
    """回款金额超过 50,000 阈值时，finance 审批后升级至 pending_owner。"""
    # Step 1: 提交回款（precheck 通过，无需部门审批，直入 pending_finance）
    submit_payload = _submit_collection(
        _collection_context(),
        {
            "ticket_id": "collection-escalation-001",
            "amount_minor": 60_000,
            "currency": "EUR",
            "counterparty_name": "Large Client",
            "evidence_source_file_ids": ["file-receipt-large"],
            "precheck_passed": True,
            "requires_department_review": False,
        },
    )
    assert submit_payload["result_status"] == "ok"
    ticket = cast(dict[str, object], submit_payload["ticket"])
    assert ticket["status"] == "pending_finance"

    # Step 2: finance 审批 → 应升级至 pending_owner（超过 50_000 默认阈值）
    finance_result = dispatch_tool_call(
        "approve_request",
        _collection_context(role="finance"),
        {
            "ticket": ticket,
            "comment": "已核对到账金额",
        },
    )
    finance_payload = _payload(finance_result)
    finance_ticket = _ticket(finance_payload)
    assert finance_ticket["status"] == "pending_owner"
    assert finance_ticket["current_node"] == "owner_review"
    rule_hits = cast(list[dict[str, object]], finance_payload["rule_hits"])
    assert any(item.get("rule_code") == "owner_escalation" for item in rule_hits)


def test_customer_collection_approved_without_escalation_below_threshold() -> None:
    """回款金额低于 50,000 阈值时，finance 审批后直接 approved。"""
    submit_payload = _submit_collection(
        _collection_context(),
        {
            "ticket_id": "collection-small-001",
            "amount_minor": 20_000,
            "currency": "EUR",
            "counterparty_name": "Small Client",
            "evidence_source_file_ids": ["file-receipt-small"],
            "precheck_passed": True,
            "requires_department_review": False,
        },
    )
    ticket = cast(dict[str, object], submit_payload["ticket"])
    assert ticket["status"] == "pending_finance"

    finance_result = dispatch_tool_call(
        "approve_request",
        _collection_context(role="finance"),
        {
            "ticket": ticket,
            "comment": "小额回款，直接审批通过",
        },
    )
    finance_ticket = _ticket(_payload(finance_result))
    # 低于阈值时 finance 审批直接归档（pre-existing 状态机行为：后端直接归档为 closed）
    assert finance_ticket["status"] == "closed"


def test_customer_collection_submitted_comment_no_key_error_en_fr() -> None:
    """customer_collection 所有文案 key 在 en-US 和 fr-FR 下均无 KeyError。"""
    from keeya_skills.approvals.service import (
        CUSTOMER_COLLECTION_TICKET_TYPE,
        _approved_summary,
        _pending_supplemental_summary,
        _rejected_summary,
        _return_for_supplement_summary,
        _return_to_department_summary,
        _submit_action,
        _submitted_comment,
    )

    tt = CUSTOMER_COLLECTION_TICKET_TYPE
    for locale in ("en-US", "fr-FR"):
        assert isinstance(_submit_action(tt), str)
        assert isinstance(_submitted_comment(tt, locale), str)
        assert isinstance(_pending_supplemental_summary(tt, locale), str)
        assert isinstance(_approved_summary(tt, locale), str)
        assert isinstance(_rejected_summary(tt, "test reason", locale), str)
        assert isinstance(_return_for_supplement_summary(tt, "reason", [], locale), str)
        assert isinstance(_return_for_supplement_summary(tt, "reason", ["field_a"], locale), str)
        assert isinstance(_return_to_department_summary(tt, "reason", locale), str)
