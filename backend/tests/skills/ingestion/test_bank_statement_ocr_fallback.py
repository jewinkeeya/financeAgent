from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from keeya_skills.ingestion._archive.bank_statement_ocr_fallback import (
    BANK_STATEMENT_SCAN_TASK_KIND,
    OcrFallbackResult,
    run_ocr_on_scanned_pdf,
)
from keeya_skills.ingestion.ocr_provider import OcrProviderError


class FakeBankStatementScanProvider:
    def __init__(self, responses: Sequence[object]) -> None:
        self.provider_name = "fake_ocr"
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def extract_text_from_pdf_page(
        self,
        *,
        page_bytes: bytes,
        page_number: int,
        task_kind: str,
        timeout_seconds: float,
    ) -> dict[str, object]:
        self.calls.append(
            {
                "page_bytes": page_bytes,
                "page_number": page_number,
                "task_kind": task_kind,
                "timeout_seconds": timeout_seconds,
            }
        )
        response = self.responses[page_number - 1]
        if isinstance(response, BaseException):
            raise response
        return dict(response)  # type: ignore[arg-type]


def test_run_ocr_on_scanned_pdf_returns_text_per_page_and_provider_metadata() -> None:
    provider = FakeBankStatementScanProvider(
        [
            {"text": "2024-03-15 CARD SHOP -12.34 EUR", "confidence": 0.91, "latency_ms": 11},
            {"text": "2024-03-16 CLIENT PAYMENT 200.00 EUR", "confidence": 0.81, "latency_ms": 13},
        ]
    )

    result = run_ocr_on_scanned_pdf(
        b"%PDF fake",
        provider=provider,
        page_splitter=lambda _pdf_bytes: [b"page-1", b"page-2"],
    )

    assert result is not None
    assert result["text_per_page"] == [
        "2024-03-15 CARD SHOP -12.34 EUR",
        "2024-03-16 CLIENT PAYMENT 200.00 EUR",
    ]
    assert result["ocr_provider"] == "fake_ocr"
    assert result["ocr_confidence"] == pytest.approx(0.86)
    assert result["pages_attempted"] == 2
    assert result["pages_succeeded"] == 2
    assert {call["task_kind"] for call in provider.calls} == {BANK_STATEMENT_SCAN_TASK_KIND}


def test_run_ocr_on_scanned_pdf_keeps_successful_pages_when_one_page_fails() -> None:
    provider = FakeBankStatementScanProvider(
        [
            OcrProviderError(
                provider="fake_ocr",
                error_code="page_failed",
                message="page failed",
            ),
            {"text": "2024-03-16 CLIENT PAYMENT 200.00 EUR", "confidence": 0.75},
        ]
    )
    warnings: list[dict[str, object]] = []

    result = run_ocr_on_scanned_pdf(
        b"%PDF fake",
        provider=provider,
        page_splitter=lambda _pdf_bytes: [b"page-1", b"page-2"],
        warning_sink=warnings,
    )

    assert result is not None
    assert result["text_per_page"] == ["2024-03-16 CLIENT PAYMENT 200.00 EUR"]
    assert result["pages_attempted"] == 2
    assert result["pages_succeeded"] == 1
    assert result["warnings"] == warnings
    assert warnings == [
        {
            "code": "page_ocr_failed",
            "page_number": 1,
            "provider": "fake_ocr",
            "error_code": "page_failed",
        }
    ]


def test_run_ocr_on_scanned_pdf_returns_none_when_all_pages_fail() -> None:
    provider = FakeBankStatementScanProvider(
        [
            OcrProviderError(
                provider="fake_ocr",
                error_code="page_failed",
                message="page failed",
            ),
            {"text": "   ", "confidence": 0.2},
        ]
    )
    warnings: list[dict[str, object]] = []

    result = run_ocr_on_scanned_pdf(
        b"%PDF fake",
        provider=provider,
        page_splitter=lambda _pdf_bytes: [b"page-1", b"page-2"],
        warning_sink=warnings,
    )

    assert result is None
    assert warnings == [
        {
            "code": "page_ocr_failed",
            "page_number": 1,
            "provider": "fake_ocr",
            "error_code": "page_failed",
        },
        {
            "code": "page_ocr_empty_text",
            "page_number": 2,
            "provider": "fake_ocr",
        },
    ]


def test_run_ocr_on_scanned_pdf_limits_provider_calls_to_max_pages() -> None:
    provider = FakeBankStatementScanProvider(
        [{"text": f"2024-03-{day:02d} PAYMENT {day}.00 EUR"} for day in range(1, 26)]
    )

    result = run_ocr_on_scanned_pdf(
        b"%PDF fake",
        max_pages=20,
        provider=provider,
        page_splitter=lambda _pdf_bytes: [f"page-{day}".encode() for day in range(1, 26)],
    )

    assert result is not None
    assert len(provider.calls) == 20
    assert result["pages_attempted"] == 20
    assert result["pages_succeeded"] == 20
    assert result["warnings"] == [
        {"code": "max_pages_truncated", "max_pages": 20, "pages_detected": 25}
    ]


