from __future__ import annotations

import pytest

from keeya_api.infra.prompt_layers.l6_module import build_result_summary_layer


def test_l6_result_summary_renders_invoice_pass_template() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_result_summary_renders_invoice_pass_template
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = build_result_summary_layer(
        "invoice_ocr",
        "PASS",
        {
            "vendor_name": "Aliyun France",
            "invoice_date": "2026-03-31",
            "amount_ttc": "120.00",
            "currency": "EUR",
        },
    )

    assert "Aliyun France" in result
    assert "2026-03-31" in result
    assert "120.00 EUR" in result
    assert "已识别证据" in result
    assert "待复核" not in result
    assert "checker" not in result
    assert "Pending" not in result


def test_l6_result_summary_renders_warn_list_and_manual_confirmation() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_result_summary_renders_warn_list_and_manual_confirmation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = build_result_summary_layer(
        "ocr",
        "WARN",
        {
            "vendor": "Demo Supplier",
            "invoice_date": "2026-04-01",
            "warnings": [
                {
                    "code": "SIRET_MISSING",
                    "msg": "SIRET is missing; finance review recommended",
                }
            ],
        },
    )

    assert "- SIRET_MISSING: SIRET is missing; finance review recommended" in result
    assert "请人工确认" in result


def test_l6_bank_statement_pass_uses_prd09_intake_status_copy() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_bank_statement_pass_uses_prd09_intake_status_copy
    银行流水 PASS 摘要必须消费 renderer 提供的 PRD09 intake 状态；当下游任务已创建，
    不得继续输出“未进入 PRD09”的过时保守文案。
    """

    result = build_result_summary_layer(
        "bank_statement",
        "PASS",
        {
            "period_start": "2020-01-01",
            "period_end": "2020-01-31",
            "row_count": 9,
            "total_debit": "70.39",
            "total_credit": "70.00",
            "prd09_intake_status": "created",
            "prd09_downstream_job_types": ["classification", "reconciliation"],
        },
    )

    assert "2020-01-01 至 2020-01-31" in result
    assert "结果已保存，并已进入后续分类和对账流程" in result
    assert "PRD09" not in result
    assert "结构化动作" not in result
    assert "最终财务结论" in result


def test_l6_result_summary_renders_fail_without_business_success_copy() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_result_summary_renders_fail_without_business_success_copy
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = build_result_summary_layer(
        "bank_statement_parse",
        "FAIL",
        {
            "failure_reasons": [
                {
                    "code": "SCANNED_PDF_DETECTED",
                    "msg": "scanned PDF cannot be parsed as a bank statement",
                }
            ]
        },
    )

    assert "未生成业务结果" in result
    assert "需要重新上传 / 修正后重试" in result
    assert "SCANNED_PDF_DETECTED" in result
    assert "已完成" not in result
    assert "已生成" not in result
    assert "已识别成功" not in result


def test_l6_result_summary_degrades_missing_placeholders_safely() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_result_summary_degrades_missing_placeholders_safely
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = build_result_summary_layer("ocr", "PASS", {})

    assert "供应商：—" in result
    assert "待人工补充" not in result
    assert "Pending" not in result


def test_l6_result_summary_rejects_unknown_task_kind_and_status() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_result_summary_rejects_unknown_task_kind_and_status
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="unsupported result summary task_kind"):
        build_result_summary_layer("report", "PASS", {})
    with pytest.raises(ValueError, match="unsupported verification_status"):
        build_result_summary_layer("ocr", "pending", {})


def test_l6_result_summary_does_not_render_expressions() -> None:
    """
    测试说明：
    测试场景标识：
    test_l6_result_summary_does_not_render_expressions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = build_result_summary_layer(
        "ocr",
        "PASS",
        {
            "vendor": "{vendor.__class__}",
            "invoice_date": "2026-04-01",
        },
    )

    assert "__class__" not in result
    assert "Pending" not in result
