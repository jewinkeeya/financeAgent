from __future__ import annotations

from collections.abc import MutableSequence

from keeya_skills.ingestion.bank_statement_router import route_bank_statement_pdf


def test_route_bank_statement_pdf_keeps_electronic_text_layer_off_ocr_fallback() -> None:
    fallback_calls: list[bytes] = []
    electronic_text = "\n".join(
        [
            "Statement period 2024-03-01 to 2024-03-31",
            "Opening balance 1250.40 EUR",
            "2024-03-15 CARD SHOP -12.34 EUR",
        ]
    )

    def fail_if_called(
        pdf_bytes: bytes,
        *,
        max_pages: int,
        warning_sink: MutableSequence[dict[str, object]],
    ) -> dict[str, object] | None:
        fallback_calls.append(pdf_bytes)
        return None

    outcome = route_bank_statement_pdf(
        pdf_bytes=b"%PDF fake electronic",
        pdf_text_per_page=[electronic_text],
        source_file_id="source-electronic",
        ocr_runner=fail_if_called,
    )

    assert fallback_calls == []
    assert outcome.status == "parsed"
    assert outcome.text_source == "pdf_text_layer"
    assert outcome.parse_output is not None
    first_row = outcome.parse_output.normalized_rows[0].normalized_value
    assert first_row["transaction_date"] == "2024-03-15"
    assert first_row["amount"] == -12.34


def test_route_bank_statement_pdf_runs_ocr_fallback_for_scanned_pdf() -> None:
    seen_calls: list[bytes] = []

    def fake_ocr_runner(
        pdf_bytes: bytes,
        *,
        max_pages: int,
        warning_sink: MutableSequence[dict[str, object]],
    ) -> dict[str, object] | None:
        seen_calls.append(pdf_bytes)
        assert max_pages == 20
        return {
            "extracted_text": "\n".join(
                [
                    "Statement period 2024-03-01 to 2024-03-31",
                    "Opening balance 1250.40 EUR",
                    "2024-03-15 CARD SHOP -12.34 EUR",
                ]
            ),
            "provider": "gemini",
            "model": "bank-statement-ocr-model",
        }

    outcome = route_bank_statement_pdf(
        pdf_bytes=b"%PDF fake scanned",
        pdf_text_per_page=[""],
        source_file_id="source-scanned",
        ocr_runner=fake_ocr_runner,
    )

    assert outcome.status == "parsed"
    assert outcome.reason is None
    assert outcome.parse_output is not None
    assert outcome.ocr_metadata == {
        "provider": "gemini",
        "model": "bank-statement-ocr-model",
    }
    assert outcome.text_source == "ocr_fallback"
    assert seen_calls == [b"%PDF fake scanned"]


def test_route_bank_statement_pdf_returns_human_review_when_scanned_ocr_fails() -> None:
    def failing_ocr_runner(
        _pdf_bytes: bytes,
        *,
        max_pages: int,
        warning_sink: MutableSequence[dict[str, object]],
    ) -> dict[str, object] | None:
        assert max_pages == 20
        warning_sink.append(
            {"code": "page_ocr_failed", "page_number": 1, "provider": "fake_ocr"}
        )
        return None

    outcome = route_bank_statement_pdf(
        pdf_bytes=b"%PDF fake scanned",
        pdf_text_per_page=["short"],
        source_file_id="source-scanned-fail",
        ocr_runner=failing_ocr_runner,
    )

    assert outcome.status == "needs_human_review"
    assert outcome.reason == "SCANNED_PDF_UNRECOGNIZED"
    assert outcome.parse_output is None
    assert outcome.warnings == (
        {"code": "page_ocr_failed", "page_number": 1, "provider": "fake_ocr"},
    )
