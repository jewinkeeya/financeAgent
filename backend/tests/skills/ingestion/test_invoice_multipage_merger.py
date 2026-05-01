from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import cast

from keeya_skills.ingestion.invoice_legal_element_validator import validate_legal_elements
from keeya_skills.ingestion.invoice_multipage_merger import (
    merge_pages,
    merge_pages_with_evidence,
)
from keeya_skills.ingestion.invoice_ocr_checker import run_invoice_ocr_checker

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "multipage_invoices"


def _load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text()))


def _pages(fixture: dict[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], fixture["per_page_raw_values"])


def _page_meta(fixture: dict[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], fixture["page_meta"])


def test_merge_pages_takes_first_page_headers_last_page_totals_and_concatenates_lines() -> None:
    fixture = _load_fixture("clean_2_pages.json")

    merged = merge_pages(_pages(fixture), _page_meta(fixture))

    assert merged["supplier_name"] == "FOURNISSEUR ANONYME SAS"
    assert merged["invoice_number"] == "ANON-2026-0001"
    assert merged["invoice_date"] == "2026-04-01"
    assert merged["amount_ht"] == "300.00"
    assert merged["tva_amount"] == "60.00"
    assert merged["amount_ttc"] == "360.00"
    assert [
        cast(dict[str, object], item)["description"]
        for item in cast(list[object], merged["line_items"])
    ] == [
        "Prestation anonyme A",
        "Prestation anonyme B",
        "Prestation anonyme C",
    ]


def test_merge_pages_uses_unique_majority_header_value_and_records_conflict() -> None:
    fixture = _load_fixture("header_conflict_3_pages.json")

    result = merge_pages_with_evidence(_pages(fixture), _page_meta(fixture))

    assert result.raw_values["supplier_name"] == "FOURNISSEUR ANONYME B"
    assert result.evidence["pages_processed"] == 3
    assert result.evidence["conflicts"] == [
        {
            "reason": "multipage_conflict",
            "field": "supplier_name",
            "selected_value": "FOURNISSEUR ANONYME B",
            "candidates": [
                {"value": "FOURNISSEUR ANONYME A", "pages": [1], "count": 1},
                {"value": "FOURNISSEUR ANONYME B", "pages": [2, 3], "count": 2},
            ],
        }
    ]


def test_merge_pages_concatenates_line_items_by_page_order_and_deduplicates_by_key() -> None:
    fixture = _load_fixture("line_items_5_pages.json")

    result = merge_pages_with_evidence(_pages(fixture), _page_meta(fixture))
    line_items = cast(list[dict[str, object]], result.raw_values["line_items"])

    assert [item["description"] for item in line_items] == [
        "Mission anonyme A",
        "Mission anonyme B",
        "Mission anonyme C",
        "Mission anonyme D",
        "Mission anonyme E",
    ]
    assert result.raw_values["amount_ht"] == "500.00"
    assert result.raw_values["tva_amount"] == "100.00"
    assert result.raw_values["amount_ttc"] == "600.00"
    assert validate_legal_elements(result.raw_values).status == "PASS"


def test_merge_pages_falls_back_to_cross_page_total_sum_when_last_page_total_is_missing() -> None:
    fixture = _load_fixture("line_items_5_pages.json")
    pages = deepcopy(_pages(fixture))
    for field in ("amount_ht", "tva_amount", "amount_ttc"):
        pages[-1][field] = None

    result = merge_pages_with_evidence(pages, _page_meta(fixture))

    assert result.raw_values["amount_ht"] == "390.00"
    assert result.raw_values["tva_amount"] == "78.00"
    assert result.raw_values["amount_ttc"] == "468.00"
    assert result.evidence["totals_source_page"] == {
        "amount_ht": "fallback_sum",
        "tva_amount": "fallback_sum",
        "amount_ttc": "fallback_sum",
    }
    assert validate_legal_elements(result.raw_values).status == "PASS"


def test_invoice_ocr_checker_snapshot_can_include_multipage_evidence() -> None:
    fixture = _load_fixture("clean_2_pages.json")
    merged = merge_pages_with_evidence(_pages(fixture), _page_meta(fixture))

    snapshot = run_invoice_ocr_checker(
        merged.raw_values,
        multipage_evidence=merged.evidence,
    ).snapshot()

    assert snapshot["status"] == "PASS"
    assert snapshot["multipage_evidence"] == {
        "pages_processed": 2,
        "conflicts": [],
        "totals_source_page": {
            "amount_ht": 2,
            "tva_amount": 2,
            "amount_ttc": 2,
        },
    }
