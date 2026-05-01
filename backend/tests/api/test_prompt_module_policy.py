from __future__ import annotations

import pytest

from keeya_api.application.ocr_runtime import build_ocr_runtime_context
from keeya_api.infra.ocr_prompt_reference import (
    resolve_ocr_prompt_reference,
    resolve_ocr_prompt_runtime,
)
from keeya_api.infra.prompt_layers.module_policy import build_l6_module_policy


def test_build_l6_module_policy_ocr_returns_route_boundary() -> None:
    # L6 只描述模块路由边界，不承接 OCR 字段抽取本身；测试
    # 守住“触发 Tool、解释状态、不自行抽字段”的提示词职责边界。
    """
    测试说明：
    测试场景标识：
    test_build_l6_module_policy_ocr_returns_route_boundary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = build_l6_module_policy("ocr")

    assert "L6 Module Policy" in prompt_layer
    assert "module_hint=ocr" in prompt_layer
    assert "OCR 模块路由边界" in prompt_layer
    assert "触发 OCR Tool" in prompt_layer
    assert "不自行抽字段" in prompt_layer


def test_build_l6_module_policy_includes_manifest_purpose_when_provided() -> None:
    # OCR runtime 传入 manifest purpose 后，L6 必须把该 purpose
    # 作为派生来源写入策略段；这样模块边界跟随 manifest，而不是复制 prompt body。
    """
    测试说明：
    测试场景标识：
    test_build_l6_module_policy_includes_manifest_purpose_when_provided
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    purpose = (
        "Extract structured OCR fields from a source file without inventing "
        "missing financial facts."
    )

    prompt_layer = build_l6_module_policy("ocr", purpose=purpose)

    assert f"manifest_purpose={purpose}" in prompt_layer
    assert "从 manifest purpose 派生模块路由边界" in prompt_layer


@pytest.mark.parametrize(
    ("module_hint", "expected_boundary"),
    (
        ("ocr", "触发 OCR Tool"),
        ("reconciliation", "触发对账 Tool"),
        ("approval", "引导审批动作"),
        ("approvals", "引导审批动作"),
        ("reporting", "触发报表 Tool"),
        ("reports", "触发报表 Tool"),
        ("analysis", "触发受控数据查询 Tool"),
        ("forecast", "不自行计算"),
    ),
)
def test_build_l6_module_policy_covers_prd_modules(
    module_hint: str,
    expected_boundary: str,
) -> None:
    # PRD 07 §7.9 的 module_tool_policy 同时覆盖 canonical
    # module_hint 和现有 manifest/registry 的少量别名；别名只影响文案归一，不改 registry。
    """
    测试说明：
    测试场景标识：
    test_build_l6_module_policy_covers_prd_modules
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    prompt_layer = build_l6_module_policy(module_hint)

    assert expected_boundary in prompt_layer


def test_build_l6_module_policy_rejects_unknown_module() -> None:
    # 未知 module_hint 不能拼出泛化策略，否则模型会在没有
    # manifest-backed 模块边界时继续路由，扩大 Tool 选择面。
    """
    测试说明：
    测试场景标识：
    test_build_l6_module_policy_rejects_unknown_module
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="unsupported prompt module_hint: payroll"):
        build_l6_module_policy("payroll")


def test_ocr_prompt_runtime_derives_l6_from_manifest_purpose() -> None:
    # 该测试串起 manifest reference 与 runtime layer，确保 L6
    # 使用 `prompt_reference.purpose` 派生，而不是硬编码替代 OCR manifest。
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_runtime_derives_l6_from_manifest_purpose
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
    prompt_reference = resolve_ocr_prompt_reference(
        "ocr.parse_invoice_document",
        role="finance",
        channel="desktop",
    )

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=runtime_context,
    )

    assert "l6_module_policy" in prompt_runtime.layers
    assert (
        f"manifest_purpose={prompt_reference.purpose}"
        in prompt_runtime.layers["l6_module_policy"]
    )
    assert "module_hint=ocr" in prompt_runtime.layers["l6_module_policy"]