def test_run_ocr_on_scanned_pdf_uses_pdf_page_markers_without_injected_splitter() -> None:
    provider = FakeBankStatementScanProvider(
        [{"text": f"2024-03-{day:02d} PAYMENT {day}.00 EUR"} for day in range(1, 26)]
    )
    pdf_bytes = b"%PDF-1.7\n" + b"\n".join(
        f"{day} 0 obj << /Type /Page >> endobj".encode() for day in range(1, 26)
    )

    result = run_ocr_on_scanned_pdf(
        pdf_bytes,
        max_pages=20,
        provider=provider,
    )

    assert result is not None
    assert len(provider.calls) == 20
    assert [call["page_number"] for call in provider.calls] == list(range(1, 21))
    assert {call["page_bytes"] for call in provider.calls} == {pdf_bytes}
    assert result["pages_attempted"] == 20
    assert result["pages_succeeded"] == 20
    assert result["warnings"] == [
        {"code": "max_pages_truncated", "max_pages": 20, "pages_detected": 25}
    ]


def test_run_ocr_on_scanned_pdf_counts_provider_call_latency() -> None:
    provider = FakeBankStatementScanProvider(
        [{"text": "2024-03-15 CARD SHOP -12.34 EUR", "confidence": 0.91}]
    )
    clock_values = iter([0.0, 0.0, 1.25])

    result = run_ocr_on_scanned_pdf(
        b"%PDF fake",
        provider=provider,
        page_splitter=lambda _pdf_bytes: [b"page-1"],
        monotonic=lambda: next(clock_values),
    )

    assert result is not None
    assert result["ocr_latency_ms"] == 1250


def test_run_ocr_on_scanned_pdf_enforces_timeout_without_waiting() -> None:
    provider = FakeBankStatementScanProvider(
        [{"text": "2024-03-15 CARD SHOP -12.34 EUR", "confidence": 0.91}]
    )
    clock_values = iter([0.0, 91.0])
    warnings: list[dict[str, object]] = []

    result = run_ocr_on_scanned_pdf(
        b"%PDF fake",
        provider=provider,
        page_splitter=lambda _pdf_bytes: [b"page-1"],
        monotonic=lambda: next(clock_values),
        warning_sink=warnings,
    )

    assert result is None
    assert provider.calls == []
    assert warnings == [{"code": "ocr_timeout", "timeout_seconds": 90.0, "page_number": 1}]


def test_bank_statement_ocr_fallback_disabled_provider_returns_service_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_ocr_fallback_disabled_provider_returns_service_result
    归档 diagnostic 测试保留 service-facing fallback 结果字段，不允许生产主链引用。
    若失败通常说明归档 fallback 的诊断契约或脱敏 trace 发生回归。
    """
    monkeypatch.setenv("KEEYA_BANK_OCR_PROVIDER", "disabled")

    result = run_ocr_on_scanned_pdf(
        file_text="%PDF-1.7\n1 0 obj\n<< /Type /Page >>\n%%EOF",
        file_name="statement.pdf",
        mime_type="application/pdf",
        source_file_path=None,
    )

    assert isinstance(result, OcrFallbackResult)
    assert result.extracted_text is None
    assert result.pages_processed == 0
    assert result.provider == "disabled"
    assert result.error_code == "provider_disabled"
    assert result.trace["provider"] == "disabled"
    assert "statement.pdf" not in str(result.trace)


def test_bank_statement_ocr_fallback_fake_success_extracts_parser_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_ocr_fallback_fake_success_extracts_parser_text
    归档 diagnostic 测试保留 fake_success 能产出 parser 原始文本的旧契约。
    若失败通常说明归档 fallback 无法再用于离线诊断或历史回归定位。
    """
    source_path = tmp_path / "scanned-statement.pdf"
    source_path.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Page >>\n%%EOF")
    monkeypatch.setenv("KEEYA_BANK_OCR_PROVIDER", "fake_success")

    result = run_ocr_on_scanned_pdf(
        file_text=None,
        file_name="statement.pdf",
        mime_type="application/pdf",
        source_file_path=str(source_path),
    )

    assert isinstance(result, OcrFallbackResult)
    assert result.provider == "fake_success"
    assert result.error_code is None
    assert result.pages_processed == 1
    assert result.extracted_text is not None
    assert "2024-03-15 CARD SHOP -12.34 EUR" in result.extracted_text
    assert result.trace["provider"] == "fake_success"
    assert str(source_path) not in str(result.trace)


def test_bank_statement_ocr_fallback_fake_null_reports_empty_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_ocr_fallback_fake_null_reports_empty_text
    归档 diagnostic 测试保留 fake_null 的结构化空文本错误码。
    若失败通常说明扫描 PDF 诊断结果不再能稳定解释 provider 空响应。
    """
    source_path = tmp_path / "scanned-empty.pdf"
    source_path.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Page >>\n%%EOF")
    monkeypatch.setenv("KEEYA_BANK_OCR_PROVIDER", "fake_null")

    result = run_ocr_on_scanned_pdf(
        file_text=None,
        file_name="statement.pdf",
        mime_type="application/pdf",
        source_file_path=str(source_path),
    )

    assert isinstance(result, OcrFallbackResult)
    assert result.extracted_text is None
    assert result.pages_processed == 1
    assert result.provider == "fake_null"
    assert result.error_code == "empty_extracted_text"
    assert result.trace["provider"] == "fake_null"
