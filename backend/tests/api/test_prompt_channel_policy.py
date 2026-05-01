from __future__ import annotations

import pytest

from keeya_api.application.ocr_runtime import build_ocr_runtime_context
from keeya_api.infra.ocr_prompt_reference import resolve_ocr_prompt_runtime
from keeya_api.infra.prompt_layers.channel_policy import build_l5_channel_policy


def test_build_l5_channel_policy_team_bot_limits_reply_shape() -> None:
    # L5 是按 channel 参数化的半稳定层；这里守 Teams Bot 的
    # 用户可见回复规格，避免员工入口输出过长、一次推进多个动作或使用名词化开头。
    """
    测试说明：
    测试场景标识：
    test_build_l5_channel_policy_team_bot_limits_reply_shape
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = build_l5_channel_policy("team_bot")

    assert "L5 Channel Policy" in prompt_layer
    assert "channel=team_bot" in prompt_layer
    assert "每段不超过 3 句" in prompt_layer
    assert "动词开头" in prompt_layer
    assert "一次推进一个动作" in prompt_layer
    assert "{{" not in prompt_layer
    assert "}}" not in prompt_layer


def test_build_l5_channel_policy_desktop_allows_structured_summary() -> None:
    # desktop 入口面向财务复核效率，L5 应允许结构化摘要并要求
    # 先结论后异常后操作；测试只守 channel 层策略，不证明业务结果可信。
    """
    测试说明：
    测试场景标识：
    test_build_l5_channel_policy_desktop_allows_structured_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = build_l5_channel_policy("desktop")

    assert "L5 Channel Policy" in prompt_layer
    assert "channel=desktop" in prompt_layer
    assert "结构化摘要" in prompt_layer
    assert "先结论后异常后操作" in prompt_layer
    assert "当前筛选范围" in prompt_layer
    assert "{{" not in prompt_layer
    assert "}}" not in prompt_layer


def test_build_l5_channel_policy_rejects_unknown_channel() -> None:
    # 未知 channel 不能退化成宽松默认策略，否则 prompt 会在
    # 未声明入口规格时继续组装，破坏 role/channel 隔离的 fail-closed 边界。
    """
    测试说明：
    测试场景标识：
    test_build_l5_channel_policy_rejects_unknown_channel
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="unsupported prompt channel: email"):
        build_l5_channel_policy("email")


def test_ocr_prompt_runtime_injects_l5_channel_policy_after_l4() -> None:
    # 该回归测试保护 OCR runtime 的半稳定层注入点。L5 必须
    # 使用 runtime channel，但不得改变 L1/L4/L8/L9 的既有运行时变量来源。
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_runtime_injects_l5_channel_policy_after_l4
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = build_ocr_runtime_context(
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
        source_channel="team_bot",
        locale="fr-FR",
        company_id="company_demo",
    )

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=runtime_context,
    )

    assert "l5_channel_policy" in prompt_runtime.layers
    assert "channel=team_bot" in prompt_runtime.layers["l5_channel_policy"]
    assert "每段不超过 3 句" in prompt_runtime.layers["l5_channel_policy"]

    ordered_tags = (
        "<l4_role_channel_policy>",
        "<l5_channel_policy>",
        "<l6_module_policy>",
        "<l7_tool_policy>",
        "<l8_runtime_context>",
    )
    tag_positions = [
        prompt_runtime.assembled_prompt.index(tag) for tag in ordered_tags
    ]
    assert tag_positions == sorted(tag_positions)
