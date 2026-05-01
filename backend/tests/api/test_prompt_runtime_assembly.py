from __future__ import annotations

from pathlib import Path

import pytest

from keeya_api.application import prompt_dispatch
from keeya_api.application.prompt_dispatch import (
    build_prompt_selection_evidence,
    dispatch_tools,
)
from keeya_api.infra.prompt_runtime_registry import PROMPT_LAYER_ROOT
from keeya_api.infra.prompt_runtime_resolver import resolve_prompt_runtime
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    Channel,
    DesktopSurface,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)


def _runtime_context(module_hint: str = "reconciliation") -> OcrRuntimeContextContract:
    # 中文注释：测试只构造 prompt runtime 所需的最小上下文，不代表真实
    # Tool 执行、租户校验或业务结果已经可信。
    return OcrRuntimeContextContract(
        actor_id="user_finance_1",
        company_id="company_demo",
        role="finance",
        channel=Channel.DESKTOP,
        source_channel=SourceChannel.DESKTOP,
        locale="fr-FR",
        module_hint=module_hint,
        desktop_surface=DesktopSurface.REPORT_CENTER,
        team_bot_mode=None,
        surface=DesktopSurface.REPORT_CENTER.value,
        mode=None,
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
        ],
    )


def test_prd07_non_ocr_layer_files_exist_with_required_placeholders() -> None:
    """
    测试说明：
    测试场景标识：
    test_prd07_non_ocr_layer_files_exist_with_required_placeholders
    PRD 07 要求 L1-L10 层文件/模板可追溯；本测试守住新增非 OCR
    layer 文件和 L8/L9 动态变量占位符。
    """
    expected_files = {
        "l1_base_policy.md",
        "l2_financial_guardrail.md",
        "l3_output_contract.md",
        "l4_role_policy.md",
        "l5_channel_policy.md",
        "l6_module_policy.md",
        "l7_tool_policy.md",
        "l8_runtime_context.md",
        "l9_task_verifier.md",
        "l10_memory_summary.md",
    }

    for file_name in expected_files:
        assert (Path(PROMPT_LAYER_ROOT) / file_name).exists()

    l8 = (Path(PROMPT_LAYER_ROOT) / "l8_runtime_context.md").read_text(encoding="utf-8")
    for placeholder in (
        "{{company_id}}",
        "{{locale}}",
        "{{current_page}}",
        "{{module_hint}}",
        "{{data_status_summary}}",
        "{{active_job_summary}}",
        "{{latest_verification_status}}",
    ):
        assert placeholder in l8

    l9 = (Path(PROMPT_LAYER_ROOT) / "l9_task_verifier.md").read_text(encoding="utf-8")
    for placeholder in (
        "{{task_state}}",
        "{{verification_status}}",
        "{{risk_summary}}",
        "{{required_action_type}}",
        "{{verifier_evidence_refs}}",
    ):
        assert placeholder in l9


def test_prd07_layer_templates_have_required_policy_depth() -> None:
    """L1/L4/L5/L6/L8/L9 共享层必须承载 PRD 07 明确规则，而不是短占位。"""

    layer_root = Path(PROMPT_LAYER_ROOT)
    l1 = (layer_root / "l1_base_policy.md").read_text(encoding="utf-8")
    l4 = (layer_root / "l4_role_policy.md").read_text(encoding="utf-8")
    l5 = (layer_root / "l5_channel_policy.md").read_text(encoding="utf-8")
    l6 = (layer_root / "l6_module_policy.md").read_text(encoding="utf-8")
    l8 = (layer_root / "l8_runtime_context.md").read_text(encoding="utf-8")
    l9 = (layer_root / "l9_task_verifier.md").read_text(encoding="utf-8")

    assert len([line for line in l1.splitlines() if line.strip()]) >= 20
    assert "Tool 优先" in l1
    assert "allowed_actions" in l1
    assert "信息不足" in l1
    assert "employee 不得发起报表/分类最终决策" in l4
    assert "owner 默认 team_bot 轻量视图" in l4
    assert "team_bot 轻动作白名单" in l5
    assert "desktop 复杂动作白名单" in l5
    assert "相同任务上的展示差异" in l5
    assert "negative_examples" in l6
    assert "analysis 不能在 tool 调用前写数字" in l6
    assert "forecast 不能包装成 nl_query" in l6
    assert "active_job_summary" in l8
    assert "latest_verification_status" in l8
    assert "verifier_evidence_refs" in l9


