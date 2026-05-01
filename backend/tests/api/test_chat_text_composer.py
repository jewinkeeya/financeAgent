"""主聊天结构化 preview 文本 composer 测试。"""

from __future__ import annotations

from importlib import import_module
from typing import Protocol

import pytest


class _ComposerModule(Protocol):
    def compose(
        self,
        reply_kind: str,
        preview: dict[str, object],
        l6_template_payload: object,
        locale: str = "fr_FR",
    ) -> str: ...


def test_invoice_pass_lists_required_preview_fields() -> None:
    text = _compose(
        "ocr_task",
        _invoice_preview("PASS"),
        "L6: task output,待复核。仍需 checker / 人工复核。"
        "若系统已登记 work_item，请从 Pending 继续处理。",
    )

    assert "vendor: Maison Demo" in text
    assert "invoice_date: 2026-03-31" in text
    assert "amount_ht: 100.00" in text
    assert "amount_tva: 20.00" in text
    assert "amount_ttc: 120.00 EUR" in text
    assert "OCR 解析字段" in text
    assert "待复核" not in text
    assert "checker" not in text
    assert "人工复核" not in text
    assert "Pending" not in text
    _assert_no_banned_words(text)


def test_invoice_warn_appends_warning_bullets_after_fields() -> None:
    preview = _invoice_preview("WARN")
    preview["warnings"] = [
        {"code": "LEGAL_ELEMENT_RISK", "msg": "TVA number needs finance review"},
        {"code": "LOW_CONFIDENCE", "msg": "vendor field confidence is low"},
    ]

    text = _compose("ocr_task", preview, "L6: warning summary.")

    assert text.index("amount_ttc: 120.00") < text.index("warnings")
    assert "- LEGAL_ELEMENT_RISK: TVA number needs finance review" in text
    assert "- LOW_CONFIDENCE: vendor field confidence is low" in text
    _assert_no_banned_words(text)


def test_invoice_fail_uses_friendly_reason_without_business_fields() -> None:
    preview = _invoice_preview("FAIL")
    preview["status"] = "failed"
    preview["reason_code"] = "AMOUNT_INCONSISTENCY_FAIL"
    preview["failure_reasons"] = [
        {"code": "AMOUNT_INCONSISTENCY_FAIL", "msg": "HT plus TVA differs from TTC"}
    ]

    text = _compose("ocr_task", preview, "L6: should not drive business fields.")

    assert "金额一致性" in text
    assert "未生成业务结果" in text
    assert text.endswith("未生成业务结果")
    assert "Pending" not in text
    assert "vendor:" not in text
    assert "amount_ttc:" not in text
    assert "Maison Demo" not in text
    _assert_no_banned_words(text)


def test_invoice_fail_prefers_non_voucher_reason_over_core_field_reason() -> None:
    preview = _invoice_preview("FAIL")
    preview["status"] = "failed"
    preview["reason_code"] = "OCR_CORE_FIELDS_INSUFFICIENT"
    preview["failure_reasons"] = [
        {"code": "OCR_CORE_FIELDS_INSUFFICIENT", "msg": "missing supplier/date/amount"},
        {"code": "NON_VOUCHER_DOCUMENT", "msg": "withdrawal screenshot"},
    ]
    preview["primary_reason_code"] = "NON_VOUCHER_DOCUMENT"
    preview["business_result_generated"] = False

    text = _compose("ocr_task", preview, "L6: should not drive business fields.")

    assert "不像可用的正式凭证" in text
    assert "未生成正式业务结果" in text
    assert "Pending" not in text
    assert "核心字段不足" not in text
    assert "vendor:" not in text
    assert "amount_ttc:" not in text
    assert "Maison Demo" not in text
    _assert_no_banned_words(text)


def test_bank_pass_lists_required_preview_fields() -> None:
    text = _compose(
        "bank_statement_task",
        _bank_preview("PASS"),
        "L6: task output,待复核。",
    )

    assert "银行流水摘要" in text
    assert "识别摘要：" in text
    assert "- 期间：2026-03-01 至 2026-03-31" in text
    assert "- 交易笔数：42" in text
    assert "- 支出合计：1500.00" in text
    assert "- 收入合计：2400.00" in text
    assert "preview:" not in text
    assert "period_start:" not in text
    assert "total_credit:" not in text
    assert "待复核" in text
    _assert_no_banned_words(text)


def test_bank_warn_appends_warning_bullets_after_fields() -> None:
    preview = _bank_preview("WARN")
    preview["warnings"] = [
        {"code": "BALANCE_GAP", "msg": "balance continuity needs review"},
    ]

    text = _compose("bank_statement_task", preview, "L6: warning summary.")

    assert text.index("- 收入合计：2400.00") < text.index("风险提示：")
    assert "- BALANCE_GAP: balance continuity needs review" in text
    _assert_no_banned_words(text)


