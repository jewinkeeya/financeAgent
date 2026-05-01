from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext


def _context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="en-US",
    )


def _normalized_values(payload: Mapping[str, object]) -> Mapping[str, object]:
    return cast(Mapping[str, object], payload["normalized_values"])


def test_parse_invoice_document_extracts_english_pdf_table_line_items() -> None:
    """英文电子 PDF 的产品表必须变成 PRD08 line_items 候选值。"""

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "invoice-STATHOPOULOS.pdf",
            "ocr_text": "\n".join(
                [
                    "INVOICE Nr. 012/29072019",
                    "Date: 29.07.2019 Currency:",
                    "TOTAL AMOUNT INVOICE : 340,50 EUR",
                ]
            ),
            "ocr_tables": [
                [
                    [
                        "Code\nproduc\nt",
                        "Description product",
                        "N.OF pieces/MT",
                        "N.OF packages",
                        "price list",
                        "Total product\nEUR",
                    ],
                    ["1.", "Samples- SMARTFEX Sticker S", "5", "5", "1,500", "7,50"],
                    ["2.", "Samples- SMARTFEX Sticker 20", "5", "5", "12,000", "60,00"],
                    ["", "", "", "", "Total", "67,50"],
                    ["", "", "", "", "PVN 0%", "0,00"],
                    [None, None, None, None, "Total:", "67,50"],
                ]
            ],
        },
    )

    normalized = _normalized_values(result.payload)

    assert normalized["line_items"] == [
        {
            "description": "Samples- SMARTFEX Sticker S",
            "quantity": 5.0,
            "unit_price": 1.5,
            "amount": 7.5,
            "tva_rate": 0.0,
        },
        {
            "description": "Samples- SMARTFEX Sticker 20",
            "quantity": 5.0,
            "unit_price": 12.0,
            "amount": 60.0,
            "tva_rate": 0.0,
        },
    ]


def test_parse_invoice_document_extracts_latvian_pdf_table_line_items() -> None:
    """拉脱维亚语电子 PDF 表格里的税率、数量、单价和金额不能丢失。"""

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "Rekins-Dainis.pdf",
            "ocr_text": "\n".join(
                [
                    "FAKTURRĒĶINS Nr. NIT2019-002",
                    "2019. gada 30. janvārī",
                    "Kopējā summa: 702,00",
                ]
            ),
            "ocr_tables": [
                [
                    [
                        None,
                        "Nr.",
                        "Darbu / pakalpojumu nosaukums",
                        "Mērvienība",
                        "PVN likme",
                        "Daudzums",
                        "Cena, EUR",
                        "Summa, EUR",
                    ],
                    [None, "1", "paraugi", "gab.", "21%", "1,00", "580,165", "580,17"],
                    [None, "Kopā:", None, None, None, "", "", "580,17"],
                    [None, "PVN 21%", None, None, None, None, None, "121,83"],
                    [None, "Kopējā summa:", None, None, None, None, None, "702,00"],
                ]
            ],
        },
    )

    normalized = _normalized_values(result.payload)

    assert normalized["amount_ttc"] == 702.0
    assert normalized["line_items"] == [
        {
            "description": "paraugi",
            "quantity": 1.0,
            "unit_price": 580.165,
            "amount": 580.17,
            "tva_rate": 21.0,
        }
    ]


def test_parse_invoice_document_extracts_collapsed_latvian_service_table_line_items() -> None:
    """部分 PDF 会把整行服务明细压进单个单元格，仍应解析实际消费条目。"""

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "Rekins-Portugal.pdf",
            "ocr_text": "\n".join(
                [
                    "Rēķina nr.: J469660",
                    "Izrakstīšanas datums: 14.08.2019",
                    "Pakalpojums",
                    "Португалия, Courier Europe (Pазмер : S) 22,60 0% 1 18,68 3,92 22,60",
                ]
            ),
            "ocr_tables": [
                [
                    [
                        "Pakalpojums",
                        "Vienības cena:",
                        "Atlaide:",
                        "Skaits:",
                        "Cena bez PVN:",
                        "PVN 21%:",
                        "CENA ar PVN:",
                    ],
                    [
                        "Португалия, Courier Europe (Pазмер : S) 22,60 0% 1 18,68 3,92 22,60",
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                    ],
                    ["1 18,68 3,92 22,60\nKopā", None, None, None, None, None, None],
                ]
            ],
        },
    )

    normalized = _normalized_values(result.payload)

    assert normalized["amount_ttc"] == 22.6
    assert normalized["line_items"] == [
        {
            "description": "Португалия, Courier Europe (Pазмер : S)",
            "quantity": 1.0,
            "unit_price": 22.6,
            "amount": 22.6,
            "tva_rate": 21.0,
        }
    ]
