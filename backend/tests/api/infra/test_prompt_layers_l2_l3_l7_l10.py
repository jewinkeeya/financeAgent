from __future__ import annotations

import pytest

from keeya_api.infra.prompt_layers.l2_financial_guardrail import (
    build_l2_financial_guardrail_layer,
)
from keeya_api.infra.prompt_layers.l3_output_contract import (
    build_l3_output_contract_layer,
)
from keeya_api.infra.prompt_layers.l7_tool_policy import (
    ToolPolicyMismatch,
    build_l7_tool_policy_layer,
)
from keeya_api.infra.prompt_layers.l10_memory_summary import (
    build_l10_correction_memory_summary,
)
from keeya_api.infra.prompt_runtime_registry import PromptRuntimeToolPolicy
from keeya_skills.registry import list_functions


def test_l2_financial_guardrail_is_static_and_role_channel_independent(monkeypatch) -> None:
    """
    测试说明：
    测试场景标识：
    test_l2_financial_guardrail_is_static_and_role_channel_independent
    L2 是稳定前缀层，不依赖 role/channel/route；即使调用方没有角色信息，
    仍必须输出固定财务与合规边界。
    """
    monkeypatch.setattr(
        "keeya_api.infra.prompt_layers.l2_financial_guardrail.build_l2_financial_guardrail",
        lambda: "canonical L2: 不编造税率；不绕过 Verification。",
    )

    layer = build_l2_financial_guardrail_layer()

    assert "canonical L2" in layer
    assert "不提供法律、税务合规或投资建议" in layer
    assert "欧盟 GDPR" in layer
    assert "欧洲中小企业" in layer
    assert "不编造税率" in layer
    assert "{{" not in layer
    assert layer == build_l2_financial_guardrail_layer()


def test_l3_output_contract_switches_by_task_kind_without_fabricated_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_l3_output_contract_switches_by_task_kind_without_fabricated_fields
    L3 只能描述当前 task kind 已有工具结果的使用边界；未知 task kind 走保守
    最小契约，不泄漏未实现能力或虚构 schema 字段。
    """
    classification_layer = build_l3_output_contract_layer(
        prompt_id="reconciliation.classify_transactions",
        module_hint="reconciliation",
    )
    report_layer = build_l3_output_contract_layer(
        prompt_id="reporting.generate_report",
        module_hint="reporting",
    )
    unknown_layer = build_l3_output_contract_layer(
        prompt_id="demo.unknown",
        module_hint="demo",
    )

    assert "task_kind=classification" in classification_layer
    assert "classification candidates" in classification_layer
    assert "download_url" not in classification_layer
    assert "task_kind=report" in report_layer
    assert "report artifacts" in report_layer
    assert "pcg_account" not in report_layer
    assert "task_kind=general" in unknown_layer
    assert "conservative_minimum_contract" in unknown_layer


def test_l7_tool_policy_allows_only_registered_functions_and_deny_wins() -> None:
    """
    测试说明：
    测试场景标识：
    test_l7_tool_policy_allows_only_registered_functions_and_deny_wins
    L7 白名单必须与 keeya_skills registry 对齐；未知 function 或 allow/deny 冲突
    都必须 fail closed，避免 prompt 声称可调用不存在的工具。
    """
    registered_functions = set(list_functions())
    policy = PromptRuntimeToolPolicy(
        prompt_id="analysis.nl_query",
        route_kind="analysis",
        allowed_functions=("nl_query",),
        disabled_functions=("generate_report",),
    )

    layer = build_l7_tool_policy_layer(policy)

    assert "allowed_functions=nl_query" in layer
    assert "disabled_functions=generate_report" in layer
    assert "nl_query" in registered_functions

    with pytest.raises(ToolPolicyMismatch, match="unknown allowed function"):
        build_l7_tool_policy_layer(
            PromptRuntimeToolPolicy(
                prompt_id="analysis.fake",
                route_kind="analysis",
                allowed_functions=("missing_skill",),
                disabled_functions=(),
            )
        )
    with pytest.raises(ToolPolicyMismatch, match="also disabled"):
        build_l7_tool_policy_layer(
            PromptRuntimeToolPolicy(
                prompt_id="analysis.nl_query",
                route_kind="analysis",
                allowed_functions=("nl_query",),
                disabled_functions=("nl_query",),
            )
        )


def test_l10_correction_memory_summary_skips_empty_and_redacts_sensitive_text() -> None:
    """
    测试说明：
    测试场景标识：
    test_l10_correction_memory_summary_skips_empty_and_redacts_sensitive_text
    L10 只允许短摘要注入：空值返回 None，长文本截断，邮箱/IBAN/长编号/原始交易
    字段被过滤或脱敏。
    """
    assert build_l10_correction_memory_summary(None, max_chars=80) is None
    assert build_l10_correction_memory_summary({}, max_chars=80) is None
    assert (
        build_l10_correction_memory_summary(
            {"correction_memory_summary": "   "},
            max_chars=80,
        )
        is None
    )

    layer = build_l10_correction_memory_summary(
        {
            "correction_memory_summary": (
                "Vendor correction: Acme Cloud -> software subscriptions. "
                "raw_transaction=card 123456789 email finance@example.test "
                "IBAN FR7630006000011234567890189 "
                + "tail " * 40
            )
        },
        max_chars=120,
    )

    assert layer is not None
    assert len(layer) <= 120
    assert "Acme Cloud" in layer
    assert "raw_transaction" not in layer
    assert "finance@example.test" not in layer
    assert "FR7630006000011234567890189" not in layer
    assert "123456789" not in layer

    long_layer = build_l10_correction_memory_summary(
        {
            "correction_memory_summary": (
                "Vendor correction: Acme Cloud -> software subscriptions. "
                + "tail " * 40
            )
        },
        max_chars=80,
    )

    assert long_layer is not None
    assert len(long_layer) <= 80
    assert "Acme Cloud" in long_layer
    assert "..." in long_layer


def test_l10_correction_memory_summary_removes_raw_transaction_payload_shapes() -> None:
    """
    测试说明：
    测试场景标识：
    test_l10_correction_memory_summary_removes_raw_transaction_payload_shapes
    原始交易可能以数组 JSON 或散文式 key/value 出现在短时摘要中；L10 必须保守
    删除整段原始交易内容，不能留下 merchant/date/amount 等业务明细。
    """
    array_payload = build_l10_correction_memory_summary(
        {
            "correction_memory_summary": (
                "Keep rule: SaaS vendor aliases. "
                'raw_transactions=[{"date":"2026-01-01","merchant":"Acme SA",'
                '"amount":"42.00"}]'
            )
        },
        max_chars=240,
    )
    prose_payload = build_l10_correction_memory_summary(
        {
            "correction_memory_summary": (
                "Keep rule: Acme Cloud -> software subscriptions. "
                "raw_transaction=merchant Acme SA amount 42.00 date 2026-01-01"
            )
        },
        max_chars=240,
    )

    assert array_payload is not None
    assert "Keep rule" in array_payload
    assert "Acme SA" not in array_payload
    assert "42.00" not in array_payload
    assert "2026-01-01" not in array_payload
    assert "raw_transactions" not in array_payload
    assert "[redacted-raw-transaction]" in array_payload

    assert prose_payload is not None
    assert "Acme Cloud" in prose_payload
    assert "Acme SA" not in prose_payload
    assert "42.00" not in prose_payload
    assert "2026-01-01" not in prose_payload
    assert "raw_transaction" not in prose_payload
