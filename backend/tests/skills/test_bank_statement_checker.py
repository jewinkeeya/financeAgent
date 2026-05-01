from __future__ import annotations

from keeya_skills.ingestion.bank_statement_checker import build_checker_result


def test_scanned_pdf_detected_is_not_terminal_checker_reason() -> None:
    """
    测试说明：
    测试场景标识：
    test_scanned_pdf_detected_is_not_terminal_checker_reason
    SCANNED_PDF_DETECTED 只是扫描银行 PDF 进入 OCR fallback 的路由信号。
    若它泄漏为 checker 终态失败码，说明某条链路绕过了“先 OCR、再回到
    bank statement checker”的 PRD08 闭环。
    """
    checker = build_checker_result(
        normalized_rows=(),
        precheck_reason_codes=("SCANNED_PDF_DETECTED",),
    )
    snapshot = checker.snapshot()

    assert snapshot["verification_status"] == "FAIL"
    assert snapshot["reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]
    assert snapshot["failure_type"] == "file_quality"
    assert "SCANNED_PDF_DETECTED" not in str(snapshot["checker_message"])
