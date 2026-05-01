from __future__ import annotations

from collections.abc import Callable
from importlib import import_module


def _financial_guardrail_builder() -> Callable[[], str]:
    module = import_module("keeya_api.infra.prompt_layers.financial_guardrail")
    return module.build_l2_financial_guardrail


def test_build_l2_financial_guardrail_returns_static_financial_policy() -> None:
    # L2 是跨请求缓存的稳定策略段，本测试只守用户可见的财务
    # 安全边界；它不依赖 role/channel/runtime_context，也不证明业务结果可信。
    """
    测试说明：
    测试场景标识：
    test_build_l2_financial_guardrail_returns_static_financial_policy
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = _financial_guardrail_builder()()

    assert "不编造税率" in prompt_layer
    assert "不编造法规截止日期" in prompt_layer
    assert "不编造财务数字" in prompt_layer
    assert "不绕过 Verification" in prompt_layer
    assert "没有 Tool 或 Verification 支撑时，不给出裸结论" in prompt_layer
    assert "建议咨询 expert-comptable" in prompt_layer


def test_build_l2_financial_guardrail_contains_no_runtime_placeholders() -> None:
    # L2 属于 PRD 07 的稳定前缀，若出现模板占位符，说明它已经
    # 误混入动态上下文，应阻断 prompt 缓存和拼接顺序回归。
    """
    测试说明：
    测试场景标识：
    test_build_l2_financial_guardrail_contains_no_runtime_placeholders
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = _financial_guardrail_builder()()

    assert "{{" not in prompt_layer
    assert "}}" not in prompt_layer
    assert prompt_layer == _financial_guardrail_builder()()
