from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast

import pytest

from keeya_api.infra.ocr_prompt_reference import (
    InvalidOcrPromptContextError,
    ManifestBackedPromptRuntimeBuilder,
    PromptRuntimeSection,
)
from keeya_contracts.prompts import (
    PromptManifestContract,
    PromptRuntimeReferenceContract,
)
from keeya_domain import Channel

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROMPT_ROOT = BACKEND_ROOT / "prompts/tasks/approvals"
MANIFEST_PATH = PROMPT_ROOT / "manifest.json"

ALLOWED_CONTEXTS = {
    ("owner", "team_bot"),
    ("department_head", "team_bot"),
}
EXPECTED_PROMPT_VERSIONS = {
    "approval.owner_team_bot_decision": "2026-04-15.v1",
}


class PromptContext(TypedDict):
    role: str
    channel: str


class PromptEntry(TypedDict):
    prompt_id: str
    prompt_version: str
    module_hint: str
    purpose: str
    path: str
    supported_role: list[str]
    supported_channel: list[str]
    supported_contexts: list[PromptContext]


class PromptManifest(TypedDict):
    prompts: list[PromptEntry]


@dataclass(frozen=True, slots=True)
class _OwnerTeamBotRuntimeContext:
    role: str
    channel: str
    locale: str
    decision_required: str
    high_risk: str


def _load_manifest() -> PromptManifest:
    payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return cast(PromptManifest, payload)


def _build_owner_team_bot_loader() -> (
    ManifestBackedPromptRuntimeBuilder[_OwnerTeamBotRuntimeContext]
):
    return ManifestBackedPromptRuntimeBuilder[_OwnerTeamBotRuntimeContext](
        manifest_path=MANIFEST_PATH,
        metadata_factory=lambda reference, runtime_context: PromptRuntimeReferenceContract(
            prompt_id=reference.prompt_id,
            prompt_version=reference.prompt_version,
            prompt_path=reference.path,
            module_hint=reference.module_hint,
            role=runtime_context.role,
            channel=Channel(runtime_context.channel),
        ),
        context_role_resolver=lambda runtime_context: runtime_context.role,
        context_channel_resolver=lambda runtime_context: runtime_context.channel,
        sections=(
            PromptRuntimeSection(
                key="route_constraints",
                layer_name="l4_route_constraints",
                outer_tag="l4_route_constraints",
                inner_tag="route_constraints",
                resolve_items=lambda reference, runtime_context: {
                    "module_hint": reference.module_hint,
                    "role": runtime_context.role,
                    "channel": runtime_context.channel,
                    "supported_contexts": ",".join(
                        f"{role}:{channel}"
                        for role, channel in reference.supported_contexts
                    ),
                },
            ),
            PromptRuntimeSection(
                key="runtime_context",
                layer_name="l8_runtime_context",
                outer_tag="l8_runtime_context",
                inner_tag="runtime_context",
                resolve_items=lambda _reference, runtime_context: {
                    "reply_locale": runtime_context.locale,
                    "decision_required": runtime_context.decision_required,
                    "high_risk": runtime_context.high_risk,
                },
            ),
        ),
    )


def test_owner_team_bot_prompt_pack_files_exist() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_prompt_pack_files_exist
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    prompts = manifest["prompts"]

    assert isinstance(prompts, list)
    assert len(prompts) == 1

    for prompt in prompts:
        path = PROMPT_ROOT / str(prompt["path"])
        assert path.exists()


def test_owner_team_bot_prompt_manifest_matches_shared_contract_schema() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_prompt_manifest_matches_shared_contract_schema
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = PromptManifestContract.model_validate({"prompts": _load_manifest()["prompts"]})

    assert len(manifest.prompts) == 1
    assert {prompt.prompt_id for prompt in manifest.prompts} == set(
        EXPECTED_PROMPT_VERSIONS
    )


def test_owner_team_bot_prompt_manifest_locks_supported_approver_contexts() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_prompt_manifest_locks_supported_approver_contexts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest()
    prompt = manifest["prompts"][0]

    assert prompt["prompt_version"] == EXPECTED_PROMPT_VERSIONS[prompt["prompt_id"]]
    assert prompt["module_hint"] == "approval"
    assert prompt["supported_role"] == ["owner", "department_head"]
    assert prompt["supported_channel"] == ["team_bot"]

    contexts = {
        (str(context["role"]), str(context["channel"]))
        for context in prompt["supported_contexts"]
    }
    assert contexts == ALLOWED_CONTEXTS


def test_owner_team_bot_prompt_contains_required_hard_constraints() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_prompt_contains_required_hard_constraints
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    contents = (PROMPT_ROOT / "owner_team_bot_decision.md").read_text(encoding="utf-8")

    for keyword in (
        "是否需要你决策",
        "打开桌面端查看详情",
        "建议先打开桌面端查看完整信息再决策",
        "仅 owner 可输出深链",
        "高风险事项",
    ):
        assert keyword in contents


def test_owner_team_bot_loader_resolves_runtime_for_supported_approvers() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_loader_resolves_runtime_for_supported_approvers
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    builder = _build_owner_team_bot_loader()
    runtime_context = _OwnerTeamBotRuntimeContext(
        role="owner",
        channel="team_bot",
        locale="zh-CN",
        decision_required="yes",
        high_risk="true",
    )

    prompt_runtime = builder.resolve_prompt_runtime(
        "approval.owner_team_bot_decision",
        runtime_context=runtime_context,
    )

    assert prompt_runtime.prompt_metadata.model_dump(mode="json") == {
        "prompt_id": "approval.owner_team_bot_decision",
        "prompt_version": "2026-04-15.v1",
        "prompt_path": "backend/prompts/tasks/approvals/owner_team_bot_decision.md",
        "module_hint": "approval",
        "role": "owner",
        "channel": "team_bot",
    }
    assert (
        "supported_contexts=owner:team_bot,department_head:team_bot"
        in prompt_runtime.layers["l4_route_constraints"]
    )
    assert "decision_required=yes" in prompt_runtime.layers["l8_runtime_context"]
    assert "high_risk=true" in prompt_runtime.layers["l8_runtime_context"]
    assert "是否需要你决策" in prompt_runtime.prompt_text
    assert "打开桌面端查看详情" in prompt_runtime.assembled_prompt


def test_owner_team_bot_loader_rejects_employee_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_loader_rejects_employee_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    builder = _build_owner_team_bot_loader()

    with pytest.raises(InvalidOcrPromptContextError) as exc:
        builder.resolve_prompt_reference(
            "approval.owner_team_bot_decision",
            role="employee",
            channel="team_bot",
        )

    assert str(exc.value) == (
        "prompt_id approval.owner_team_bot_decision does not support role/channel "
        "context: employee + team_bot"
    )


def test_owner_team_bot_loader_accepts_department_head_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_loader_accepts_department_head_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    builder = _build_owner_team_bot_loader()
    runtime_context = _OwnerTeamBotRuntimeContext(
        role="department_head",
        channel="team_bot",
        locale="zh-CN",
        decision_required="yes",
        high_risk="false",
    )

    prompt_runtime = builder.resolve_prompt_runtime(
        "approval.owner_team_bot_decision",
        runtime_context=runtime_context,
    )

    assert prompt_runtime.prompt_metadata.role == "department_head"
    assert (
        "supported_contexts=owner:team_bot,department_head:team_bot"
        in prompt_runtime.layers["l4_route_constraints"]
    )