def test_non_ocr_runtime_assembles_l1_to_l10_without_key_error() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_runtime_assembles_l1_to_l10_without_key_error
    有安全短记忆摘要时，非 OCR runtime 必须按 L1-L10 顺序装配并追加
    prompt body；不能缺 L5/L6 或把 L4/L5/L6 合并回旧层。
    """
    result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        _runtime_context(),
        intent="classification",
        tool_request="classify_transactions",
        memory_payload={"correction_memory_summary": "Acme Cloud -> 6135"},
    )

    assert result.ok is True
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
        "l10_memory_summary",
        "prompt_body",
    )
    assert "allowed_functions=classify_transactions" in result.layers["l7_tool_policy"]
    assert "L8 Runtime Context Template" in result.layers["l8_runtime_context"]
    assert "L9 Task And Verification Template" in result.layers["l9_task_verification"]
    assert "{{" not in result.assembled_prompt
    assert "}}" not in result.assembled_prompt
    assert "correction_memory_summary=Acme Cloud -> 6135" in result.layers[
        "l10_memory_summary"
    ]


def test_l8_l9_runtime_context_uses_structured_fields_and_falls_back_to_unknown() -> None:
    """
    测试说明：
    测试场景标识：
    test_l8_l9_runtime_context_uses_structured_fields_and_falls_back_to_unknown
    L8 业务上下文（company_name / accounting_standard / base_currency / tax_jurisdiction /
    data_status_summary）和 L9 任务/验证字段（verifier_required / verification_summary /
    evidence_refs）必须从结构化 runtime context 注入；缺失时显式 fallback 到 `unknown`
    或 `[]`，不允许由 prompt 层从聊天历史或页面缓存推断。
    """
    base = _runtime_context()
    populated_context = base.model_copy(
        update={
            "company_name": "Acme SAS",
            "accounting_standard": "PCG_2026",
            "base_currency": "EUR",
            "tax_jurisdiction": "FR",
            "data_status_summary": "transactions=42; pending=3",
            "verifier_required": True,
            "verification_summary": "WARN: missing core field amount_ttc",
            "evidence_refs": ["ev_001", "ev_002"],
        }
    )

    populated_result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        populated_context,
        intent="classification",
        tool_request="classify_transactions",
    )

    assert populated_result.ok is True
    assert populated_result.prompt_runtime is not None

    populated_l8 = populated_result.layers["l8_runtime_context"]
    populated_l9 = populated_result.layers["l9_task_verification"]

    # L8 业务上下文：company_name / accounting_standard / currency 必须来自 contract，
    # 不再硬编码 unknown；data_status_summary 也按 runtime 注入展示。
    assert "company_name=Acme SAS" in populated_l8
    assert "accounting_standard=PCG_2026" in populated_l8
    assert "currency=EUR" in populated_l8
    assert "data_status_summary=transactions=42; pending=3" in populated_l8

    # L9 任务/验证：verifier_required / verification_summary / verifier_evidence_refs
    # 必须从 contract 注入，evidence_refs 列表渲染为逗号分隔字符串。
    assert "verifier_required=true" in populated_l9
    assert "verification_summary=WARN: missing core field amount_ttc" in populated_l9
    assert "verifier_evidence_refs=ev_001,ev_002" in populated_l9

    # 缺失场景：默认构造的 runtime context 没有 L8/L9 业务上下文字段，
    # prompt layer 必须 fallback unknown / 空集合，不能默默渲染 null 或编造默认值。
    missing_result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        base,
        intent="classification",
        tool_request="classify_transactions",
    )

    assert missing_result.ok is True
    missing_l8 = missing_result.layers["l8_runtime_context"]
    missing_l9 = missing_result.layers["l9_task_verification"]

    assert "company_name=unknown" in missing_l8
    assert "accounting_standard=unknown" in missing_l8
    assert "currency=unknown" in missing_l8
    assert "data_status_summary=unknown" in missing_l8
    assert "verifier_required=unknown" in missing_l9
    assert "verification_summary=unknown" in missing_l9
    assert "verifier_evidence_refs=[]" in missing_l9


def test_l6_module_policy_template_covers_prd07_modules() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_module_policy_template_covers_prd07_modules
    L6 文件必须覆盖模块路由边界，尤其 analysis 与公开版 forecast
    fail-closed 的边界，避免 NL2SQL 被误用为测算。
    """
    l6 = (Path(PROMPT_LAYER_ROOT) / "l6_module_policy.md").read_text(encoding="utf-8")
    for module_hint in (
        "ocr",
        "approval",
        "reporting",
        "analysis",
        "reconciliation",
        "forecast",
        "general",
    ):
        assert module_hint in l6
    assert "analysis must not generate inline numbers" in l6
    assert "forecast is not included in this public distribution" in l6
    assert "nl_query" in l6


