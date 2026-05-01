from __future__ import annotations

import pytest

from keeya_api.application.ocr_runtime import build_ocr_runtime_context
from keeya_api.application.prompt_dispatch import build_main_chat_dispatch_context
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.ocr_prompt_reference import resolve_ocr_prompt_runtime
from keeya_api.infra.prompt_layers.tool_policy import build_l7_tool_policy
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)

EXPECTED_OCR_LAYER_ORDER = (
    "l1_base_policy",
    "l2_financial_guardrail",
    "l3_output_contract",
    "l4_role_channel_policy",
    "l5_channel_policy",
    "l6_module_policy",
    "l7_tool_policy",
    "l8_runtime_context",
    "l9_task_verification",
    "l10_memory_summary",
    "prompt_body",
)


def test_build_l7_tool_policy_ocr_requires_ocr_tools() -> None:
    # L7 是 Tool 选择边界，不执行工具；这里守 OCR 场景必须
    # 调用真实 Tool，并区分可直接回答和先追问再调用的用户可见行为。
    """
    测试说明：
    测试场景标识：
    test_build_l7_tool_policy_ocr_requires_ocr_tools
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = build_l7_tool_policy("ocr")

    assert "L7 Tool Policy" in prompt_layer
    assert "module_hint=ocr" in prompt_layer
    assert "必须调用 Tool" in prompt_layer
    assert "parse_invoice_document" in prompt_layer
    assert "parse_bank_statement" in prompt_layer
    assert "confirm_parsed_fields" in prompt_layer
    assert "可直接回答" in prompt_layer
    assert "先追问再调用" in prompt_layer
    assert "最多 1 个澄清问题" in prompt_layer


def test_main_chat_dispatch_context_defaults_general_and_consumes_verifier_evidence() -> None:
    """普通主聊天 provider 也走共享 prompt/tool/verifier dispatch context。"""

    dispatch_context = build_main_chat_dispatch_context(
        auth_context=_auth_context(),
        request_payload={"messages": [{"role": "user", "content": "hello"}]},
    )

    assert dispatch_context.module_hint == "general"
    assert dispatch_context.tools.schemas == []
    assert dispatch_context.tools.names == []
    assert dispatch_context.prompt_selection_evidence["module_hint"] == "general"
    assert dispatch_context.prompt_selection_evidence["status"] == "rejected"
    verifier_evidence = dispatch_context.prompt_selection_evidence["verifier_evidence"]
    assert verifier_evidence["verdict"] == "PASS"
    assert verifier_evidence["reason_codes"] == ["verifier_not_required"]


def test_build_l7_tool_policy_forecast_does_not_route_to_nl_query() -> None:
    # forecast 在公开版中 fail closed：预测/测算不得被当作 nl_query
    # 受控查询，也不得在聊天中伪造测算结果。
    """
    测试说明：
    测试场景标识：
    test_build_l7_tool_policy_forecast_does_not_route_to_nl_query
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = build_l7_tool_policy("forecast")

    assert "不进入 nl_query" in prompt_layer
    assert "公开版不包含财务预测/测算能力" in prompt_layer
    assert "不得自行生成测算结果" in prompt_layer


def test_build_l7_tool_policy_rejects_unknown_module() -> None:
    # 未知 module_hint 必须 fail closed，避免 prompt 对未注册
    # 模块输出“可自行选择工具”的宽松策略。
    """
    测试说明：
    测试场景标识：
    test_build_l7_tool_policy_rejects_unknown_module
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="unsupported prompt module_hint: payroll"):
        build_l7_tool_policy("payroll")


def test_ocr_prompt_runtime_orders_l5_l6_l7_between_l4_and_l8() -> None:
    # 完整顺序是本任务的核心契约。测试同时检查 dict 层顺序、
    # assembled prompt tag 顺序，以及 L1/L2/L3/L4/L8/L9 的关键既有内容。
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_runtime_orders_l5_l6_l7_between_l4_and_l8
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = build_ocr_runtime_context(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
        source_channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
    )

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=runtime_context,
    )

    assert tuple(prompt_runtime.layers) == EXPECTED_OCR_LAYER_ORDER
    assert tuple(prompt_runtime.sections) == (
        "base_policy",
        "financial_guardrail",
        "output_contract",
        "route_constraints",
        "channel_policy",
        "module_policy",
        "tool_policy",
        "runtime_context",
        "task_verification",
        "memory_summary",
    )

    ordered_tags = (
        "<l1_base_policy>",
        "<l2_financial_guardrail>",
        "<l3_output_contract>",
        "<l4_role_channel_policy>",
        "<l5_channel_policy>",
        "<l6_module_policy>",
        "<l7_tool_policy>",
        "<l8_runtime_context>",
        "<l9_task_verification>",
        "<l10_memory_summary>",
        "# OCR Parse Invoice Document Prompt",
    )
    tag_positions = [
        prompt_runtime.assembled_prompt.index(tag) for tag in ordered_tags
    ]
    assert tag_positions == sorted(tag_positions)

    assert "company_scope=company_demo" in prompt_runtime.layers["l1_base_policy"]
    assert "role=finance" in prompt_runtime.layers["l4_role_channel_policy"]
    assert "channel=desktop" in prompt_runtime.layers["l4_role_channel_policy"]
    assert "结构化摘要" in prompt_runtime.layers["l5_channel_policy"]
    assert "manifest_purpose=Extract structured OCR fields" in prompt_runtime.layers[
        "l6_module_policy"
    ]
    assert "parse_invoice_document" in prompt_runtime.layers["l7_tool_policy"]
    assert "source_channel=desktop" in prompt_runtime.layers["l8_runtime_context"]
    assert "task_state=pending" in prompt_runtime.layers["l9_task_verification"]
    assert (
        "verification_status=pending"
        in prompt_runtime.layers["l9_task_verification"]
    )


def _auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
