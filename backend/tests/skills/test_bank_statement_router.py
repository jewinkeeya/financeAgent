from pathlib import Path

from keeya_skills.ingestion.bank_statement_router import (
    SCANNED_PDF_DETECTED,
    SCANNED_PDF_UNRECOGNIZED,
    STATEMENT_LAYOUT_UNRECOGNIZED,
    UNSUPPORTED_FORMAT,
    UPSTREAM_RETRY_EXHAUSTED,
    UPSTREAM_TIMEOUT,
    detect_bank_statement_format,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "bank_statement"


def test_detect_bank_statement_format_routes_by_extension() -> None:
    """
    测试说明：
    测试场景标识：
    test_detect_bank_statement_format_routes_by_extension
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    electronic_text = (FIXTURE_DIR / "sample_electronic.pdf.txt").read_text()

    assert (
        detect_bank_statement_format(
            file_name="statement.PDF",
            file_bytes_head=b"",
            file_text=electronic_text,
        )
        == "pdf_electronic"
    )
    assert (
        detect_bank_statement_format(file_name="statement.csv", file_bytes_head=b"", file_text=None)
        == "csv"
    )
    assert (
        detect_bank_statement_format(file_name="statement.ofx", file_bytes_head=b"", file_text=None)
        == "ofx"
    )


def test_detect_bank_statement_format_uses_file_headers_when_extension_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_detect_bank_statement_format_uses_file_headers_when_extension_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    electronic_text = (FIXTURE_DIR / "sample_electronic.pdf.txt").read_text()

    assert (
        detect_bank_statement_format(
            file_name="statement",
            file_bytes_head=b"%PDF-1.7\n%",
            file_text=electronic_text,
        )
        == "pdf_electronic"
    )
    assert (
        detect_bank_statement_format(
            file_name="statement",
            file_bytes_head=b"OFXHEADER:100\nDATA:OFXSGML",
            file_text=None,
        )
        == "ofx"
    )
    assert (
        detect_bank_statement_format(
            file_name="statement",
            file_bytes_head=b"<?OFX OFXHEADER:100",
            file_text=None,
        )
        == "ofx"
    )


def test_detect_bank_statement_format_marks_pdf_without_usable_text_as_scanned() -> None:
    """
    测试说明：
    测试场景标识：
    test_detect_bank_statement_format_marks_pdf_without_usable_text_as_scanned
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scanned_text = (FIXTURE_DIR / "sample_scanned.pdf.txt").read_text()

    assert (
        detect_bank_statement_format(
            file_name="statement.pdf",
            file_bytes_head=b"",
            file_text=scanned_text,
        )
        == "pdf_scanned"
    )


def test_detect_bank_statement_format_returns_unsupported_for_unknown_inputs() -> None:
    """
    测试说明：
    测试场景标识：
    test_detect_bank_statement_format_returns_unsupported_for_unknown_inputs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert (
        detect_bank_statement_format(
            file_name="statement.xlsx",
            file_bytes_head=b"PK\x03\x04",
            file_text=None,
        )
        == "xlsx"
    )
    assert (
        detect_bank_statement_format(
            file_name="statement.xls",
            file_bytes_head=b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1Workbook",
            file_text=None,
        )
        == "xlsx"
    )
    assert (
        detect_bank_statement_format(
            file_name="statement.ods",
            file_bytes_head=b"PK\x03\x04",
            file_text=None,
        )
        == UNSUPPORTED_FORMAT
    )
    # 中文注释：QIF/TSV/TXT/text/plain 当前不属于 PRD08 银行流水主链白名单，
    # 即使内容带分隔符或旧银行导出痕迹，也必须由 router 先拒绝。
    assert (
        detect_bank_statement_format(
            file_name="statement.qif",
            file_bytes_head=b"!Type:Bank\nD2026-01-01\nT-12.50\n",
            file_text="!Type:Bank\nD2026-01-01\nT-12.50\n",
            mime_type="application/qif",
        )
        == UNSUPPORTED_FORMAT
    )
    assert (
        detect_bank_statement_format(
            file_name="statement.tsv",
            file_bytes_head=b"Date\tDescription\tAmount\n2026-01-01\tCafe\t-12.50\n",
            file_text="Date\tDescription\tAmount\n2026-01-01\tCafe\t-12.50\n",
            mime_type="text/tab-separated-values",
        )
        == UNSUPPORTED_FORMAT
    )
    assert (
        detect_bank_statement_format(
            file_name="statement",
            file_bytes_head=b"random text",
            file_text=None,
        )
        == UNSUPPORTED_FORMAT
    )


def test_router_error_and_upstream_error_constants_are_stable() -> None:
    """
    测试说明：
    测试场景标识：
    test_router_error_and_upstream_error_constants_are_stable
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert UNSUPPORTED_FORMAT == "UNSUPPORTED_FORMAT"
    assert SCANNED_PDF_DETECTED == "SCANNED_PDF_DETECTED"
    assert SCANNED_PDF_UNRECOGNIZED == "SCANNED_PDF_UNRECOGNIZED"
    assert STATEMENT_LAYOUT_UNRECOGNIZED == "STATEMENT_LAYOUT_UNRECOGNIZED"
    assert UPSTREAM_TIMEOUT == "UPSTREAM_TIMEOUT"
    assert UPSTREAM_RETRY_EXHAUSTED == "UPSTREAM_RETRY_EXHAUSTED"
