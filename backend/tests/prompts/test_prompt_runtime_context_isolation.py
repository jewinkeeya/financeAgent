from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import pytest

from keeya_api.application.ocr_runtime import (
    InvalidBankStatementRuntimeContextError,
    InvalidOcrRuntimeContextError,
    build_bank_statement_runtime_context,
    build_ocr_runtime_context,
)
from keeya_api.infra.ocr_prompt_reference import (
    InvalidOcrPromptContextError,
    ManifestBackedPromptRuntimeBuilder,
    PromptRuntimeSection,
    resolve_ocr_prompt_reference,
    resolve_ocr_prompt_runtime,
)
from keeya_contracts.prompts import PromptRuntimeReferenceContract
from keeya_contracts.shared import OcrRuntimeContextContract
from keeya_domain import (
    Channel,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
APPROVAL_PROMPT_ROOT = BACKEND_ROOT / "prompts/tasks/approvals"
APPROVAL_MANIFEST_PATH = APPROVAL_PROMPT_ROOT / "manifest.json"
FIXTURE_ROOT = BACKEND_ROOT / "tests/fixtures/prompts/ocr"


@dataclass(frozen=True, slots=True)
class _OwnerTeamBotRuntimeContext:
    role: str
    channel: str
    locale: str
    decision_required: str
    high_risk: str


def _load_fixture(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def _load_case_fixtures(case_kind: str) -> list[dict[str, object]]:
    fixtures = [_load_fixture(path) for path in sorted(FIXTURE_ROOT.glob("*.json"))]
    return [fixture for fixture in fixtures if fixture["case_kind"] == case_kind]


def _build_runtime_context_from_fixture(
    fixture: dict[str, object],
) -> OcrRuntimeContextContract:
    runtime_context = cast(dict[str, str], fixture["runtime_context"])
    prompt_id = str(fixture["prompt_id"])

    # fixture helper 必须跟 benchmark runner 一致，按 prompt_id 命中真实 builder。
    # 否则 bank statement 的 source_channel 守卫会被 OCR 通用 builder 短路，
    # 测试就无法覆盖 reviewer 指出的真实生产路径缺口。
    if prompt_id == "ocr.parse_bank_statement":
        operation = runtime_context.get("operation", "parse_bank_statement")
        return build_bank_statement_runtime_context(
            actor_id=runtime_context["actor_id"],
            role=str(fixture["role"]),
            channel=str(fixture["channel"]),
            source_channel=runtime_context["source_channel"],
            locale=runtime_context["locale"],
            company_id=runtime_context["company_id"],
            operation=cast(
                Literal["parse_bank_statement"],
                operation,
            ),
        )

    operation = runtime_context.get("operation", "parse_invoice_document")
    return build_ocr_runtime_context(
        actor_id=runtime_context["actor_id"],
        role=str(fixture["role"]),
        channel=str(fixture["channel"]),
        source_channel=runtime_context["source_channel"],
        locale=runtime_context["locale"],
        company_id=runtime_context["company_id"],
        operation=cast(
            Literal["parse_invoice_document", "confirm_parsed_fields"],
            operation,
        ),
    )


def _build_owner_team_bot_loader() -> (
    ManifestBackedPromptRuntimeBuilder[_OwnerTeamBotRuntimeContext]
):
    return ManifestBackedPromptRuntimeBuilder[_OwnerTeamBotRuntimeContext](
        manifest_path=APPROVAL_MANIFEST_PATH,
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


@pytest.mark.parametrize(
    "fixture",
    _load_case_fixtures("runtime_layers"),
    ids=lambda fixture: str(fixture["sample_id"]),
)
def test_runtime_layers_match_shared_prompt_fixtures(
    fixture: dict[str, object],
) -> None:
    # 这里专门守 L4/L8/L9 运行时拼装，不再重复断言 prompt body，
    # 这样一旦某层注入缺失，失败会直接定位到 runtime layer，而不是被 markdown 关键词测试掩盖。
    """
    测试说明：
    测试场景标识：
    test_runtime_layers_match_shared_prompt_fixtures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = _build_runtime_context_from_fixture(fixture)
    prompt_runtime = resolve_ocr_prompt_runtime(
        str(fixture["prompt_id"]),
        runtime_context=runtime_context,
    )

    for layer_name, expected_keywords in cast(
        dict[str, list[str]],
        fixture["expected_layers"],
    ).items():
        runtime_layer = prompt_runtime.layers[layer_name]
        for keyword in expected_keywords:
            assert keyword in runtime_layer

    for keyword in cast(list[str], fixture["expected_assembled_keywords"]):
        assert keyword in prompt_runtime.assembled_prompt


@pytest.mark.parametrize(
    "fixture",
    _load_case_fixtures("invalid_context_guard"),
    ids=lambda fixture: str(fixture["sample_id"]),
)
def test_invalid_context_guards_match_shared_prompt_fixtures(
    fixture: dict[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_invalid_context_guards_match_shared_prompt_fixtures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    expected_exception_type = str(fixture["expected_exception_type"])
    expected_message_fragment = str(fixture["expected_message_fragment"])
    guard_target = str(fixture["guard_target"])

    if guard_target == "resolve_ocr_prompt_reference":
        with pytest.raises(InvalidOcrPromptContextError) as exc:
            resolve_ocr_prompt_reference(
                str(fixture["prompt_id"]),
                role=str(fixture["role"]),
                channel=str(fixture["channel"]),
            )
        assert type(exc.value).__name__ == expected_exception_type
        assert expected_message_fragment in str(exc.value)
        return

    if guard_target == "build_ocr_runtime_context":
        with pytest.raises(InvalidOcrRuntimeContextError) as runtime_context_exc:
            _build_runtime_context_from_fixture(fixture)
        assert type(runtime_context_exc.value).__name__ == expected_exception_type
        assert expected_message_fragment in str(runtime_context_exc.value)
        return

    if guard_target == "build_bank_statement_runtime_context":
        with pytest.raises(
            InvalidBankStatementRuntimeContextError
        ) as bank_statement_runtime_context_exc:
            _build_runtime_context_from_fixture(fixture)
        assert (
            type(bank_statement_runtime_context_exc.value).__name__
            == expected_exception_type
        )
        assert expected_message_fragment in str(bank_statement_runtime_context_exc.value)
        return

    runtime_context = _build_runtime_context_from_fixture(fixture)
    overridden_context = runtime_context.model_copy(
        update=cast(dict[str, object], fixture["runtime_overrides"])
    )
    with pytest.raises(InvalidOcrPromptContextError) as exc:
        resolve_ocr_prompt_runtime(
            str(fixture["prompt_id"]),
            runtime_context=overridden_context,
        )
    assert type(exc.value).__name__ == expected_exception_type
    assert expected_message_fragment in str(exc.value)


def test_owner_team_bot_runtime_keeps_decision_contract_and_high_risk_advice() -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_runtime_keeps_decision_contract_and_high_risk_advice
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

    assert "supported_contexts=owner:team_bot,department_head:team_bot" in prompt_runtime.layers[
        "l4_route_constraints"
    ]
    assert "decision_required=yes" in prompt_runtime.layers["l8_runtime_context"]
    assert "高风险事项" in prompt_runtime.prompt_text
    assert "建议先打开桌面端查看完整信息再决策" in prompt_runtime.assembled_prompt


@pytest.mark.parametrize(
    ("role", "channel"),
    (
        ("owner", "desktop"),
        ("finance", "team_bot"),
    ),
)
def test_owner_team_bot_loader_rejects_non_owner_team_bot_routes(
    role: str,
    channel: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_owner_team_bot_loader_rejects_non_owner_team_bot_routes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    builder = _build_owner_team_bot_loader()

    with pytest.raises(InvalidOcrPromptContextError) as exc:
        builder.resolve_prompt_reference(
            "approval.owner_team_bot_decision",
            role=role,
            channel=channel,
        )

    assert str(exc.value) == (
        "prompt_id approval.owner_team_bot_decision does not support role/channel "
        f"context: {role} + {channel}"
    )
