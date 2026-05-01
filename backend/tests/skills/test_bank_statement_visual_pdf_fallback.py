from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import cast

import pytest

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.bank_statement_parser import parse_bank_statement_text
from keeya_skills.ingestion.bank_statement_pipeline_outcome import (
    SCANNED_PDF_NO_TABLE as OUTCOME_SCANNED_PDF_NO_TABLE,
)
from keeya_skills.ingestion.bank_statement_pipeline_outcome import (
    SCANNED_PDF_VISUAL_EMPTY as OUTCOME_SCANNED_PDF_VISUAL_EMPTY,
)
from keeya_skills.ingestion.bank_statement_pipeline_outcome import (
    SCANNED_PDF_VISUAL_FALLBACK as OUTCOME_SCANNED_PDF_VISUAL_FALLBACK,
)
from keeya_skills.ingestion.bank_statement_pipeline_outcome import (
    scanned_pdf_no_table_outcome,
    scanned_pdf_visual_empty_outcome,
    scanned_pdf_visual_fallback_outcome,
)
from keeya_skills.ingestion.bank_statement_service import run_parse_bank_statement
from keeya_skills.ingestion.bank_statement_visual_pdf_fallback import (
    BANK_STATEMENT_VISUAL_PDF_PROMPT_REF,
    SCANNED_PDF_NO_TABLE,
    SCANNED_PDF_VISUAL_EMPTY,
    SCANNED_PDF_VISUAL_FALLBACK,
    BankStatementVisualProviderResult,
    run_bank_statement_visual_pdf_fallback,
)


class _FakeVisualProvider:
    def __init__(
        self,
        result: BankStatementVisualProviderResult | None = None,
        *,
        exc: Exception | None = None,
    ) -> None:
        self._result = result
        self._exc = exc
        self.calls: list[dict[str, object]] = []

    def extract_bank_statement_pdf(
        self,
        *,
        pdf_bytes: bytes,
        source_file_id: str,
        file_name: str | None,
        prompt: str,
        prompt_ref: str,
    ) -> BankStatementVisualProviderResult:
        self.calls.append(
            {
                "pdf_bytes": len(pdf_bytes),
                "source_file_id": source_file_id,
                "file_name": file_name,
                "prompt": prompt,
                "prompt_ref": prompt_ref,
            }
        )
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        return self._result


def _context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _mapping(value: object) -> dict[str, object]:
    return dict(cast(Mapping[str, object], value))


def _sequence(value: object) -> Sequence[object]:
    return tuple(cast(Sequence[object], value))


def _provider_result(
    *,
    rows: Sequence[Mapping[str, object]] = (),
    text: str | None = None,
    error_code: str | None = None,
) -> BankStatementVisualProviderResult:
    return BankStatementVisualProviderResult(
        provider="fake_visual",
        model="fake-bank-vision",
        rows=tuple(dict(row) for row in rows),
        text=text,
        pages_processed=1 if rows or text else 0,
        error_code=error_code,
        trace={"fixture": "bank_statement_visual_pdf"},
    )


def test_visual_pdf_fallback_converts_table_rows_to_csv_like_text() -> None:
    """
    测试说明：
    扫描 PDF 视觉兜底只能把 provider 行级表格转换成 parser raw text，
    不能绕过银行流水 CSV 映射、checker 或 confirmed_value 信任边界。
    """
    provider = _FakeVisualProvider(
        _provider_result(
            rows=(
                {
                    "date": "2024-03-15",
                    "description": "CARD SHOP",
                    "amount": "-12.34",
                    "currency": "EUR",
                    "reference": "R-001",
                    "counterparty": "Card Shop",
                    "balance": "1450.40",
                },
                {
                    "transaction_date": "2024-03-16",
                    "narrative": "CLIENT PAYMENT",
                    "credit": "200.00",
                    "currency": "EUR",
                    "ref": "R-002",
                    "counterparty": "Client SAS",
                    "balance": "1650.40",
                },
            )
        )
    )

    result = run_bank_statement_visual_pdf_fallback(
        pdf_bytes=b"%PDF-1.7\nscanned bytes\n%%EOF",
        source_file_id="scan-success",
        file_name="statement.pdf",
        provider=provider,
    )

    assert result.reason_code is None
    assert result.csv_like_text is not None
    assert result.csv_like_text.splitlines()[0] == (
        "Date,Description,Amount,Currency,Reference,Counterparty,Balance"
    )
    assert "2024-03-15,CARD SHOP,-12.34,EUR,R-001,Card Shop,1450.40" in result.csv_like_text
    assert "2024-03-16,CLIENT PAYMENT,200.00,EUR,R-002,Client SAS,1650.40" in (
        result.csv_like_text
    )
    assert result.prompt_ref == BANK_STATEMENT_VISUAL_PDF_PROMPT_REF
    assert provider.calls[0]["prompt_ref"] == BANK_STATEMENT_VISUAL_PDF_PROMPT_REF


