from __future__ import annotations

from keeya_api.application.chat_result_renderer import ResultPreview


def test_result_preview_summary_replaces_base_text_for_result_states() -> None:
    """
    测试说明：
    测试场景标识：
    test_result_preview_summary_replaces_base_text_for_result_states
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    preview = ResultPreview(
        payload={
            "status": "completed",
            "verification_status": "PASS",
            "business_trustworthy": False,
        },
        summary_text="L6 result summary",
    )

    assert preview.append_to_text("old hardcoded base text") == "L6 result summary"


def test_result_preview_keeps_base_text_when_summary_is_absent() -> None:
    """
    测试说明：
    测试场景标识：
    test_result_preview_keeps_base_text_when_summary_is_absent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    preview = ResultPreview(
        payload={
            "status": "in_progress",
            "verification_status": "pending",
            "business_trustworthy": False,
        },
        summary_text=None,
    )

    assert preview.append_to_text("OCR intake accepted.") == "OCR intake accepted."
