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
REPO_ROOT = BACKEND_ROOT.parent
FIXTURE_ROOT = BACKEND_ROOT / "tests/fixtures/prompts/non_ocr_route_pack"
OCR_MANIFEST_PATH = BACKEND_ROOT / "prompts/tasks/ingestion/manifest.json"

VALID_CONTEXT = ("finance", "desktop")
INVALID_CONTEXTS = {
    ("employee", "desktop"),
    ("employee", "team_bot"),
    ("finance", "team_bot"),
    ("owner", "team_bot"),
    ("owner", "desktop"),
}


class PromptExpectation(TypedDict):
    prompt_id: str
    prompt_version: str
    manifest_path: str
    prompt_path: str
    module_hint: str
    supported_contexts: list[str]


@dataclass(frozen=True, slots=True)
class _NonOcrRuntimeContext:
    role: str
    channel: str
    locale: str
    company_id: str
    desktop_surface: str | None
    team_bot_mode: str | None
    allowed_actions: tuple[str, ...]
    task_state: str
    verification_status: str


def _load_fixture(file_name: str) -> dict[str, object]:
    payload = json.loads((FIXTURE_ROOT / file_name).read_text(encoding="utf-8"))
    return cast(dict[str, object], payload)


def _reference_expectations() -> dict[str, PromptExpectation]:
    fixture = _load_fixture("reference_metadata.json")
    expectations = cast(list[PromptExpectation], fixture["expectations"])
    return {expectation["prompt_id"]: expectation for expectation in expectations}


def _manifest_path_for(prompt_id: str) -> Path:
    return REPO_ROOT / _reference_expectations()[prompt_id]["manifest_path"]


def _prompt_path_for(prompt_id: str) -> Path:
    return REPO_ROOT / _reference_expectations()[prompt_id]["prompt_path"]


def _load_manifest_for(prompt_id: str) -> PromptManifestContract:
    return _load_prompt_manifest_contract(_manifest_path_for(prompt_id))


def _load_prompt_manifest_contract(manifest_path: Path) -> PromptManifestContract:
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    return PromptManifestContract.model_validate({"prompts": payload["prompts"]})


def _all_manifest_paths() -> list[Path]:
    return sorted(
        {
            REPO_ROOT / item["manifest_path"]
            for item in _reference_expectations().values()
        }
    )


def _build_runtime_context() -> _NonOcrRuntimeContext:
    runtime_fixture = _load_fixture("runtime_layers.json")
    raw_context = cast(dict[str, object], runtime_fixture["runtime_context"])
    return _NonOcrRuntimeContext(
        role=str(raw_context["role"]),
        channel=str(raw_context["channel"]),
        locale=str(raw_context["locale"]),
        company_id=str(raw_context["company_id"]),
        desktop_surface=cast(str | None, raw_context["desktop_surface"]),
        team_bot_mode=None,
        allowed_actions=tuple(cast(list[str], raw_context["allowed_actions"])),
        task_state=str(raw_context["task_state"]),
        verification_status=str(raw_context["verification_status"]),
    )


def _build_prompt_runtime_builder(
    manifest_path: Path,
) -> ManifestBackedPromptRuntimeBuilder[_NonOcrRuntimeContext]:
    # 非 OCR route pack 当前还没有生产 runtime 入口，本测试只复用现有
    # manifest-backed builder 来守护 manifest、role/channel 与分层注入不变量；
    # 这里不模拟真实 Tool dispatcher，也不代表真实权限、SQL 或租户安全已被覆盖。
    return ManifestBackedPromptRuntimeBuilder[_NonOcrRuntimeContext](
        manifest_path=manifest_path,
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
                    "prompt_id": reference.prompt_id,
                    "role": runtime_context.role,
                    "channel": runtime_context.channel,
                    "module_hint": reference.module_hint,
                    "supported_contexts": ",".join(
                        f"{role}:{channel}"
                        for role, channel in reference.supported_contexts
                    ),
                    "allowed_actions": ",".join(runtime_context.allowed_actions),
                    "route_policy": "finance_desktop_only",
                },
            ),
            PromptRuntimeSection(
                key="runtime_context",
                layer_name="l8_runtime_context",
                outer_tag="l8_runtime_context",
                inner_tag="runtime_context",
                resolve_items=_runtime_context_items,
            ),
            PromptRuntimeSection(
                key="task_verification",
                layer_name="l9_task_verification",
                outer_tag="l9_task_verification",
                inner_tag="task_verification",
                resolve_items=lambda _reference, runtime_context: {
                    "task_state": runtime_context.task_state,
                    "verification_status": runtime_context.verification_status,
                },
            ),
        ),
    )


