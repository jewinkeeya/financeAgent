from __future__ import annotations

from keeya_api.infra.prompt_runtime_registry import (
    DEFAULT_PROMPT_RUNTIME_REGISTRY,
)
from keeya_api.infra.prompt_runtime_resolver import (
    PromptRuntimeResolutionError,
    resolve_prompt_runtime,
)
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
    module_hint: str = "reconciliation",
    role: str = "finance",
    channel: Channel = Channel.DESKTOP,
) -> OcrRuntimeContextContract:
    # 本 helper 只构造 Prompt Runtime 需要的通用上下文字段。
    # 它不代表真实鉴权、租户过滤或 Tool 执行已完成；测试只验证 resolver 是否按
    # manifest 与 role/channel 规则组装 L1/L4/L8/L9。
    is_desktop = channel is Channel.DESKTOP
    return OcrRuntimeContextContract(
        actor_id=f"user_{role}_1",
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


def test_default_registry_registers_non_ocr_manifest_paths() -> None:
    """
    测试说明：
    测试场景标识：
    test_default_registry_registers_non_ocr_manifest_paths
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    modules = DEFAULT_PROMPT_RUNTIME_REGISTRY.module_hints

    assert modules == (
        "analysis",
        "approval_intake",
        "approvals",
        "reconciliation",
        "reports",
    )
    assert (
        DEFAULT_PROMPT_RUNTIME_REGISTRY.resolve("reports").manifest_path.as_posix()
        .endswith("backend/prompts/tasks/reports/manifest.json")
    )
    assert (
        DEFAULT_PROMPT_RUNTIME_REGISTRY.resolve("approvals").manifest_path.as_posix()
        .endswith("backend/prompts/tasks/approvals/manifest.json")
    )


def test_resolve_prompt_runtime_builds_l1_l2_l3_l4_l7_l8_l9_layers() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_builds_l1_l2_l3_l4_l7_l8_l9_layers
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        _runtime_context(module_hint="reconciliation"),
        intent="reconciliation",
        tool_request="match_invoice",
    )

    assert result.ok is True
    assert result.error is None
    assert result.prompt_runtime is not None
    assert tuple(result.layers) == (
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verification",
        "prompt_body",
    )
    assert "company_scope=company_demo" in result.layers["l1_base_policy"]
    assert "欧盟 GDPR" in result.layers["l2_financial_guardrail"]
    assert "task_kind=reconciliation" in result.layers["l3_output_contract"]
    assert "role=finance" in result.layers["l4_role_policy"]
    assert "channel=desktop" in result.layers["l5_channel_policy"]
    assert "module_hint=reconciliation" in result.layers["l6_module_policy"]
    assert "allowed_functions=match_invoice" in result.layers["l7_tool_policy"]
    assert "company_id=company_demo" in result.layers["l8_runtime_context"]
    assert "desktop_surface=report_center" in result.layers["l8_runtime_context"]
    assert "team_bot_mode=" not in result.layers["l8_runtime_context"]
    assert "task_state=pending" in result.layers["l9_task_verification"]
    assert "verification_status=pending" in result.layers["l9_task_verification"]
    assert "l10_memory_summary" not in result.layers


def test_resolve_prompt_runtime_requires_selector_when_prompt_id_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_requires_selector_when_prompt_id_is_missing
    无 prompt_id 时 resolver 必须拒绝缺失 selector 的请求，不能继续盲选
    manifest 第一条 prompt。
    """
    result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        _runtime_context(module_hint="reconciliation"),
    )

    assert result.ok is False
    assert result.prompt_runtime is None
    assert result.error is not None
    assert result.error.code == "prompt_selector_required"
    assert result.error.prompt_id is None


def test_resolve_prompt_runtime_selects_reconciliation_prompt_by_tool_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_selects_reconciliation_prompt_by_tool_request
    同一 reconciliation manifest 下有多个 prompt；无 prompt_id 时只能根据明确
    intent/tool_request 选择，不能退回第一条。
    """
    result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        _runtime_context(module_hint="reconciliation"),
        intent="classification",
        tool_request="classify_transactions",
    )

    assert result.ok is True
    assert result.prompt_runtime is not None
    assert result.prompt_runtime.prompt_id == "reconciliation.classify_transactions"
    assert result.selection_basis is not None
    assert result.selection_basis.reason_code == "selector_matched"
    assert result.tool_policy is not None
    assert result.tool_policy.allowed_functions == ("classify_transactions",)


def test_resolve_prompt_runtime_denies_tool_outside_l7_allowlist() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_denies_tool_outside_l7_allowlist
    tool_request 不在目标模块 L7 allowlist 时必须 default deny，不能把
    report 工具塞进 analysis prompt。
    """
    result = resolve_prompt_runtime(
        "analysis",
        "finance",
        "desktop",
        _runtime_context(module_hint="analysis"),
        intent="analysis",
        tool_request="generate_report",
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "tool_policy_denied"
    assert result.error.prompt_id is None


def test_resolve_prompt_runtime_blocks_forecast_from_nl_query() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_blocks_forecast_from_nl_query
    Forecast 是测算入口/外部结果承接，不得被包装成 analysis.nl_query。
    """
    result = resolve_prompt_runtime(
        "analysis",
        "finance",
        "desktop",
        _runtime_context(module_hint="analysis"),
        intent="forecast",
        tool_request="nl_query",
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "forecast_gateway_required"
    assert result.error.prompt_id is None


def test_explicit_prompt_id_still_validates_tool_request_against_l7() -> None:
    """
    测试说明：
    测试场景标识：
    test_explicit_prompt_id_still_validates_tool_request_against_l7
    prompt_id 只能指定候选 prompt，不能绕过 selector/tool_request 与 L7
    allowlist；analysis.nl_query 不得接受 generate_report。
    """
    result = resolve_prompt_runtime(
        "analysis",
        "finance",
        "desktop",
        _runtime_context(module_hint="analysis"),
        prompt_id="analysis.nl_query",
        intent="analysis",
        tool_request="generate_report",
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "prompt_selector_tool_mismatch"
    assert result.error.prompt_id == "analysis.nl_query"


def test_resolve_prompt_runtime_returns_structured_error_for_invalid_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_returns_structured_error_for_invalid_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        "reconciliation",
        "employee",
        "desktop",
        _runtime_context(module_hint="reconciliation", role="employee"),
        intent="reconciliation",
        tool_request="match_invoice",
    )

    assert result.ok is False
    assert result.prompt_runtime is None
    assert isinstance(result.error, PromptRuntimeResolutionError)
    assert result.error.code == "unsupported_context"
    assert result.error.module_hint == "reconciliation"
    assert result.error.role == "employee"
    assert result.error.channel == "desktop"
    assert result.error.supported_contexts == ("finance:desktop",)


def test_resolve_prompt_runtime_returns_structured_error_for_unknown_module() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_prompt_runtime_returns_structured_error_for_unknown_module
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = resolve_prompt_runtime(
        "forecast",
        "finance",
        "desktop",
        _runtime_context(module_hint="forecast"),
    )

    assert result.ok is False
    assert result.prompt_runtime is None
    assert isinstance(result.error, PromptRuntimeResolutionError)
    assert result.error.code == "unknown_module"
    assert result.error.supported_modules == (
        "analysis",
        "approval_intake",
        "approvals",
        "reconciliation",
        "reports",
    )
