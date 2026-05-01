from __future__ import annotations

from keeya_skills.ingestion.invoice_xlsx_extractor import (
    EXCEL_PARSE_FAIL,
    INVOICE_XLSX_AMBIGUOUS_LAYOUT,
    INVOICE_XLSX_NO_INVOICE_FIELDS,
    extract_invoice_fields_from_xlsx,
)

from .excel_fixture_helpers import build_xlsx_workbook, read_biff8_xls_receipt_workbook


def test_extracts_invoice_fields_from_xlsx_with_trace_metadata() -> None:
    workbook = build_xlsx_workbook(
        [
            (
                "Invoice",
                [
                    ["Document", "Invoice"],
                    ["Vendor", "Acme SAS"],
                    ["Buyer", "Demo SARL"],
                    ["Invoice number", "INV-2026-001"],
                    ["Invoice date", "2026-04-25"],
                    ["Amount HT", "100.00"],
                    ["VAT amount", "20.00"],
                    ["Total TTC", "120.00"],
                    ["Currency", "EUR"],
                ],
            )
        ]
    )

    extraction = extract_invoice_fields_from_xlsx(
        workbook,
        source_filename="invoice.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    assert extraction.reason_code is None
    assert extraction.raw_values["supplier_name"] == "Acme SAS"
    assert extraction.raw_values["invoice_number"] == "INV-2026-001"
    assert extraction.raw_values["invoice_date"] == "2026-04-25"
    assert extraction.raw_values["amount_ht"] == "100.00"
    assert extraction.raw_values["tva_amount"] == "20.00"
    assert extraction.raw_values["amount_ttc"] == "120.00"
    assert extraction.raw_values["currency"] == "EUR"
    assert extraction.raw_values["document_kind"] == "facture"
    assert extraction.raw_values["parsing_notes"] == "deterministic_xlsx_parse"
    assert extraction.trace["trace_type"] == "deterministic_xlsx_parse"
    assert extraction.trace["selected_sheet_name"] == "Invoice"
    assert extraction.trace["matched_field_count"] >= 7
    assert extraction.trace["excel_format"] == "xlsx"
    assert isinstance(extraction.trace["parser_version"], str)


def test_extracts_receipt_fields_from_legacy_xls_without_visual_provider_shape() -> None:
    extraction = extract_invoice_fields_from_xlsx(
        read_biff8_xls_receipt_workbook(),
        source_filename="receipt.xls",
        mime_type="application/vnd.ms-excel",
    )

    assert extraction.reason_code is None
    assert extraction.raw_values["supplier_name"] == "Corner Shop"
    assert extraction.raw_values["invoice_date"] == "25/04/2026"
    assert extraction.raw_values["amount_ttc"] == "18.40"
    assert extraction.raw_values["currency"] == "EUR"
    assert extraction.raw_values["document_kind"] == "receipt"
    assert extraction.trace["excel_format"] == "xls"


def test_returns_no_invoice_fields_reason_for_workbook_without_core_labels() -> None:
    workbook = build_xlsx_workbook(
        [
            (
                "Inventory",
                [
                    ["SKU", "Quantity"],
                    ["A-1", 4],
                    ["B-2", 9],
                ],
            )
        ]
    )

    extraction = extract_invoice_fields_from_xlsx(
        workbook,
        source_filename="inventory.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    assert extraction.reason_code == INVOICE_XLSX_NO_INVOICE_FIELDS
    assert extraction.raw_values == {}
    assert extraction.trace["trace_type"] == "deterministic_xlsx_parse"
    assert extraction.trace["matched_field_count"] == 0


def test_returns_ambiguous_layout_reason_when_best_sheets_tie() -> None:
    # 中文注释：两个 sheet 都像凭证且命中度完全相同，不能随机选首个 sheet，
    # 否则同一 workbook 的候选值会依赖 sheet 顺序而不可审计。
    workbook = build_xlsx_workbook(
        [
            (
                "Invoice A",
                [
                    ["Vendor", "Vendor A"],
                    ["Invoice date", "2026-04-25"],
                    ["Total TTC", "12.00"],
                ],
            ),
            (
                "Invoice B",
                [
                    ["Vendor", "Vendor B"],
                    ["Invoice date", "2026-04-25"],
                    ["Total TTC", "12.00"],
                ],
            ),
        ]
    )

    extraction = extract_invoice_fields_from_xlsx(
        workbook,
        source_filename="multi.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    assert extraction.reason_code == INVOICE_XLSX_AMBIGUOUS_LAYOUT
    assert extraction.raw_values == {}
    assert extraction.trace["candidate_sheet_names"] == ["Invoice A", "Invoice B"]


def test_returns_parse_fail_reason_for_damaged_workbook_bytes() -> None:
    extraction = extract_invoice_fields_from_xlsx(
        b"not an excel workbook",
        source_filename="broken.xlsx",
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    assert extraction.reason_code == EXCEL_PARSE_FAIL
    assert extraction.raw_values == {}
    assert extraction.trace["trace_type"] == "deterministic_xlsx_parse"
    assert extraction.trace["selected_sheet_name"] is None
