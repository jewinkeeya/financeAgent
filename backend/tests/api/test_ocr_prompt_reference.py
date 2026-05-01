from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from keeya_api.application.ocr_runtime import (
    build_bank_statement_runtime_context,
    build_ocr_runtime_context,
)
from keeya_api.infra.ocr_prompt_reference import (
    InvalidOcrPromptContextError,
    ManifestBackedPromptRuntimeBuilder,
    OcrPromptManifestNotFoundError,
    OcrPromptReferenceError,
    OcrPromptReferenceNotFoundError,
    PromptRuntimeSection,
    resolve_ocr_prompt_reference,
    resolve_ocr_prompt_runtime,
)
from keeya_contracts.prompts import PromptRuntimeReferenceContract
from keeya_domain import Channel


def test_resolve_ocr_prompt_reference_returns_manifest_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_returns_manifest_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    reference = resolve_ocr_prompt_reference(
        "ocr.parse_invoice_document",
        role="finance",
        channel="desktop",
    )

    assert reference.prompt_id == "ocr.parse_invoice_document"
    assert reference.prompt_version == "2026-04-14.v2"
    assert reference.path == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    assert reference.purpose
    assert reference.module_hint == "ocr"
    assert reference.prompt_text.startswith("# OCR Parse Invoice Document Prompt")
    assert reference.supported_contexts == (
        ("employee", "team_bot"),
        ("employee", "desktop"),
        ("finance", "desktop"),
    )


def test_resolve_ocr_statement_prompt_reference_returns_manifest_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_statement_prompt_reference_returns_manifest_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    reference = resolve_ocr_prompt_reference(
        "ocr.parse_bank_statement",
        role="finance",
        channel="desktop",
    )

    assert reference.prompt_id == "ocr.parse_bank_statement"
    assert reference.prompt_version == "2026-04-14.v1"
    assert reference.path == "backend/prompts/tasks/ingestion/parse_bank_statement.md"
    assert reference.purpose
    assert reference.module_hint == "ocr"
    assert reference.prompt_text.startswith("# OCR Parse Bank Statement Prompt")
    assert reference.supported_contexts == (
        ("finance", "desktop"),
        ("finance", "team_bot"),
        ("owner", "desktop"),
        ("owner", "team_bot"),
    )


def test_resolve_ocr_prompt_reference_rejects_unsupported_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_rejects_unsupported_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(InvalidOcrPromptContextError) as exc:
        resolve_ocr_prompt_reference(
            "ocr.parse_invoice_document",
            role="finance",
            channel="team_bot",
        )

    assert str(exc.value) == (
        "prompt_id ocr.parse_invoice_document does not support role/channel context: "
        "finance + team_bot"
    )


def test_prompt_runtime_reference_contract_accepts_legacy_payload_shape() -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_runtime_reference_contract_accepts_legacy_payload_shape
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    contract = PromptRuntimeReferenceContract.model_validate(
        {
            "prompt_id": "ocr.parse_invoice_document",
            "prompt_version": "2026-04-14.v2",
            "prompt_path": "backend/prompts/tasks/ingestion/parse_invoice_document.md",
        }
    )

    assert contract.model_dump(mode="json", exclude_none=True) == {
        "prompt_id": "ocr.parse_invoice_document",
        "prompt_version": "2026-04-14.v2",
        "prompt_path": "backend/prompts/tasks/ingestion/parse_invoice_document.md",
    }