@pytest.mark.parametrize(
    ("intent", "tool_request", "expected_prompt_id"),
    (
        ("reconciliation", "match_invoice", "reconciliation.match_invoice"),
        ("classification", "classify_transactions", "reconciliation.classify_transactions"),
        ("classification", "update_classification", "reconciliation.update_classification"),
    ),
)
def test_reconciliation_selector_routes_each_tool_to_its_prompt(
    intent: str,
    tool_request: str,
    expected_prompt_id: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_reconciliation_selector_routes_each_tool_to_its_prompt
    同一 manifest 内三条 reconciliation/classification route 必须各自命中
    正确 prompt 与 L7 allowlist。
    """
    result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        _runtime_context(),
        intent=intent,
        tool_request=tool_request,
    )

    assert result.ok is True
    assert result.prompt_runtime is not None
    assert result.prompt_runtime.prompt_id == expected_prompt_id
    assert result.tool_policy is not None
    assert result.tool_policy.allowed_functions == (tool_request,)


def test_prompt_selection_evidence_contains_hash_policy_and_no_prompt_text() -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_selection_evidence_contains_hash_policy_and_no_prompt_text
    Copilot/Main Chat 使用的 evidence 是诊断链，不允许把完整 system prompt
    或 prompt body 泄露到响应/日志载荷。
    """
    evidence = build_prompt_selection_evidence(
        module_hint="reports",
        role="finance",
        channel="desktop",
        runtime_context=_runtime_context(module_hint="reports"),
        intent="report",
        tool_request="generate_report",
    )

    assert evidence["status"] == "selected"
    assert evidence["prompt_id"] == "reporting.generate_report"
    assert evidence["prompt_version"] == "2026-04-16.v1"
    assert evidence["module_hint"] == "reports"
    assert evidence["role"] == "finance"
    assert evidence["channel"] == "desktop"
    assert str(evidence["layer_hash"]).startswith("sha256:")
    assert evidence["content_hash"] == evidence["layer_hash"]
    assert evidence["hash_schema_version"] == "prompt_selection_evidence.v1"
    assert evidence["layer_order"] == [
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verification",
    ]
    assert evidence["tool_policy"] == {
        "prompt_id": "reporting.generate_report",
        "route_kind": "report",
        "allowed_functions": ["generate_report"],
        "default_deny": True,
    }
    assert evidence["tool_allowlist"] == ["generate_report"]
    assert evidence["tools_injected"] == ["generate_report"]
    assert evidence["selection_basis"] == {
        "intent": "report",
        "tool_request": "generate_report",
        "module_hint": "reports",
        "reason_code": "selector_matched",
    }
    assert "assembled_prompt" not in evidence
    assert "prompt_body" not in evidence


def test_prompt_selection_evidence_hash_is_stable_and_omits_raw_payload() -> None:
    """evidence hash 只使用已组装的脱敏层内容，同一输入必须稳定。"""

    memory_payload = {
        "correction_memory_summary": (
            "Acme Cloud -> software subscriptions. "
            "raw_transaction=merchant Hidden SA amount 42.00 "
            "finance@example.test FR7630006000011234567890189"
        )
    }
    first = build_prompt_selection_evidence(
        module_hint="analysis",
        role="finance",
        channel="desktop",
        runtime_context=_runtime_context(module_hint="analysis"),
        intent="analysis",
        tool_request="nl_query",
        memory_payload=memory_payload,
    )
    second = build_prompt_selection_evidence(
        module_hint="analysis",
        role="finance",
        channel="desktop",
        runtime_context=_runtime_context(module_hint="analysis"),
        intent="analysis",
        tool_request="nl_query",
        memory_payload=dict(memory_payload),
    )

    assert first["content_hash"] == second["content_hash"]
    serialized = str(first)
    assert "assembled_prompt" not in serialized
    assert "prompt_body" not in serialized
    assert "raw_transaction" not in serialized
    assert "Hidden SA" not in serialized
    assert "42.00" not in serialized
    assert "finance@example.test" not in serialized


def test_dispatch_tools_filters_schema_to_selected_l7_allowlist() -> None:
    """chat 端和 dispatch 端共用 schema 源，但最终注入必须服从 L7 allowlist。"""

    result = resolve_prompt_runtime(
        "approvals",
        "owner",
        "team_bot",
        OcrRuntimeContextContract(
            actor_id="user_owner_1",
            company_id="company_demo",
            role="owner",
            channel=Channel.TEAM_BOT,
            source_channel=SourceChannel.TEAM_BOT,
            locale="fr-FR",
            module_hint="approvals",
            desktop_surface=None,
            team_bot_mode=TeamBotMode.APPROVAL_NOTICE,
            surface=None,
            mode=TeamBotMode.APPROVAL_NOTICE.value,
            task_state=TaskState.PENDING,
            verification_status=VerificationStatus.PENDING,
            requires_user_action_type=None,
            allowed_actions=["approval.decide"],
        ),
        intent="approval",
        tool_request="approve_request",
    )

    assert result.ok is True
    assert result.tool_policy is not None
    dispatched = dispatch_tools("approvals", tool_policy=result.tool_policy)
    assert dispatched.names == [
        "approve_request",
        "reject_request",
        "return_for_supplement",
    ]
    assert dispatched.tool_allowlist == dispatched.names


def test_dispatch_tools_defaults_general_and_forecast_to_empty_allowlist() -> None:
    """无明确 module_hint 时必须走 general 空工具集，forecast 也不得借用 analysis。"""

    assert dispatch_tools(None).names == []
    assert dispatch_tools("general").names == []
    assert dispatch_tools("forecast").names == []


def test_prompt_dispatch_module_stays_side_effect_free() -> None:
    """prompt_dispatch 只能做只读解析/evidence/schema 过滤，不能隐藏 worker 执行。"""

    source = Path(prompt_dispatch.__file__).read_text(encoding="utf-8")

    assert "keeya_worker.runtime" not in source
    assert "process_queued_ocr_job" not in source
    assert "process_queued_bank_statement_job" not in source
