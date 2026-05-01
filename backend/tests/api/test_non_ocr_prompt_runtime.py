from __future__ import annotations

import pytest

from keeya_api.application.prompt_dispatch import resolve_prompt_runtime
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    Channel,
    DesktopSurface,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)


def _runtime_context(
    *,
    module_hint: str,
    role: str,
    channel: Channel,
) -> OcrRuntimeContextContract:
    # 非 OCR Prompt Runtime 本轮只消费通用上下文字段。
    # 测试样本不模拟真实业务执行结果，避免把 Prompt 组装成功误读成 Tool 可信。
    is_desktop = channel is Channel.DESKTOP
    return OcrRuntimeContextContract(
        actor_id=f"user_{role}_demo",
        company_id="company_demo",
        role=role,
        channel=channel,
        source_channel=SourceChannel(channel.value),
        locale="fr-FR",
        module_hint=module_hint,
        desktop_surface=DesktopSurface.REPORT_CENTER if is_desktop else None,
        team_bot_mode=TeamBotMode.APPROVAL_NOTICE if not is_desktop else None,
        surface=DesktopSurface.REPORT_CENTER.value if is_desktop else None,
        mode=TeamBotMode.APPROVAL_NOTICE.value if not is_desktop else None,
        task_state=TaskState.PENDING,
        verification_status=VerificationStatus.PENDING,
        requires_user_action_type=None,
        allowed_actions=[
            "task.view_self",
            "reconciliation.run",
            "classification.run",
            "classification.reclassify",
            "report.generate",
            "analysis.query",
            "approval.decide",
        ],
    )


@pytest.mark.parametrize(
    (
        "module_hint",
        "role",
        "channel",
        "intent",
        "tool_request",
        "expected_prompt_id",
        "expected_manifest_module",
    ),
    (
        (
            "reconciliation",
            "finance",
            Channel.DESKTOP,
            "reconciliation",
            "match_invoice",
            "reconciliation.match_invoice",
            "reconciliation",
        ),
        (
            "approvals",
            "owner",
            Channel.TEAM_BOT,
            "approval",
            "approve_request",
            "approval.owner_team_bot_decision",
            "approval",
        ),
        (
            "approvals",
            "department_head",
            Channel.TEAM_BOT,
            "approval",
            "approve_request",
            "approval.owner_team_bot_decision",
            "approval",
        ),
        (
            "reports",
            "finance",
            Channel.DESKTOP,
            "report",
            "generate_report",
            "reporting.generate_report",
            "reporting",
        ),
        (
            "analysis",
            "finance",
            Channel.DESKTOP,
            "analysis",
            "nl_query",
            "analysis.nl_query",
            "analysis",
        ),
    ),
)
def test_resolve_non_ocr_prompt_runtime_for_supported_modules(
    module_hint: str,
    role: str,
    channel: Channel,
    intent: str,
    tool_request: str,
    expected_prompt_id: str,
    expected_manifest_module: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_non_ocr_prompt_runtime_for_supported_modules
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        module_hint,
        role,
        channel.value,
        _runtime_context(module_hint=module_hint, role=role, channel=channel),
        intent=intent,
        tool_request=tool_request,
    )

    assert result.ok is True
    assert result.error is None
    assert result.prompt_runtime is not None
    assert result.prompt_runtime.prompt_id == expected_prompt_id
    assert result.prompt_runtime.prompt_metadata.module_hint == expected_manifest_module
    assert tuple(result.layers)[:8] == (
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
    )
    assert "do_not_fabricate_financial_facts=true" in result.layers["l1_base_policy"]
    assert "欧盟 GDPR" in result.layers["l2_financial_guardrail"]
    assert "Output Contract" in result.layers["l3_output_contract"]
    assert f"role={role}" in result.layers["l4_role_policy"]
    assert f"channel={channel.value}" in result.layers["l5_channel_policy"]
    assert f"module_hint={expected_manifest_module}" in result.layers["l6_module_policy"]
    assert f"module_hint={module_hint}" in result.layers["l8_runtime_context"]
    assert "verification_status=pending" in result.layers["l9_task_verification"]
    assert "allowed_functions=" in result.layers["l7_tool_policy"]
    assert "# " in result.layers["prompt_body"]
    assert "l10_memory_summary" not in result.layers
    assert result.selection_basis is not None
    assert result.selection_basis.intent == intent
    assert result.selection_basis.tool_request == tool_request


def test_owner_team_bot_approval_runtime_uses_team_bot_context_only() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_approval_runtime_uses_team_bot_context_only
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        "approvals",
        "owner",
        "team_bot",
        _runtime_context(
            module_hint="approvals",
            role="owner",
        channel=Channel.TEAM_BOT,
        ),
        intent="approval",
        tool_request="approve_request",
    )

    assert result.ok is True
    assert "route_policy=owner_team_bot" in result.layers["l4_role_policy"]
    approval_policy = result.layers["l7_tool_policy"]
    assert (
        "allowed_functions=approve_request,reject_request,return_for_supplement"
        in approval_policy
    )
    assert "team_bot_mode=approval_notice" in result.layers["l8_runtime_context"]
    assert "desktop_surface=" not in result.layers["l8_runtime_context"]
    assert "打开桌面端查看详情" in result.layers["prompt_body"]


def test_department_head_team_bot_approval_runtime_resolves_supported_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_department_head_team_bot_approval_runtime_resolves_supported_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        "approvals",
        "department_head",
        "team_bot",
        _runtime_context(
            module_hint="approvals",
            role="department_head",
            channel=Channel.TEAM_BOT,
        ),
        intent="approval",
        tool_request="approve_request",
    )

    assert result.ok is True
    assert result.prompt_runtime is not None
    assert result.prompt_runtime.prompt_metadata.role == "department_head"
    assert (
        "supported_contexts=owner:team_bot,department_head:team_bot"
        in result.layers["l4_role_policy"]
    )


def test_employee_desktop_runtime_returns_structured_error_without_exception() -> None:
    """
    测试说明：
    测试场景标识：
    test_employee_desktop_runtime_returns_structured_error_without_exception
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        "analysis",
        "employee",
        "desktop",
        _runtime_context(
            module_hint="analysis",
            role="employee",
        channel=Channel.DESKTOP,
        ),
        intent="analysis",
        tool_request="nl_query",
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "unsupported_context"
    assert result.error.message == (
        "prompt runtime does not support role/channel context: "
        "employee + desktop"
    )
