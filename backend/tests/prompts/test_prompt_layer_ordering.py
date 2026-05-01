from __future__ import annotations

from keeya_api.application.ocr_runtime import build_ocr_runtime_context
from keeya_api.infra.ocr_prompt_reference import resolve_ocr_prompt_runtime

EXPECTED_LAYER_ORDER = (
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


def test_ocr_prompt_layers_keep_policy_layers_in_prd_order() -> None:
    # PRD 07 要求 L5/L6/L7 位于 L4 之后、L8 之前；这个测试
    # 同时保护 dict 层顺序和最终 assembled prompt tag 顺序。
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_layers_keep_policy_layers_in_prd_order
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

    assert tuple(prompt_runtime.layers) == EXPECTED_LAYER_ORDER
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
    assert "<l1_base_policy>" in prompt_runtime.assembled_prompt
    assert "<l2_financial_guardrail>" in prompt_runtime.assembled_prompt
    assert "<l3_output_contract>" in prompt_runtime.assembled_prompt
    assert "<l4_role_channel_policy>" in prompt_runtime.assembled_prompt
    assert "<l5_channel_policy>" in prompt_runtime.assembled_prompt
    assert "<l6_module_policy>" in prompt_runtime.assembled_prompt
    assert "<l7_tool_policy>" in prompt_runtime.assembled_prompt
    assert "<l8_runtime_context>" in prompt_runtime.assembled_prompt
    assert "<l9_task_verification>" in prompt_runtime.assembled_prompt
    assert "<l10_memory_summary>" in prompt_runtime.assembled_prompt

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


def test_ocr_prompt_inserts_l5_l6_l7_without_changing_existing_layer_content() -> None:
    # 本任务只允许新增 L5/L6/L7 wiring；L1/L2/L3/L4/L8/L9
    # 的关键输出继续由原 resolver 负责，避免新增策略层改变既有运行时层。
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_inserts_l5_l6_l7_without_changing_existing_layer_content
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

    assert "company_scope=company_demo" in prompt_runtime.layers["l1_base_policy"]
    assert "role=finance" in prompt_runtime.layers["l4_role_channel_policy"]
    assert "channel=desktop" in prompt_runtime.layers["l4_role_channel_policy"]
    assert "channel=desktop" in prompt_runtime.layers["l5_channel_policy"]
    assert "module_hint=ocr" in prompt_runtime.layers["l6_module_policy"]
    assert "parse_invoice_document" in prompt_runtime.layers["l7_tool_policy"]
    assert "source_channel=desktop" in prompt_runtime.layers["l8_runtime_context"]
    assert "task_state=pending" in prompt_runtime.layers["l9_task_verification"]
    assert "verification_status=pending" in prompt_runtime.layers[
        "l9_task_verification"
    ]
    assert "Vendor 别名记忆" in prompt_runtime.layers["l10_memory_summary"]
