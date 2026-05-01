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
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )


def _normalized_values(payload: Mapping[str, object]) -> Mapping[str, object]:
    return cast(Mapping[str, object], payload["normalized_values"])


def test_parse_invoice_document_extracts_bite_latvian_fields_and_line_items() -> None:
    """Bite 拉脱维亚电信账单应抽出税号、发票号、日期、金额和多表消费项目。"""

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "Bite_Inv_0036455395_buyer_seller.pdf",
            "ocr_text": "\n".join(
                [
                    "Klienta Nr. 17912527",
                    "Buyer",
                    "Personas kods / Reģ. Nr. 50203066901",
                    "PVN maksātāja kods LV50203066901",
                    "Rēķina izrakstīšanas datums 30.04.2021.",
                    "Rēķina Nr. 0036455395",
                    "Apmaksāt līdz 20.05.2021.",
                    "Saņēmējs: Seller Uriekstes iela 2A, Rīga, LV-1005, Reģ. Nr. 40003742426",
                    "Juridiskā adrese: Uriekstes iela 2A, LV-1005, Rīga, Latvija, "
                    "PVN maksātāja reģ. nr. LV40003742426",
                    "Ar PVN apliekamā summa: 28.48",
                    "PVN 21% 5.98",
                    "KOPĀ APMAKSAI: 113.91 EUR",
                ]
            ),
            "ocr_tables": [
                [
                    ["Mobilā telefona numurs/-i", "Tarifu plāns", "Summa (EUR)"],
                    ["37120102537", "Bite Internets Birojam", "7.76"],
                    ["37125290039", "Bite. Bizness Neierobežots", "7.06"],
                    ["37128998960", "Bite. Bizness Neierobežots", "13.66"],
                    ["Kopā par mobilo sakaru pakalpojumiem (bez PVN):", None, "28.48"],
                ],
                [
                    [
                        "Mobilā telefona numurs ar ierīci",
                        "Ierīces mēneša maksa/izmaksas summa",
                        "Summa (EUR)",
                    ],
                    ["37120102537", "Mēneša maksa par nomaksas ierīci", "3.35"],
                    ["37125290039", "Mēneša maksa par nomaksas ierīci", "0.04"],
                    ["37125290039", "Mēneša maksa par nomaksas ierīci", "14.17"],
                    ["Kopā par nomaksas ierīcēm:", None, "17.56"],
                ],
            ],
        },
    )

    normalized = _normalized_values(result.payload)

    assert normalized["supplier_name"] == "Seller"
    assert normalized["supplier_siren"] == "40003742426"
    assert normalized["supplier_tva_no"] == "LV40003742426"
    assert normalized["invoice_number"] == "0036455395"
    assert normalized["invoice_date"] == "2021-04-30"
    assert normalized["due_date"] == "2021-05-20"
    assert normalized["amount_ht"] == 28.48
    assert normalized["tva_rate"] == 21.0
    assert normalized["tva_amount"] == 5.98
    assert normalized["amount_ttc"] == 113.91
    assert normalized["line_items"] == [
        {
            "description": "Bite Internets Birojam",
            "quantity": 1.0,
            "unit_price": None,
            "amount": 7.76,
            "tva_rate": None,
        },
        {
            "description": "Bite. Bizness Neierobežots",
            "quantity": 1.0,
            "unit_price": None,
            "amount": 7.06,
            "tva_rate": None,
        },
        {
            "description": "Bite. Bizness Neierobežots",
            "quantity": 1.0,
            "unit_price": None,
            "amount": 13.66,
            "tva_rate": None,
        },
        {
            "description": "Mēneša maksa par nomaksas ierīci",
            "quantity": 1.0,
            "unit_price": None,
            "amount": 3.35,
            "tva_rate": None,
        },
        {
            "description": "Mēneša maksa par nomaksas ierīci",
            "quantity": 1.0,
            "unit_price": None,
            "amount": 0.04,
            "tva_rate": None,
        },
        {
            "description": "Mēneša maksa par nomaksas ierīci",
            "quantity": 1.0,
            "unit_price": None,
            "amount": 14.17,
            "tva_rate": None,
        },
    ]


def test_parse_invoice_document_extracts_latvian_month_header_date() -> None:
    """Latvian `2021. gada 11. Oktombri` header must normalize to invoice_date."""

    result = dispatch_tool_call(
        "parse_invoice_document",
        _context(),
        {
            "source_file_id": "Invoice_Dainis_Batraks_11.10.21.pdf",
            "ocr_text": "\n".join(
                [
                    "FAKTŪRRĒĶINS Nr. NIT2021-009",
                    "2021. gada 11. Oktombri",
                    "Apmaksas datums: 2021. gada 11, oktombri",
                    "Kopējā summa: 14000,00",
                    "PVN 21% 0,00",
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
                    [
                        None,
                        "1",
                        "Предоплата за системы пассивного пожаротушения",
                        "gab.",
                        "",
                        "110,00",
                        "14000,000",
                        "14000,00",
                    ],
                    [None, "Kopā:", None, None, None, "", "", "14000,00"],
                ]
            ],
        },
    )

    normalized = _normalized_values(result.payload)
    checker = cast(Mapping[str, object], result.payload["checker"])

    assert normalized["invoice_number"] == "NIT2021-009"
    assert normalized["invoice_date"] == "2021-10-11"
    assert normalized["amount_ttc"] == 14000.0
    assert normalized["line_items"] == [
        {
            "description": "Предоплата за системы пассивного пожаротушения",
            "quantity": 110.0,
            "unit_price": 14000.0,
            "amount": 14000.0,
            "tva_rate": None,
        }
    ]
    assert checker["verification_status"] == "PASS"
