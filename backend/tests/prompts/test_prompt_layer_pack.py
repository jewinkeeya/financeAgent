from __future__ import annotations

import json
from pathlib import Path

import pytest

from keeya_api.infra.prompt_runtime_registry import (
    DEFAULT_NON_OCR_PROMPT_LAYER_REFS,
    DEFAULT_PROMPT_LAYER_REFS,
    PromptLayerRef,
    PromptRuntimeLayerRefError,
    validate_manifest_layer_refs,
    validate_prompt_layer_refs,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_ROOT.parent
LAYER_ROOT = REPO_ROOT / "backend/prompts/layers"
INGESTION_MANIFEST_PATH = REPO_ROOT / "backend/prompts/tasks/ingestion/manifest.json"
NON_OCR_MANIFEST_PATHS = (
    REPO_ROOT / "backend/prompts/tasks/analysis/manifest.json",
    REPO_ROOT / "backend/prompts/tasks/approvals/manifest.json",
    REPO_ROOT / "backend/prompts/tasks/reconciliation/manifest.json",
    REPO_ROOT / "backend/prompts/tasks/reports/manifest.json",
    REPO_ROOT / "backend/prompts/tasks/verification/manifest.json",
)


def test_shared_prompt_layer_files_exist_and_match_default_registry_refs() -> None:
    """
    测试说明：
    测试场景标识：
    test_shared_prompt_layer_files_exist_and_match_default_registry_refs
    shared markdown 是 layer 文本 source of truth；registry refs 必须指向这些文件，
    否则非 OCR resolver 运行时要 fail closed。
    """
    validate_prompt_layer_refs(DEFAULT_PROMPT_LAYER_REFS)

    layer_files = {path.name for path in LAYER_ROOT.glob("*.md")}
    assert {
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
    }.issubset(layer_files)


def test_ingestion_manifest_layer_refs_are_static_governance_mirror() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_manifest_layer_refs_are_static_governance_mirror
    ingestion manifest 的 layer_refs 只做静态治理 mirror，不驱动非 OCR resolver；
    本测试守护它与 shared layer files / registry refs 一致。
    """
    payload = json.loads(INGESTION_MANIFEST_PATH.read_text(encoding="utf-8"))

    validate_manifest_layer_refs(
        payload,
        manifest_path=INGESTION_MANIFEST_PATH,
        expected_refs=DEFAULT_PROMPT_LAYER_REFS,
    )


def test_non_ocr_manifests_declare_l1_to_l10_layer_refs_in_runtime_order() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_ocr_manifests_declare_l1_to_l10_layer_refs_in_runtime_order
    非 OCR resolver 必须按 manifest layer_refs 顺序拼接，不能只依赖 Python
    默认常量；每个非 OCR prompt pack 都要显式声明完整 L1-L10。
    """
    expected_order = [layer_ref.layer_name for layer_ref in DEFAULT_NON_OCR_PROMPT_LAYER_REFS]

    for manifest_path in NON_OCR_MANIFEST_PATHS:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        validate_manifest_layer_refs(
            payload,
            manifest_path=manifest_path,
            expected_refs=DEFAULT_NON_OCR_PROMPT_LAYER_REFS,
        )
        assert [item["layer_name"] for item in payload["layer_refs"]] == expected_order


def test_prompt_layer_refs_fail_closed_for_missing_duplicate_unknown_and_escape(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_prompt_layer_refs_fail_closed_for_missing_duplicate_unknown_and_escape
    fail-closed 矩阵覆盖缺失层、重复层、未知层、路径逃逸和缺文件，避免运行时
    拼出少安全层或读取 prompt root 外的文件。
    """
    valid_layer = tmp_path / "l2_financial_guardrail.md"
    valid_layer.write_text("L2", encoding="utf-8")

    with pytest.raises(PromptRuntimeLayerRefError, match="missing layer refs"):
        validate_prompt_layer_refs(
            (
                PromptLayerRef("l2_financial_guardrail", valid_layer),
            ),
            layer_root=tmp_path,
        )
    with pytest.raises(PromptRuntimeLayerRefError, match="duplicate layer ref"):
        validate_prompt_layer_refs(
            (
                PromptLayerRef("l2_financial_guardrail", valid_layer),
                PromptLayerRef("l2_financial_guardrail", valid_layer),
            ),
            layer_root=tmp_path,
        )
    with pytest.raises(PromptRuntimeLayerRefError, match="unknown layer refs"):
        validate_prompt_layer_refs(
            (
                *DEFAULT_PROMPT_LAYER_REFS,
                PromptLayerRef("l99_unknown", valid_layer),
            )
        )
    with pytest.raises(PromptRuntimeLayerRefError, match="escapes prompt layer root"):
        validate_prompt_layer_refs(
            (
                PromptLayerRef("l2_financial_guardrail", tmp_path / "../escape.md"),
                PromptLayerRef("l3_output_contract", tmp_path / "l3_output_contract.md"),
                PromptLayerRef("l7_tool_policy", tmp_path / "l7_tool_policy.md"),
                PromptLayerRef("l10_memory_summary", None, max_chars=240),
            ),
            layer_root=tmp_path,
        )
    with pytest.raises(PromptRuntimeLayerRefError, match="file not found"):
        validate_prompt_layer_refs(
            (
                PromptLayerRef("l2_financial_guardrail", tmp_path / "missing.md"),
                PromptLayerRef("l3_output_contract", tmp_path / "l3_output_contract.md"),
                PromptLayerRef("l7_tool_policy", tmp_path / "l7_tool_policy.md"),
                PromptLayerRef("l10_memory_summary", None, max_chars=240),
            ),
            layer_root=tmp_path,
        )


def test_manifest_layer_refs_fail_closed_for_missing_key_and_shared_file_mismatch(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_manifest_layer_refs_fail_closed_for_missing_key_and_shared_file_mismatch
    静态 manifest mirror 缺少 layer_refs 或指向不存在 shared markdown 时，CI 测试
    必须给出缺失层名，避免 governance metadata 悄悄漂移。
    """
    with pytest.raises(PromptRuntimeLayerRefError, match="missing layer_refs"):
        validate_manifest_layer_refs(
            {"prompts": []},
            manifest_path=tmp_path / "manifest.json",
            expected_refs=DEFAULT_PROMPT_LAYER_REFS,
        )

    bad_manifest = INGESTION_MANIFEST_PATH
    with pytest.raises(PromptRuntimeLayerRefError, match="file not found"):
        validate_manifest_layer_refs(
            {
                "layer_refs": [
                    {
                        "layer_name": "l2_financial_guardrail",
                        "path": "../../layers/missing.md",
                    },
                    {
                        "layer_name": "l3_output_contract",
                        "path": "../../layers/l3_output_contract.md",
                    },
                    {
                        "layer_name": "l7_tool_policy",
                        "path": "../../layers/l7_tool_policy.md",
                    },
                    {"layer_name": "l10_memory_summary", "max_chars": 240},
                ]
            },
            manifest_path=bad_manifest,
            expected_refs=DEFAULT_PROMPT_LAYER_REFS,
        )
