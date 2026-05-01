from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import cast

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.result import SkillResult

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "multipage_invoices"


def _context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _payload(result: SkillResult) -> dict[str, object]:
    return cast(dict[str, object], result.payload)


def _load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text()))


def test_parse_invoice_document_keeps_single_page_raw_values_behavior_unchanged() -> None:
    single_page_arguments = {
        "source_file_id": "file-single-page",
        "preprocessing_metadata": {"pdf_page_count": 1},
        "raw_values": {
            "supplier_name": "FOURNISSEUR ANONYME SAS",
            "invoice_number": "ANON-SINGLE-0001",
            "invoice_date": "2026-04-01",
            "amount_ht": "100.00",
            "tva_amount": "20.00",
            "amount_ttc": "120.00",
            "currency": "EUR",
            "document_kind": "Facture",
            "line_items": [
                {
                    "description": "Prestation anonyme single",
                    "quantity": "1",
                    "unit_price": "100.00",
                    "amount": "100.00",
                    "tva_rate": "20",
                }
            ],
        },
    }

    baseline = _payload(
        dispatch_tool_call(
            "parse_invoice_document",
            _context(),
            {
                key: value
                for key, value in single_page_arguments.items()
                if key != "preprocessing_metadata"
            },
        )
    )
    with_page_count = _payload(
        dispatch_tool_call("parse_invoice_document", _context(), single_page_arguments)
    )

    assert with_page_count["raw_values"] == baseline["raw_values"]
    assert with_page_count["normalized_values"] == baseline["normalized_values"]
    assert "multipage_evidence" not in cast(dict[str, object], with_page_count["checker"])


def test_parse_invoice_document_merges_pdf_pages_before_normalization_and_adds_evidence() -> None:
    fixture = _load_fixture("clean_2_pages.json")

    payload = _payload(
        dispatch_tool_call(
            "parse_invoice_document",
            _context(),
            {
                "source_file_id": "file-multipage-clean",
                "raw_values": fixture["per_page_raw_values"],
                "page_meta": fixture["page_meta"],
                "preprocessing_metadata": {"pdf_page_count": 2},
            },
        )
    )
    raw_values = cast(dict[str, object], payload["raw_values"])
    normalized_values = cast(dict[str, object], payload["normalized_values"])
    checker = cast(dict[str, object], payload["checker"])

    assert raw_values["amount_ttc"] == "360.00"
    assert normalized_values["amount_ttc"] == 360.0
    assert "multipage_evidence" not in raw_values
    assert "multipage_evidence" not in normalized_values
    assert [
        item["description"]
        for item in cast(list[dict[str, object]], normalized_values["line_items"])
    ] == [
        "Prestation anonyme A",
        "Prestation anonyme B",
        "Prestation anonyme C",
    ]
    assert checker["verification_status"] == "PASS"
    assert checker["multipage_evidence"] == {
        "pages_processed": 2,
        "conflicts": [],
        "totals_source_page": {
            "amount_ht": 2,
            "tva_amount": 2,
            "amount_ttc": 2,
        },
    }


def test_parse_invoice_document_records_header_conflict_evidence() -> None:
    fixture = _load_fixture("header_conflict_3_pages.json")

    payload = _payload(
        dispatch_tool_call(
            "parse_invoice_document",
            _context(),
            {
                "source_file_id": "file-multipage-conflict",
                "per_page_raw_values": fixture["per_page_raw_values"],
                "page_meta": fixture["page_meta"],
                "preprocessing_metadata": {"pdf_page_count": 3},
            },
        )
    )
    raw_values = cast(dict[str, object], payload["raw_values"])
    checker = cast(dict[str, object], payload["checker"])
    evidence = cast(dict[str, object], checker["multipage_evidence"])

    assert raw_values["supplier_name"] == "FOURNISSEUR ANONYME B"
    assert evidence["pages_processed"] == 3
    assert cast(list[dict[str, object]], evidence["conflicts"])[0]["field"] == "supplier_name"


def test_parse_invoice_document_falls_back_to_cross_page_totals_when_last_page_missing() -> None:
    fixture = _load_fixture("line_items_5_pages.json")
    pages = deepcopy(cast(list[dict[str, object]], fixture["per_page_raw_values"]))
    for field in ("amount_ht", "tva_amount", "amount_ttc"):
        pages[-1][field] = None

    payload = _payload(
        dispatch_tool_call(
            "parse_invoice_document",
            _context(),
            {
                "source_file_id": "file-multipage-fallback",
                "raw_values": pages,
                "page_meta": fixture["page_meta"],
                "preprocessing_metadata": {"pdf_page_count": 5},
            },
        )
    )
    normalized_values = cast(dict[str, object], payload["normalized_values"])
    checker = cast(dict[str, object], payload["checker"])

    assert normalized_values["amount_ht"] == 390.0
    assert normalized_values["tva_amount"] == 78.0
    assert normalized_values["amount_ttc"] == 468.0
    assert checker["verification_status"] == "PASS"
    assert cast(dict[str, object], checker["multipage_evidence"])["totals_source_page"] == {
        "amount_ht": "fallback_sum",
        "tva_amount": "fallback_sum",
        "amount_ttc": "fallback_sum",
    }