def test_resolve_ocr_prompt_runtime_builds_layered_prompt_with_runtime_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_runtime_builds_layered_prompt_with_runtime_context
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

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=runtime_context,
    )

    assert prompt_runtime.prompt_id == "ocr.parse_invoice_document"
    assert prompt_runtime.prompt_version == "2026-04-14.v2"
    assert prompt_runtime.prompt_path == (
        "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    )
    assert prompt_runtime.prompt_text.startswith("# OCR Parse Invoice Document Prompt")
    assert prompt_runtime.prompt_metadata.model_dump(mode="json") == {
        "prompt_id": "ocr.parse_invoice_document",
        "prompt_version": "2026-04-14.v2",
        "prompt_path": "backend/prompts/tasks/ingestion/parse_invoice_document.md",
        "module_hint": "ocr",
        "role": "finance",
        "channel": "desktop",
    }
    # OCR prompt 现已在稳定前缀后插入 L5/L6/L7 半稳定层；这里
    # 只同步层顺序预期，不改变 L1/L2/L3/L4/L8/L9 的关键内容断言。
    assert tuple(prompt_runtime.sections) == (
        "base_policy",
        "financial_guardrail",
        "output_contract",
        "route_constraints",
        "channel_policy",
        "module_policy",
        "tool_policy",
        "runtime_context",
        "task_verification",
        "memory_summary",
    )
    assert tuple(prompt_runtime.layers) == (
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_channel_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verification",
        "l10_memory_summary",
        "prompt_body",
    )
    assert "<route_constraints>" in prompt_runtime.sections["route_constraints"]
    assert "module_hint=ocr" in prompt_runtime.sections["route_constraints"]
    assert "source_channel=desktop" in prompt_runtime.sections["runtime_context"]
    assert "task_state=pending" in prompt_runtime.sections["task_verification"]
    assert "<base_policy>" in prompt_runtime.assembled_prompt
    assert "<route_constraints>" in prompt_runtime.assembled_prompt
    assert "<channel_policy>" in prompt_runtime.assembled_prompt
    assert "<module_policy>" in prompt_runtime.assembled_prompt
    assert "<tool_policy>" in prompt_runtime.assembled_prompt
    assert "<runtime_context>" in prompt_runtime.assembled_prompt
    assert "<task_verification>" in prompt_runtime.assembled_prompt
    assert "<memory_summary>" in prompt_runtime.assembled_prompt
    assert "company_scope=company_demo" in prompt_runtime.assembled_prompt
    assert "module_hint=ocr" in prompt_runtime.assembled_prompt
    assert (
        "supported_contexts=employee:team_bot,employee:desktop,finance:desktop"
        in prompt_runtime.layers["l4_role_channel_policy"]
    )
    assert (
        "allowed_actions=task.view_self,ocr.confirm,ocr.correct"
        in prompt_runtime.layers["l4_role_channel_policy"]
    )
    assert "channel=desktop" in prompt_runtime.layers["l5_channel_policy"]
    assert "module_hint=ocr" in prompt_runtime.layers["l6_module_policy"]
    assert "parse_invoice_document" in prompt_runtime.layers["l7_tool_policy"]
    assert "source_channel=desktop" in prompt_runtime.layers["l8_runtime_context"]
    assert "desktop_surface=ocr_review" in prompt_runtime.layers["l8_runtime_context"]
    assert "team_bot_mode=null" in prompt_runtime.layers["l8_runtime_context"]
    assert "task_state=pending" in prompt_runtime.layers["l9_task_verification"]
    assert (
        "verification_status=pending"
        in prompt_runtime.layers["l9_task_verification"]
    )
    assert (
        "requires_user_action_type=null"
        in prompt_runtime.layers["l9_task_verification"]
    )
    assert "Vendor 别名记忆" in prompt_runtime.layers["l10_memory_summary"]
    assert "无历史记忆" in prompt_runtime.layers["l10_memory_summary"]


def test_resolve_ocr_prompt_runtime_supports_employee_desktop_intake() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_runtime_supports_employee_desktop_intake
    确认员工网页端发起报销时可以进入 OCR 解析 prompt，但只获得员工自助动作。
    若失败通常说明报销上传已放开但 prompt runtime 仍把员工 desktop 当作非法上下文。
    """
    runtime_context = build_ocr_runtime_context(
        actor_id="user_employee_1",
        role="employee",
        channel="desktop",
        source_channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
    )

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_invoice_document",
        runtime_context=runtime_context,
    )

    assert prompt_runtime.prompt_metadata.role == "employee"
    assert prompt_runtime.prompt_metadata.channel == "desktop"
    assert (
        "supported_contexts=employee:team_bot,employee:desktop,finance:desktop"
        in prompt_runtime.layers["l4_role_channel_policy"]
    )
    assert (
        "allowed_actions=task.view_self,expense.submit,expense.supplement"
        in prompt_runtime.layers["l4_role_channel_policy"]
    )
    assert "desktop_surface=approvals" in prompt_runtime.layers["l8_runtime_context"]
    assert "surface=approvals" in prompt_runtime.layers["l8_runtime_context"]
    assert "team_bot_mode=null" in prompt_runtime.layers["l8_runtime_context"]
    assert "employee + desktop" in prompt_runtime.assembled_prompt


def test_resolve_ocr_confirm_runtime_preserves_compatibility_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_confirm_runtime_preserves_compatibility_fields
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
        operation="confirm_parsed_fields",
    )

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.confirm_parsed_fields",
        runtime_context=runtime_context,
    )

    assert prompt_runtime.prompt_id == "ocr.confirm_parsed_fields"
    assert prompt_runtime.prompt_version == "2026-04-14.v2"
    assert prompt_runtime.prompt_path == (
        "backend/prompts/tasks/ingestion/confirm_parsed_fields.md"
    )
    assert prompt_runtime.prompt_metadata.model_dump(mode="json") == {
        "prompt_id": "ocr.confirm_parsed_fields",
        "prompt_version": "2026-04-14.v2",
        "prompt_path": "backend/prompts/tasks/ingestion/confirm_parsed_fields.md",
        "module_hint": "ocr",
        "role": "finance",
        "channel": "desktop",
    }
    assert "supported_contexts=finance:desktop" in prompt_runtime.layers[
        "l4_role_channel_policy"
    ]
    assert (
        "requires_user_action_type=confirm_fields"
        in prompt_runtime.layers["l9_task_verification"]
    )


def test_resolve_ocr_statement_runtime_builds_layered_prompt_with_runtime_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_statement_runtime_builds_layered_prompt_with_runtime_context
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

    prompt_runtime = resolve_ocr_prompt_runtime(
        "ocr.parse_bank_statement",
        runtime_context=runtime_context,
    )

    assert prompt_runtime.prompt_id == "ocr.parse_bank_statement"
    assert prompt_runtime.prompt_version == "2026-04-14.v1"
    assert prompt_runtime.prompt_path == (
        "backend/prompts/tasks/ingestion/parse_bank_statement.md"
    )
    assert prompt_runtime.prompt_text.startswith("# OCR Parse Bank Statement Prompt")
    assert prompt_runtime.prompt_metadata.model_dump(mode="json") == {
        "prompt_id": "ocr.parse_bank_statement",
        "prompt_version": "2026-04-14.v1",
        "prompt_path": "backend/prompts/tasks/ingestion/parse_bank_statement.md",
        "module_hint": "ocr",
        "role": "finance",
        "channel": "desktop",
    }
    # statement prompt 复用同一 OCR runtime builder，因此同步
    # L5/L6/L7 插入后的 section/layer 顺序，保持其余运行时层断言不变。
    assert tuple(prompt_runtime.sections) == (
        "base_policy",
        "financial_guardrail",
        "output_contract",
        "route_constraints",
        "channel_policy",
        "module_policy",
        "tool_policy",
        "runtime_context",
        "task_verification",
        "memory_summary",
    )
    assert tuple(prompt_runtime.layers) == (
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_channel_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verification",
        "l10_memory_summary",
        "prompt_body",
    )
    assert (
        "supported_contexts=finance:desktop,finance:team_bot,owner:desktop,owner:team_bot"
        in prompt_runtime.layers["l4_role_channel_policy"]
    )
    assert "module_hint=ocr" in prompt_runtime.layers["l4_role_channel_policy"]
    assert "channel=desktop" in prompt_runtime.layers["l5_channel_policy"]
    assert "module_hint=ocr" in prompt_runtime.layers["l6_module_policy"]
    assert "parse_bank_statement" in prompt_runtime.layers["l7_tool_policy"]
    assert "source_channel=desktop" in prompt_runtime.layers["l8_runtime_context"]
    assert "desktop_surface=ocr_review" in prompt_runtime.layers["l8_runtime_context"]
    assert "task_state=pending" in prompt_runtime.layers["l9_task_verification"]
    assert "最近发票布局" in prompt_runtime.layers["l10_memory_summary"]


def test_resolve_ocr_statement_runtime_rejects_employee_bot_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_statement_runtime_rejects_employee_bot_context
    确认 ocr.parse_bank_statement 不再保留 employee + team_bot 上下文；
    Teams 端只影响 finance/owner 的动作承接，不改变流水上传权限。
    """
    with pytest.raises(
        ValueError,
        match="bank statement intake only allows finance or owner role",
    ):
        build_bank_statement_runtime_context(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
            source_channel="team_bot",
            locale="fr-FR",
            company_id="company_demo",
        )


def test_resolve_ocr_prompt_reference_fails_when_manifest_is_missing(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_fails_when_manifest_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    missing_manifest_path = tmp_path / "missing-manifest.json"

    with pytest.raises(OcrPromptManifestNotFoundError) as exc:
        resolve_ocr_prompt_reference(
            "ocr.parse_invoice_document",
            manifest_path=missing_manifest_path,
        )

    assert str(exc.value) == f"OCR prompt manifest not found: {missing_manifest_path}"


def test_resolve_ocr_prompt_reference_fails_when_prompt_id_is_missing(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_fails_when_prompt_id_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "ocr.some_other_prompt",
                        "prompt_version": "2026-04-14.v2",
                        "module_hint": "ocr",
                        "purpose": "other purpose",
                        "path": "some_other_prompt.md",
                        "supported_role": ["finance"],
                        "supported_channel": ["desktop"],
                        "supported_contexts": [
                            {
                                "role": "finance",
                                "channel": "desktop",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(OcrPromptReferenceNotFoundError) as exc:
        resolve_ocr_prompt_reference(
            "ocr.parse_invoice_document",
            manifest_path=manifest_path,
        )

    assert str(exc.value) == (
        "prompt_id not found in OCR prompt manifest: ocr.parse_invoice_document"
    )


def test_resolve_ocr_prompt_reference_fails_when_prompt_file_is_missing(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_fails_when_prompt_file_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "ocr.parse_invoice_document",
                        "prompt_version": "2026-04-14.v2",
                        "module_hint": "ocr",
                        "purpose": "parse purpose",
                        "path": "parse_invoice_document.md",
                        "supported_role": ["finance"],
                        "supported_channel": ["desktop"],
                        "supported_contexts": [
                            {
                                "role": "finance",
                                "channel": "desktop",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(OcrPromptReferenceError) as exc:
        resolve_ocr_prompt_reference(
            "ocr.parse_invoice_document",
            manifest_path=manifest_path,
        )

    assert str(exc.value) == (
        "OCR prompt file not found for prompt_id ocr.parse_invoice_document: "
        f"{tmp_path / 'parse_invoice_document.md'}"
    )


def test_resolve_ocr_prompt_reference_fails_when_prompt_path_escapes_pack_root(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_fails_when_prompt_path_escapes_pack_root
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "ocr.parse_invoice_document",
                        "prompt_version": "2026-04-14.v2",
                        "module_hint": "ocr",
                        "purpose": "parse purpose",
                        "path": "../escape.md",
                        "supported_role": ["finance"],
                        "supported_channel": ["desktop"],
                        "supported_contexts": [
                            {
                                "role": "finance",
                                "channel": "desktop",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(OcrPromptReferenceError) as exc:
        resolve_ocr_prompt_reference(
            "ocr.parse_invoice_document",
            manifest_path=manifest_path,
        )

    assert str(exc.value) == "OCR prompt path escapes prompt pack root: ../escape.md"


def test_resolve_ocr_prompt_reference_fails_when_manifest_has_duplicate_prompt_ids(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_resolve_ocr_prompt_reference_fails_when_manifest_has_duplicate_prompt_ids
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest_path = tmp_path / "manifest.json"
    (tmp_path / "parse_invoice_document.md").write_text(
        "# Parse\n",
        encoding="utf-8",
    )
    (tmp_path / "confirm_parsed_fields.md").write_text(
        "# Confirm\n",
        encoding="utf-8",
    )
    manifest_path.write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "ocr.parse_invoice_document",
                        "prompt_version": "2026-04-14.v2",
                        "module_hint": "ocr",
                        "purpose": "parse purpose",
                        "path": "parse_invoice_document.md",
                        "supported_role": ["finance"],
                        "supported_channel": ["desktop"],
                        "supported_contexts": [
                            {
                                "role": "finance",
                                "channel": "desktop",
                            }
                        ],
                    },
                    {
                        "prompt_id": "ocr.parse_invoice_document",
                        "prompt_version": "2026-04-14.v2",
                        "module_hint": "ocr",
                        "purpose": "confirm purpose",
                        "path": "confirm_parsed_fields.md",
                        "supported_role": ["finance"],
                        "supported_channel": ["desktop"],
                        "supported_contexts": [
                            {
                                "role": "finance",
                                "channel": "desktop",
                            }
                        ],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(OcrPromptReferenceError) as exc:
        resolve_ocr_prompt_reference(
            "ocr.parse_invoice_document",
            manifest_path=manifest_path,
        )

    assert str(exc.value) == (
        "invalid OCR prompt manifest: duplicate prompt_id in prompt manifest: "
        "ocr.parse_invoice_document"
    )


@dataclass(frozen=True, slots=True)
class _DemoRuntimeContext:
    role: str
    channel: str
    locale: str
    company_id: str
    module_hint: str
    task_state: str
    verification_status: str
    allowed_actions: tuple[str, ...]


def test_manifest_backed_prompt_runtime_builder_can_reuse_standard_sections(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_manifest_backed_prompt_runtime_builder_can_reuse_standard_sections
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest_path = tmp_path / "manifest.json"
    (tmp_path / "demo_prompt.md").write_text(
        "# Demo Prompt\n",
        encoding="utf-8",
    )
    manifest_path.write_text(
        json.dumps(
            {
                "prompts": [
                    {
                        "prompt_id": "demo.route_prompt",
                        "prompt_version": "2026-04-14.v1",
                        "module_hint": "demo",
                        "purpose": "Demonstrate reusable prompt sections.",
                        "path": "demo_prompt.md",
                        "supported_role": ["finance"],
                        "supported_channel": ["desktop"],
                        "supported_contexts": [
                            {
                                "role": "finance",
                                "channel": "desktop",
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    builder = ManifestBackedPromptRuntimeBuilder[_DemoRuntimeContext](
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
                    "role": runtime_context.role,
                    "channel": runtime_context.channel,
                    "module_hint": reference.module_hint,
                },
            ),
            PromptRuntimeSection(
                key="runtime_context",
                layer_name="l8_runtime_context",
                outer_tag="l8_runtime_context",
                inner_tag="runtime_context",
                resolve_items=lambda _reference, runtime_context: {
                    "company_id": runtime_context.company_id,
                    "locale": runtime_context.locale,
                },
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
    runtime_context = _DemoRuntimeContext(
        role="finance",
        channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
        module_hint="demo",
        task_state="pending",
        verification_status="pending",
        allowed_actions=("demo.read",),
    )

    prompt_runtime = builder.resolve_prompt_runtime(
        "demo.route_prompt",
        runtime_context=runtime_context,
    )

    assert tuple(prompt_runtime.sections) == (
        "route_constraints",
        "runtime_context",
        "task_verification",
    )
    assert tuple(prompt_runtime.layers) == (
        "l4_route_constraints",
        "l8_runtime_context",
        "l9_task_verification",
        "prompt_body",
    )
    assert prompt_runtime.prompt_metadata.model_dump(mode="json") == {
        "prompt_id": "demo.route_prompt",
        "prompt_version": "2026-04-14.v1",
        "prompt_path": str(tmp_path / "demo_prompt.md"),
        "module_hint": "demo",
        "role": "finance",
        "channel": "desktop",
    }
    assert "<route_constraints>" in prompt_runtime.sections["route_constraints"]
    assert "company_id=company_demo" in prompt_runtime.sections["runtime_context"]
    assert (
        "verification_status=pending"
        in prompt_runtime.sections["task_verification"]
    )