def test_parse_bank_statement_scanned_pdf_reenters_parser_and_checker_after_visual_rows() -> None:
    """
    测试说明：
    service 是唯一能拿到 PDF bytes 的接线点；扫描件视觉识别成功后必须转成
    CSV-like 文本，重新进入 parse_bank_statement_text 与 checker，而不是生成
    任何确认值或 PRD09 下游结果。
    """
    provider = _FakeVisualProvider(
        _provider_result(
            rows=(
                {
                    "date": "2024-03-15",
                    "description": "CARD SHOP",
                    "amount": "-12.34",
                    "currency": "EUR",
                    "reference": "R-001",
                    "counterparty": "Card Shop",
                },
                {
                    "date": "2024-03-16",
                    "description": "CLIENT PAYMENT",
                    "amount": "200.00",
                    "currency": "EUR",
                    "reference": "R-002",
                    "counterparty": "Client SAS",
                },
            )
        )
    )

    result = run_parse_bank_statement(
        _context(),
        {
            "source_file_id": "scan-service-success",
            "file_text": "%PDF-1.7\n",
            "file_bytes": b"%PDF-1.7\nscanned bytes\n%%EOF",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
            "_visual_pdf_provider": provider,
        },
    )

    payload = _mapping(result.payload)
    checker = _mapping(payload["checker"])
    transactions = [_mapping(transaction) for transaction in _sequence(payload["transactions"])]
    ocr_fallback = _mapping(payload["ocr_fallback"])

    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert len(transactions) == 2
    assert transactions[0]["transaction_date"] == "2024-03-15"
    assert transactions[0]["amount"] == -12.34
    assert ocr_fallback["reason_code"] is None
    assert ocr_fallback["prompt_ref"] == BANK_STATEMENT_VISUAL_PDF_PROMPT_REF
    assert "confirmed_values" not in payload


@pytest.mark.parametrize(
    ("provider_result", "expected_reason"),
    (
        (_provider_result(text=""), SCANNED_PDF_VISUAL_EMPTY),
        (_provider_result(text=None, error_code="empty_extracted_text"), SCANNED_PDF_VISUAL_EMPTY),
        (
            _provider_result(text="Monthly account summary without transactions"),
            SCANNED_PDF_NO_TABLE,
        ),
        (
            _provider_result(
                rows=(
                    {
                        "date": "2024-03-15",
                        "description": "CARD SHOP",
                        "amount": "-12.34",
                    },
                ),
                error_code="provider_partial_error",
            ),
            SCANNED_PDF_VISUAL_FALLBACK,
        ),
    ),
)
def test_visual_pdf_fallback_reports_exact_reason_codes(
    provider_result: BankStatementVisualProviderResult,
    expected_reason: str,
) -> None:
    provider = _FakeVisualProvider(provider_result)

    result = run_bank_statement_visual_pdf_fallback(
        pdf_bytes=b"%PDF-1.7\nscanned bytes\n%%EOF",
        source_file_id="scan-failure",
        file_name="statement.pdf",
        provider=provider,
    )

    assert result.csv_like_text is None
    assert result.reason_code == expected_reason


def test_visual_pdf_fallback_provider_exception_reports_fallback_reason() -> None:
    provider = _FakeVisualProvider(exc=TimeoutError("provider timeout"))

    result = run_bank_statement_visual_pdf_fallback(
        pdf_bytes=b"%PDF-1.7\nscanned bytes\n%%EOF",
        source_file_id="scan-provider-error",
        file_name="statement.pdf",
        provider=provider,
    )

    assert result.csv_like_text is None
    assert result.reason_code == SCANNED_PDF_VISUAL_FALLBACK
    assert result.provider_trace["error_type"] == "TimeoutError"


