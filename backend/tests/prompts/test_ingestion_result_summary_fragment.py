from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PROMPT_ROOT = BACKEND_ROOT / "prompts/tasks/ingestion"
MANIFEST_PATH = PROMPT_ROOT / "manifest.json"
RESULT_SUMMARY_PATH = PROMPT_ROOT / "result_summary.md"

RESULT_SUMMARY_FRAGMENT_IDS = {
    "ocr.result_summary",
    "bank_statement.result_summary",
}
FORBIDDEN_SUCCESS_PHRASES = ("已完成", "已生成", "已识别成功")


def _load_manifest() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(MANIFEST_PATH.read_text(encoding="utf-8")))


def test_ingestion_manifest_declares_result_summary_fragments() -> None:
    """
    测试说明：
    测试场景标识：
    test_ingestion_manifest_declares_result_summary_fragments
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    fragments = {
        str(fragment["fragment_id"]): fragment for fragment in _load_manifest()["fragments"]
    }

    for fragment_id in RESULT_SUMMARY_FRAGMENT_IDS:
        assert fragments[fragment_id] == {
            "fragment_id": fragment_id,
            "schema_version": "1",
            "path": "result_summary.md",
        }


def test_result_summary_fragment_contains_three_status_templates() -> None:
    """
    测试说明：
    测试场景标识：
    test_result_summary_fragment_contains_three_status_templates
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    body = RESULT_SUMMARY_PATH.read_text(encoding="utf-8")

    for fragment_id in sorted(RESULT_SUMMARY_FRAGMENT_IDS):
        for status in ("PASS", "WARN", "FAIL"):
            assert f"## {fragment_id} {status}" in body
    assert "{{vendor}}" in body
    assert "{{invoice_date}}" in body
    assert "{{warnings}}" in body
    assert "{{failure_reasons}}" in body


def test_result_summary_fragment_enforces_review_wording() -> None:
    """
    测试说明：
    测试场景标识：
    test_result_summary_fragment_enforces_review_wording
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    body = RESULT_SUMMARY_PATH.read_text(encoding="utf-8")

    # 中文注释：PASS 模板可以说明凭证已进入“已识别证据”展示口径，
    # 但不能继续复用旧的待复核 / Pending 引导，避免和审批卡主动作冲突。
    assert "人工确认" in body
    assert "未生成业务结果" in body
    assert "已识别证据" in body
    assert "待复核" not in body
    assert "仍需 checker" not in body
    assert "Pending 继续处理" not in body
    assert "Pending / Invoices" not in body
    assert "Pending / Transactions" not in body
    for forbidden_phrase in FORBIDDEN_SUCCESS_PHRASES:
        assert forbidden_phrase not in body
