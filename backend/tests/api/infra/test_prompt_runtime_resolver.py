from __future__ import annotations

from pathlib import Path

from keeya_api.infra.prompt_runtime_resolver import resolve_prompt_runtime
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    Channel,
    DesktopSurface,
    SourceChannel,
    TaskState,
    VerificationStatus,
)


def _runtime_context(
    *,
    module_hint: str = "reconciliation",
    role: str = "finance",
    channel: Channel = Channel.DESKTOP,
) -> OcrRuntimeContextContract:
    return OcrRuntimeContextContract(
        actor_id=f"user_{role}_1",
        company_id="company_demo",
        role=role,
        channel=channel,
        source_channel=SourceChannel(channel.value),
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
        ],
    )


def test_non_ocr_resolver_injects_l2_l3_l7_in_prd_order_without_empty_l10() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_resolver_injects_l2_l3_l7_in_prd_order_without_empty_l10
    守护非 OCR resolver 的 system prompt 层顺序：无 prompt_id 时必须由显式
    selector 选择 route，并按 PRD 07 输出 L1-L9；L10 空摘要时不注入。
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
    assert "不提供法律、税务合规或投资建议" in result.layers[
        "l2_financial_guardrail"
    ]
    assert "欧盟 GDPR" in result.layers["l2_financial_guardrail"]
    assert "欧洲中小企业" in result.layers["l2_financial_guardrail"]
    assert "task_kind=reconciliation" in result.layers["l3_output_contract"]
    assert "match_invoice" in result.layers["l7_tool_policy"]
    assert "l10_memory_summary" not in result.layers
    assert "<l5_channel_policy>" in result.assembled_prompt
    assert "<l6_module_policy>" in result.assembled_prompt
    assert "\n\n\n" not in result.assembled_prompt


def test_non_ocr_resolver_injects_truncated_redacted_l10_memory_summary() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_resolver_injects_truncated_redacted_l10_memory_summary
    确认 L10 只消费短时记忆输出的 correction_memory_summary，且注入前会截断、
    脱敏并过滤原始交易明细，避免把 PII 或业务原始数据塞进 system prompt。
    """
    result = resolve_prompt_runtime(
        "analysis",
        "finance",
        "desktop",
        _runtime_context(module_hint="analysis"),
        intent="analysis",
        tool_request="nl_query",
        memory_payload={
            "correction_memory_summary": (
                "分类修正：Acme Cloud 以后默认走 software subscriptions。 "
                "raw_transaction={\"iban\":\"FR7630006000011234567890189\","
                "\"email\":\"finance@example.test\",\"amount\":\"123456789\"} "
                + "补充说明：" * 80
            )
        },
    )

    assert result.ok is True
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
    memory_layer = result.layers["l10_memory_summary"]
    assert "classification correction memory" in memory_layer
    assert "Acme Cloud" in memory_layer
    assert "raw_transaction" not in memory_layer
    assert "finance@example.test" not in memory_layer
    assert "FR7630006000011234567890189" not in memory_layer
    assert "123456789" not in memory_layer
    assert "[redacted" in memory_layer
    assert "..." in memory_layer
    assert result.assembled_prompt.index("<l10_memory_summary>") < result.assembled_prompt.index(
        "# Analysis NL Query Route Prompt"
    )


def test_non_ocr_resolver_fails_closed_for_missing_runtime_layer_ref(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_resolver_fails_closed_for_missing_runtime_layer_ref
    registry-level layer_refs 是非 OCR runtime 的 source of truth；缺少任一
    必需层时 resolver 必须 fail closed，而不是拼出缺安全层的 prompt。
    """
    from keeya_api.infra.prompt_runtime_registry import (
        PromptLayerRef,
        PromptRuntimeManifestRegistration,
        PromptRuntimeRegistry,
    )

    manifest_path = (
        Path(__file__).resolve().parents[3]
        / "prompts/tasks/reconciliation/manifest.json"
    )
    registry = PromptRuntimeRegistry(
        registrations=(
            PromptRuntimeManifestRegistration(
                module_hint="reconciliation",
                manifest_path=manifest_path,
                layer_refs=(
                    PromptLayerRef(
                        layer_name="l2_financial_guardrail",
                        path=tmp_path / "l2_financial_guardrail.md",
                    ),
                ),
            ),
        )
    )
    (tmp_path / "l2_financial_guardrail.md").write_text("L2", encoding="utf-8")

    result = resolve_prompt_runtime(
        "reconciliation",
        "finance",
        "desktop",
        _runtime_context(module_hint="reconciliation"),
        registry=registry,
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "layer_ref_mismatch"
    assert "l3_output_contract" in result.error.message
