from __future__ import annotations

from collections.abc import Callable
from importlib import import_module


def _output_contract_builder() -> Callable[[], str]:
    module = import_module("keeya_api.infra.prompt_layers.output_contract")
    return module.build_l3_output_contract


def test_build_l3_output_contract_returns_verification_response_rules() -> None:
    # L3 只约束回复行为，不自行判定 Verification 结果；测试
    # 关注 PASS/WARN/FAIL 三种状态下对用户交付措辞的不可变边界。
    """
    测试说明：
    测试场景标识：
    test_build_l3_output_contract_returns_verification_response_rules
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = _output_contract_builder()()

    assert "PASS" in prompt_layer
    assert "正常交付" in prompt_layer
    assert "WARN" in prompt_layer
    assert "必须说明风险点" in prompt_layer
    assert "FAIL" in prompt_layer
    assert "阻断交付" in prompt_layer


def test_build_l3_output_contract_blocks_fabricated_outputs() -> None:
    # L3 防止模型把聊天历史或未执行查询包装成真实业务结果；
    # 它保护 UI、数据库查询和分析类回复的用户可见可信边界。
    """
    测试说明：
    测试场景标识：
    test_build_l3_output_contract_blocks_fabricated_outputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = _output_contract_builder()()

    assert "禁止伪造 UI 元素" in prompt_layer
    assert "禁止伪造数据库查询结果" in prompt_layer
    assert "不凭对话历史臆造金额" in prompt_layer
    assert "不凭对话历史臆造趋势" in prompt_layer
    assert "不凭对话历史臆造 Top N" in prompt_layer


def test_build_l3_output_contract_contains_no_runtime_placeholders() -> None:
    # L3 是静态输出契约，不应直接包含 verification_status 的模板
    # 占位符；运行时状态由 L9 注入，L3 只描述处理规则。
    """
    测试说明：
    测试场景标识：
    test_build_l3_output_contract_contains_no_runtime_placeholders
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = _output_contract_builder()()

    assert "{{" not in prompt_layer
    assert "}}" not in prompt_layer
    assert prompt_layer == _output_contract_builder()()