@pytest.mark.parametrize(
    ("provider_result", "expected_reason"),
    (
        (_provider_result(text=""), SCANNED_PDF_VISUAL_EMPTY),
        (
            _provider_result(text="Monthly account summary without transactions"),
            SCANNED_PDF_NO_TABLE,
        ),
    ),
)
def test_parse_bank_statement_scanned_pdf_failure_reasons_are_preserved(
    provider_result: BankStatementVisualProviderResult,
    expected_reason: str,
) -> None:
    result = run_parse_bank_statement(
        _context(),
        {
            "source_file_id": "scan-service-failure",
            "file_text": "%PDF-1.7\n",
            "file_bytes": b"%PDF-1.7\nscanned bytes\n%%EOF",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
            "_visual_pdf_provider": _FakeVisualProvider(provider_result),
        },
    )

    payload = _mapping(result.payload)
    checker = _mapping(payload["checker"])
    ocr_fallback = _mapping(payload["ocr_fallback"])

    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == [expected_reason]
    assert ocr_fallback["reason_code"] == expected_reason


def test_visual_pdf_fallback_never_emits_deprecated_compound_reason_names() -> None:
    provider = _FakeVisualProvider(
        _provider_result(text="Monthly account summary without transactions")
    )

    fallback_result = run_bank_statement_visual_pdf_fallback(
        pdf_bytes=b"%PDF-1.7\nscanned bytes\n%%EOF",
        source_file_id="scan-regression",
        file_name="statement.pdf",
        provider=provider,
    )
    service_result = run_parse_bank_statement(
        _context(),
        {
            "source_file_id": "scan-service-regression",
            "file_text": "%PDF-1.7\n",
            "file_bytes": b"%PDF-1.7\nscanned bytes\n%%EOF",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
            "_visual_pdf_provider": provider,
        },
    )

    serialized = json.dumps(
        {"fallback": fallback_result.snapshot(), "service": service_result.payload},
        sort_keys=True,
    )
    assert "SCANNED_PDF_VISUAL_FALLBACK_EMPTY" not in serialized
    assert "SCANNED_PDF_VISUAL_FALLBACK_NO_TABLE" not in serialized


def test_pipeline_outcome_exposes_scanned_pdf_visual_reason_constructors() -> None:
    """
    测试说明：
    pipeline outcome 层必须暴露三类扫描 PDF 视觉兜底 outcome，供后续调用方
    复用同一 reason code，不在 router/checker/API 层各自拼字符串。
    """
    parse_output = parse_bank_statement_text(
        detected_format="csv",
        file_text="Date,Description,Amount\n2024-03-15,CARD SHOP,-12.34\n",
        source_file_id="scan-outcome",
    )

    success = scanned_pdf_visual_fallback_outcome(
        parse_output=parse_output,
        ocr_metadata={"provider": "fake_visual"},
    )
    empty = scanned_pdf_visual_empty_outcome(warnings=({"provider": "fake_visual"},))
    no_table = scanned_pdf_no_table_outcome(warnings=({"provider": "fake_visual"},))

    assert OUTCOME_SCANNED_PDF_VISUAL_FALLBACK == SCANNED_PDF_VISUAL_FALLBACK
    assert OUTCOME_SCANNED_PDF_VISUAL_EMPTY == SCANNED_PDF_VISUAL_EMPTY
    assert OUTCOME_SCANNED_PDF_NO_TABLE == SCANNED_PDF_NO_TABLE
    assert success.status == "parsed"
    assert success.text_source == "ocr_fallback"
    assert success.ocr_metadata == {
        "reason_code": SCANNED_PDF_VISUAL_FALLBACK,
        "provider": "fake_visual",
    }
    assert empty.status == "needs_human_review"
    assert empty.reason == SCANNED_PDF_VISUAL_EMPTY
    assert no_table.status == "needs_human_review"
    assert no_table.reason == SCANNED_PDF_NO_TABLE
