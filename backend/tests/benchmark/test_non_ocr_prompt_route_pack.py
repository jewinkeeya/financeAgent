from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict, cast

from keeya_api.infra.prompt_runtime_registry import DEFAULT_PROMPT_RUNTIME_REGISTRY
from keeya_api.infra.prompt_runtime_resolver import resolve_prompt_runtime
from keeya_contracts.prompts import PromptManifestContract
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    Channel,
    DesktopSurface,
    SourceChannel,
    TaskState,
    TeamBotMode,
    VerificationStatus,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = BACKEND_ROOT / "tests/fixtures/prompts/non_ocr_route_pack"
MODULE_HINT_BY_PROMPT_PREFIX = {
    "reconciliation": "reconciliation",
    "approval": "approvals",
    "reporting": "reports",
    "analysis": "analysis",
}


class PromptExpectation(TypedDict):
    prompt_id: str
    prompt_version: str
    manifest_path: str
    prompt_path: str
    module_hint: str
    supported_contexts: list[str]


def _load_reference_expectations() -> list[PromptExpectation]:
    # benchmark 侧测试复用离线 route pack fixture 作为期望源。
    # 这里仍调用生产 resolver，确保 fixture 不会绕开真实 manifest registry。
    payload = json.loads(
        (FIXTURE_ROOT / "reference_metadata.json").read_text(encoding="utf-8")
    )
    return cast(list[PromptExpectation], payload["expectations"])


def _runtime_context(
    *,
    module_hint: str,
    role: str = "finance",
    channel: Channel = Channel.DESKTOP,
) -> OcrRuntimeContextContract:
    is_desktop = channel is Channel.DESKTOP
    return OcrRuntimeContextContract(
        actor_id=f"user_{role}_benchmark",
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


def _module_hint_for_prompt_id(prompt_id: str) -> str:
    prompt_prefix = prompt_id.split(".", maxsplit=1)[0]
    return MODULE_HINT_BY_PROMPT_PREFIX[prompt_prefix]


def test_non_ocr_route_pack_manifest_entries_resolve_through_registry() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_route_pack_manifest_entries_resolve_through_registry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for expectation in _load_reference_expectations():
        module_hint = _module_hint_for_prompt_id(expectation["prompt_id"])
        result = resolve_prompt_runtime(
            module_hint,
            "finance",
            "desktop",
            _runtime_context(module_hint=module_hint),
            prompt_id=expectation["prompt_id"],
        )

        assert result.ok is True
        assert result.prompt_runtime is not None
        assert result.prompt_runtime.prompt_id == expectation["prompt_id"]
        assert result.prompt_runtime.prompt_version == expectation["prompt_version"]
        assert result.prompt_runtime.prompt_path == expectation["prompt_path"]


def test_non_ocr_route_pack_registry_does_not_register_ocr_manifest() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_route_pack_registry_does_not_register_ocr_manifest
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert "ocr" not in DEFAULT_PROMPT_RUNTIME_REGISTRY.module_hints
    assert DEFAULT_PROMPT_RUNTIME_REGISTRY.resolve_or_none("ocr") is None


def test_non_ocr_route_pack_manifests_remain_contract_parseable() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_route_pack_manifests_remain_contract_parseable
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for registration in DEFAULT_PROMPT_RUNTIME_REGISTRY.registrations:
        payload = json.loads(registration.manifest_path.read_text(encoding="utf-8"))
        manifest = PromptManifestContract.model_validate({"prompts": payload["prompts"]})

        assert manifest.prompts
        assert all(prompt.module_hint != "ocr" for prompt in manifest.prompts)


def test_non_ocr_prompt_pack_l1_to_l10_and_tool_allowlists_cover_each_module() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_pack_l1_to_l10_and_tool_allowlists_cover_each_module
    Benchmark 侧必须覆盖每个非 OCR module 的 L1-L10 组装结果和 L7 tool
    allowlist，避免 dashboard 空数据掩盖 prompt pack 退化。
    """
    cases = (
        ("reconciliation", "finance", Channel.DESKTOP, "reconciliation", "match_invoice"),
        ("reconciliation", "finance", Channel.DESKTOP, "classification", "classify_transactions"),
        ("approvals", "owner", Channel.TEAM_BOT, "approval", "approve_request"),
        ("reports", "finance", Channel.DESKTOP, "report", "generate_report"),
        ("analysis", "finance", Channel.DESKTOP, "analysis", "nl_query"),
    )

    for module_hint, role, channel, intent, tool_request in cases:
        result = resolve_prompt_runtime(
            module_hint,
            role,
            channel.value,
            _runtime_context(module_hint=module_hint, role=role, channel=channel),
            intent=intent,
            tool_request=tool_request,
            memory_payload={"correction_memory_summary": "Allowed correction summary"},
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
        assert result.tool_policy is not None
        assert tool_request in result.tool_policy.allowed_functions
        assert f"allowed_functions={','.join(result.tool_policy.allowed_functions)}" in (
            result.layers["l7_tool_policy"]
        )