def _runtime_context_items(
    _reference: object,
    runtime_context: _NonOcrRuntimeContext,
) -> dict[str, str]:
    # 这段测试 helper 专门守 desktop 与 Teams 注入隔离。
    # 合法 route 只有 finance+desktop，因此 L8 只能出现 desktop_surface；
    # 如果以后有人把 Teams 上下文塞进该 route，测试会在 route guard 处先失败。
    items = {
        "company_id": runtime_context.company_id,
        "locale": runtime_context.locale,
    }
    if runtime_context.channel == "desktop":
        items["desktop_surface"] = runtime_context.desktop_surface or "null"
        return items
    items["team_bot_mode"] = runtime_context.team_bot_mode or "null"
    return items


def test_non_ocr_prompt_pack_files_exist_and_match_manifest_contract() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_pack_files_exist_and_match_manifest_contract
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for manifest_path in _all_manifest_paths():
        manifest = _load_prompt_manifest_contract(manifest_path)
        assert manifest.prompts

        for prompt in manifest.prompts:
            prompt_path = (manifest_path.parent / prompt.path).resolve()
            assert prompt_path.exists()
            assert prompt_path.is_file()
            assert prompt_path.suffix == ".md"
            prompt_path.relative_to(manifest_path.parent.resolve())


def test_non_ocr_prompt_manifest_metadata_matches_offline_fixtures() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_manifest_metadata_matches_offline_fixtures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    expectations = _reference_expectations()

    for prompt_id, expected in expectations.items():
        manifest = _load_manifest_for(prompt_id)
        prompt_by_id = {prompt.prompt_id: prompt for prompt in manifest.prompts}
        prompt = prompt_by_id[prompt_id]

        assert prompt.prompt_version == expected["prompt_version"]
        assert prompt.module_hint == expected["module_hint"]
        assert prompt.path == Path(expected["prompt_path"]).name
        assert [
            f"{context.role}:{context.channel.value}"
            for context in prompt.supported_contexts
        ] == expected["supported_contexts"]


def test_non_ocr_prompt_manifests_keep_source_of_truth_tight() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_manifests_keep_source_of_truth_tight
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    for manifest_path in _all_manifest_paths():
        manifest = _load_prompt_manifest_contract(manifest_path)
        manifest_paths = {prompt.path for prompt in manifest.prompts}
        prompt_files = {
            path.name
            for path in manifest_path.parent.glob("*.md")
            if path.name != "README.md"
        }

        assert manifest_paths == prompt_files


@pytest.mark.parametrize("prompt_id", sorted(_reference_expectations()))
def test_non_ocr_supported_contexts_are_finance_desktop_only(prompt_id: str) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_supported_contexts_are_finance_desktop_only
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_manifest_for(prompt_id)
    prompt = next(prompt for prompt in manifest.prompts if prompt.prompt_id == prompt_id)
    contexts = {
        (context.role, context.channel.value)
        for context in prompt.supported_contexts
    }

    assert contexts == {VALID_CONTEXT}
    assert contexts.isdisjoint(INVALID_CONTEXTS)


def test_non_ocr_prompt_bodies_include_required_route_guard_keywords() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_bodies_include_required_route_guard_keywords
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fixture = _load_fixture("prompt_body_keywords.json")
    for expectation in cast(list[dict[str, object]], fixture["expectations"]):
        prompt_id = str(expectation["prompt_id"])
        prompt_body = _prompt_path_for(prompt_id).read_text(encoding="utf-8")

        for keyword in cast(list[str], expectation["expected_keywords"]):
            assert keyword in prompt_body