def test_bank_fail_uses_friendly_reason_without_business_fields() -> None:
    preview = _bank_preview("FAIL")
    preview["status"] = "failed"
    preview["reason_code"] = "NO_TRANSACTIONS_FOUND"

    text = _compose("bank_statement_task", preview, None)

    assert "没有可用交易行" in text
    assert "未生成业务结果" in text
    assert text.endswith("未生成业务结果")
    assert "Pending" not in text
    assert "period_start:" not in text
    assert "total_credit:" not in text
    assert "2400.00" not in text
    _assert_no_banned_words(text)


def test_failed_preview_mentions_pending_only_with_work_item_id() -> None:
    preview = _bank_preview("FAIL")
    preview["status"] = "failed"
    preview["reason_code"] = "NO_TRANSACTIONS_FOUND"
    preview["work_item_id"] = "wi-blocked-1"

    text = _compose("bank_statement_task", preview, None)

    assert "已登记到 Pending（work_item_id=wi-blocked-1）" in text
    assert "请前往 Pending 处理后重试" in text
    assert text.endswith("未生成业务结果")


def test_verifier_disabled_preview_uses_fake_mode_copy_without_pending() -> None:
    preview = _bank_preview("FAIL")
    preview["status"] = "failed"
    preview["verifier_provider_mode"] = "fake"

    text = _compose("bank_statement_task", preview, None)

    assert text == "Verifier live 模式未启用，已降级为 fake，不写入真实交易"
    assert "Pending" not in text


def test_in_progress_uses_non_blocking_pending_text() -> None:
    text = _compose(
        "ocr_task",
        {
            "status": "in_progress",
            "task_state": "running",
            "verification_status": "pending",
            "business_trustworthy": False,
        },
        None,
    )

    assert text == "正在解析中，可稍后查看任务状态"


def test_missing_preview_fields_use_safe_placeholder() -> None:
    text = _compose(
        "ocr_task",
        {
            "status": "completed",
            "task_state": "succeeded",
            "verification_status": "PASS",
            "business_trustworthy": False,
            "vendor_name": "Maison Demo",
        },
        "L6: partial task output.",
    )

    assert "vendor: Maison Demo" in text
    assert "invoice_date: —" in text
    assert "amount_ht: —" in text
    assert "amount_tva: —" in text
    assert "amount_ttc: —" in text
    assert "待人工补充" not in text


def test_invoice_pass_formats_major_amount_and_ignores_minor_unit_alias() -> None:
    """Main Chat 金额展示必须使用 OCR major-unit，不直接混入 minor unit 字段。"""

    preview = _invoice_preview("PASS")
    preview["amount_ttc"] = 820.0
    preview["invoice_amount_minor"] = 82000
    preview["currency"] = "EUR"

    text = _compose("ocr_task", preview, "L6: amount preview.")

    assert "amount_ttc: 820.00 EUR" in text
    assert "82000" not in text


def test_long_output_is_capped_with_navigation_suffix() -> None:
    preview = _invoice_preview("WARN")
    preview["warnings"] = [{"code": f"RISK_{index}", "msg": "x" * 120} for index in range(20)]

    text = _compose("ocr_task", preview, "L6: " + ("y" * 900))

    assert len(text) <= 800
    assert text.endswith("…完整字段请在任务详情查看")
    _assert_no_banned_words(text)


def test_mapping_l6_payload_is_supported_without_recomputing_fields() -> None:
    text = _compose(
        "bank_statement_task",
        _bank_preview("PASS"),
        {"text": "L6 mapped summary."},
    )

    assert "L6 mapped summary." in text
    assert "- 交易笔数：42" in text


def _compose(
    reply_kind: str,
    preview: dict[str, object],
    l6_template_payload: object,
) -> str:
    composer = _load_composer()
    return composer.compose(reply_kind, preview, l6_template_payload)


def _load_composer() -> _ComposerModule:
    try:
        return import_module("keeya_api.application.chat_text_composer")  # type: ignore[return-value]
    except ModuleNotFoundError as exc:
        pytest.fail(f"chat_text_composer module is required: {exc}")


def _invoice_preview(status: str) -> dict[str, object]:
    return {
        "status": "completed",
        "task_state": "succeeded",
        "verification_status": status,
        "business_trustworthy": False,
        "vendor_name": "Maison Demo",
        "invoice_date": "2026-03-31",
        "amount_ht": "100.00",
        "amount_tva": "20.00",
        "amount_ttc": "120.00",
        "currency": "EUR",
    }


def _bank_preview(status: str) -> dict[str, object]:
    return {
        "status": "completed",
        "task_state": "succeeded",
        "verification_status": status,
        "business_trustworthy": False,
        "period_start": "2026-03-01",
        "period_end": "2026-03-31",
        "row_count": 42,
        "total_debit": "1500.00",
        "total_credit": "2400.00",
    }


def _assert_no_banned_words(text: str) -> None:
    for word in ("已" + "完成", "已" + "生成", "已" + "识别成功"):
        assert word not in text
