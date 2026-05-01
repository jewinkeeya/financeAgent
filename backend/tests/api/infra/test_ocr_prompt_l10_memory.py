from __future__ import annotations

import json
import time
from pathlib import Path

from keeya_api.application.ocr_runtime import build_ocr_runtime_context
from keeya_api.infra.ocr_prompt_reference import (
    OCR_PROMPT_MANIFEST_PATH,
    resolve_ocr_prompt_reference,
    resolve_ocr_prompt_runtime,
)
from keeya_api.infra.prompt_layers.l10_memory_summary import build_memory_summary_layer
from keeya_api.memory.scope import build_company_maintenance_scope


def test_ocr_prompt_runtime_appends_l10_after_task_verification(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_prompt_runtime_appends_l10_after_task_verification
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    _write_topic(
        root=tmp_path / "memory-runtime",
        company_id="company_demo",
        topic_dir="vendor_alias",
        slug="vendor-alias-amazon",
        topic_type="vendor_alias",
        description="vendor_alias OCR Amazon aliases for parse invoice documents",
        body="Alias: AMZN Mktp EU -> Amazon Web Services.",
    )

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
    assert "<l10_memory_summary>" in prompt_runtime.assembled_prompt
    assert "Vendor 别名记忆" in prompt_runtime.layers["l10_memory_summary"]
    assert "AMZN Mktp EU -> Amazon Web Services" in prompt_runtime.layers[
        "l10_memory_summary"
    ]
    assert prompt_runtime.assembled_prompt.index("<l9_task_verification>") < (
        prompt_runtime.assembled_prompt.index("<l10_memory_summary>")
    )
    assert prompt_runtime.assembled_prompt.index("<l10_memory_summary>") < (
        prompt_runtime.assembled_prompt.index("# OCR Parse Invoice Document Prompt")
    )


def test_memory_summary_layer_uses_company_scoped_vendor_alias_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_summary_layer_uses_company_scoped_vendor_alias_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    _write_topic(
        root=tmp_path / "memory-runtime",
        company_id="company_alpha",
        topic_dir="vendor_alias",
        slug="vendor-alias-alpha",
        topic_type="vendor_alias",
        description="vendor_alias OCR Alpha Supplies aliases",
        body=(
            "Alias: ALPHA SUP -> Alpha Supplies SAS.\n"
            "Contact: finance-alpha@example.test\n"
            "IBAN: FR7630006000011234567890189"
        ),
    )
    _write_topic(
        root=tmp_path / "memory-runtime",
        company_id="company_beta",
        topic_dir="vendor_alias",
        slug="vendor-alias-beta",
        topic_type="vendor_alias",
        description="vendor_alias OCR Beta Logistics aliases",
        body="Alias: BETA LOG -> Beta Logistics SARL.",
    )

    summary = build_memory_summary_layer(
        "company_alpha",
        "ocr.parse_invoice_document",
    )

    assert "Alpha Supplies SAS" in summary
    assert "Beta Logistics SARL" not in summary
    assert "finance-alpha@example.test" not in summary
    assert "FR7630006000011234567890189" not in summary
    assert "[redacted-email]" in summary
    assert "[redacted-iban]" in summary


def test_memory_summary_layer_renders_empty_placeholder_when_recall_is_empty(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_summary_layer_renders_empty_placeholder_when_recall_is_empty
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))

    summary = build_memory_summary_layer(
        "company_without_memory",
        "ocr.parse_invoice_document",
    )

    assert "Vendor 别名记忆" in summary
    assert "最近发票布局" in summary
    assert summary.count("无历史记忆") >= 2


def test_memory_summary_layer_degrades_when_recall_times_out(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_summary_layer_degrades_when_recall_times_out
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))

    def _slow_recall(*_args, **_kwargs):
        time.sleep(1.0)
        return []

    monkeypatch.setattr(
        "keeya_api.infra.prompt_layers.l10_memory_summary.recall_topics",
        _slow_recall,
    )

    started_at = time.perf_counter()
    summary = build_memory_summary_layer(
        "company_demo",
        "ocr.parse_invoice_document",
    )
    elapsed = time.perf_counter() - started_at

    assert elapsed < 0.25
    assert "无历史记忆" in summary


def test_ocr_manifest_declares_l10_fragment_and_builder_reads_it() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_manifest_declares_l10_fragment_and_builder_reads_it
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    manifest = json.loads(OCR_PROMPT_MANIFEST_PATH.read_text(encoding="utf-8"))
    fragment = next(
        item
        for item in manifest["fragments"]
        if item["fragment_id"] == "l10_memory_summary"
    )

    fragment_path = OCR_PROMPT_MANIFEST_PATH.parent / fragment["path"]
    reference = resolve_ocr_prompt_reference(
        "ocr.parse_invoice_document",
        role="finance",
        channel="desktop",
    )

    assert fragment["schema_version"] == "l10_memory_summary.v1"
    assert fragment_path.exists()
    assert reference.prompt_fragments["l10_memory_summary"].path == (
        "backend/prompts/tasks/ingestion/l10_memory_summary.md"
    )
    assert "Vendor 别名记忆" in reference.prompt_fragments[
        "l10_memory_summary"
    ].prompt_text


def _write_topic(
    *,
    root: Path,
    company_id: str,
    topic_dir: str,
    slug: str,
    topic_type: str,
    description: str,
    body: str,
) -> None:
    scope = build_company_maintenance_scope(company_id, root=root)
    topic_path = scope.topics_root / topic_dir / f"{slug}.md"
    topic_path.parent.mkdir(parents=True, exist_ok=True)
    topic_path.write_text(
        "\n".join(
            [
                "---",
                f"name: {slug}",
                f"description: {description}",
                f"type: {topic_type}",
                f"company_id: {company_id}",
                "status: active",
                "updated_at: 2026-04-17T08:00:00Z",
                "tags:",
                f"  - {topic_type}",
                "  - ocr",
                "---",
                "",
                body,
            ]
        ),
        encoding="utf-8",
    )