@pytest.mark.parametrize("prompt_id", sorted(_reference_expectations()))
def test_non_ocr_prompt_runtime_layers_match_offline_fixture(prompt_id: str) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_runtime_layers_match_offline_fixture
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_fixture = _load_fixture("runtime_layers.json")
    builder = _build_prompt_runtime_builder(_manifest_path_for(prompt_id))
    prompt_runtime = builder.resolve_prompt_runtime(
        prompt_id,
        runtime_context=_build_runtime_context(),
    )

    for layer_name, expected_keywords in cast(
        dict[str, list[str]],
        runtime_fixture["expected_layers"],
    ).items():
        runtime_layer = prompt_runtime.layers[layer_name]
        for keyword in expected_keywords:
            assert keyword in runtime_layer

    for layer_name, forbidden_keywords in cast(
        dict[str, list[str]],
        runtime_fixture["forbidden_layer_keywords"],
    ).items():
        runtime_layer = prompt_runtime.layers[layer_name]
        for keyword in forbidden_keywords:
            assert keyword not in runtime_layer


@pytest.mark.parametrize("prompt_id", sorted(_reference_expectations()))
def test_non_ocr_prompt_runtime_rejects_disabled_role_channel_routes(
    prompt_id: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_prompt_runtime_rejects_disabled_role_channel_routes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    invalid_fixture = _load_fixture("invalid_contexts.json")
    builder = _build_prompt_runtime_builder(_manifest_path_for(prompt_id))

    for context in cast(list[dict[str, str]], invalid_fixture["invalid_contexts"]):
        with pytest.raises(InvalidOcrPromptContextError) as exc:
            builder.resolve_prompt_reference(
                prompt_id,
                role=context["role"],
                channel=context["channel"],
            )

        assert (
            f"context: {context['role']} + {context['channel']}"
            in str(exc.value)
        )


def test_non_ocr_route_samples_select_expected_prompt_ids_offline() -> None:
    # 这里不实现生产路由器，只把离线 benchmark 样本中的期望 route
    # 与 manifest/prompt body 对齐，确保新增 prompt pack 不需要网络或真实模型即可回归。
    """
    测试说明：
    测试场景标识：
    test_non_ocr_route_samples_select_expected_prompt_ids_offline
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    route_fixture = _load_fixture("route_samples.json")
    expectations = _reference_expectations()

    for sample in cast(list[dict[str, str]], route_fixture["positive_routes"]):
        expected_prompt_id = sample["expected_prompt_id"]
        expected_tool = sample["expected_tool"]

        assert expected_prompt_id in expectations
        assert expected_tool in _prompt_path_for(expected_prompt_id).read_text(
            encoding="utf-8"
        )


def test_forecast_samples_do_not_route_to_nl_query() -> None:
    """
    测试说明：
    测试场景标识：
    test_forecast_samples_do_not_route_to_nl_query
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    route_fixture = _load_fixture("route_samples.json")
    nl_query_body = _prompt_path_for("analysis.nl_query").read_text(encoding="utf-8")

    for sample in cast(list[dict[str, object]], route_fixture["disabled_routes"]):
        assert sample["blocked_tool"] == "nl_query"
        assert sample["expected_prompt_id"] != "analysis.nl_query"
        for keyword in cast(list[str], sample["expected_guidance_keywords"]):
            assert keyword in nl_query_body


def test_non_ocr_route_pack_keeps_ocr_manifest_separate_and_parseable() -> None:
    # 本任务只能新增非 OCR route pack；这里守护 ingestion manifest
    # 仍可被既有 contract 解析，最终是否破坏 OCR 行为还由强制 OCR 回归命令证明。
    """
    测试说明：
    测试场景标识：
    test_non_ocr_route_pack_keeps_ocr_manifest_separate_and_parseable
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = _load_prompt_manifest_contract(OCR_MANIFEST_PATH)
    assert {prompt.prompt_id for prompt in manifest.prompts} == {
        "ocr.parse_invoice_document",
        "ocr.confirm_parsed_fields",
        "ocr.parse_bank_statement",
    }
