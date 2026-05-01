from pathlib import Path

from keeya_skills.ingestion.bank_statement_pdf_text_probe import probe_pdf_text

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "bank_statement"


def test_probe_pdf_text_returns_scanned_when_all_pages_are_short() -> None:
    """
    测试说明：
    测试场景标识：
    test_probe_pdf_text_returns_scanned_when_all_pages_are_short
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert probe_pdf_text(pdf_text_per_page=["short text", "page two"]) == "scanned"


def test_probe_pdf_text_returns_scanned_when_total_text_is_short_and_has_no_digits() -> None:
    """
    测试说明：
    测试场景标识：
    test_probe_pdf_text_returns_scanned_when_total_text_is_short_and_has_no_digits
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    text_without_digits = "word " * 16

    assert len(text_without_digits) > 50
    assert len(text_without_digits) < 100
    assert probe_pdf_text(pdf_text_per_page=[text_without_digits]) == "scanned"


def test_probe_pdf_text_returns_electronic_when_medium_length_text_contains_digits() -> None:
    """
    测试说明：
    测试场景标识：
    test_probe_pdf_text_returns_electronic_when_medium_length_text_contains_digits
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    text_with_digits = "Invoice 2024 amount 45 EUR ledger summary statement detail line item"

    assert len(text_with_digits) >= 50
    assert len(text_with_digits) < 100
    assert probe_pdf_text(pdf_text_per_page=[text_with_digits]) == "electronic"


def test_probe_pdf_text_uses_fixture_samples_for_scanned_and_electronic_pdf_text() -> None:
    """
    测试说明：
    测试场景标识：
    test_probe_pdf_text_uses_fixture_samples_for_scanned_and_electronic_pdf_text
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scanned_text = (FIXTURE_DIR / "sample_scanned.pdf.txt").read_text()
    electronic_text = (FIXTURE_DIR / "sample_electronic.pdf.txt").read_text()

    assert probe_pdf_text(pdf_text_per_page=[scanned_text]) == "scanned"
    assert probe_pdf_text(pdf_text_per_page=[electronic_text]) == "electronic"
