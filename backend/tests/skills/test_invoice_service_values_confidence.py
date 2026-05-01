from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.invoice_response_normalizer import invoice_values_from_payload
from keeya_skills.ingestion.service import build_parse_invoice_payload


@pytest.mark.parametrize(
    ("parsing_confidence", "expected_ocr_confidence"),
    [
        ("high", 0.95),
        ("High confidence", 0.95),
        ("medium", 0.75),
        ("low", 0.5),
    ],
)
def test_parse_invoice_payload_projects_parsing_confidence_alias(
    parsing_confidence: str,
    expected_ocr_confidence: float,
) -> None:
    """锁定 PRD08 的 parsing_confidence -> ocr_confidence 展示别名。

    中文注释：真实 OCR provider 只按 prompt 输出 `parsing_confidence` 文本。
    这里要求 skill 归一化阶段生成数值型 `ocr_confidence`，供后续 confirmed
    promotion 与 invoices 列表展示使用；该值仍只是解释信号，不参与 checker 判定。
    """

    payload = build_parse_invoice_payload(
        SkillContext(company_id="company-demo", role="finance", channel="desktop"),
        {
            "source_file_id": "file-confidence-demo",
            "raw_values": {
                "supplier_name": "Demo Supplier",
                "invoice_date": "2026-04-28",
                "amount_ttc": 42.5,
                "currency": "EUR",
                "document_kind": "facture",
                "parsing_confidence": parsing_confidence,
            },
        },
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert normalized_values["parsing_confidence"] == parsing_confidence.strip()
    assert normalized_values["ocr_confidence"] == expected_ocr_confidence


def test_parse_invoice_payload_does_not_fabricate_unknown_ocr_confidence() -> None:
    """未知 provider 置信度文本不能被硬猜成数值。"""

    payload = build_parse_invoice_payload(
        SkillContext(company_id="company-demo", role="finance", channel="desktop"),
        {
            "source_file_id": "file-confidence-unknown",
            "raw_values": {
                "supplier_name": "Demo Supplier",
                "invoice_date": "2026-04-28",
                "amount_ttc": 42.5,
                "currency": "EUR",
                "document_kind": "facture",
                "parsing_confidence": "needs human reading",
            },
        },
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert normalized_values["parsing_confidence"] == "needs human reading"
    assert "ocr_confidence" not in normalized_values


def test_parse_invoice_payload_accepts_explicit_textual_ocr_confidence_alias() -> None:
    """兼容直接使用展示别名的调用方，但仍收敛为数值。"""

    payload = build_parse_invoice_payload(
        SkillContext(company_id="company-demo", role="finance", channel="desktop"),
        {
            "source_file_id": "file-confidence-explicit",
            "raw_values": {
                "supplier_name": "Demo Supplier",
                "invoice_date": "2026-04-28",
                "amount_ttc": 42.5,
                "currency": "EUR",
                "document_kind": "facture",
                "ocr_confidence": "high",
            },
        },
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert normalized_values["ocr_confidence"] == 0.95


def test_deterministic_pdf_text_layer_projects_high_ocr_confidence() -> None:
    """电子 PDF 文本层确定性解析命中完整核心字段时，也应产出解释用 confidence。"""

    payload = build_parse_invoice_payload(
        SkillContext(company_id="company-demo", role="finance", channel="desktop"),
        {
            "source_file_id": "file-deterministic-confidence",
            "ocr_text": "\n".join(
                [
                    "INVOICE",
                    "Invoice Nr. 0005/01112018",
                    "Invoice Date 01.11.2018",
                    "TOTAL AMOUNT INVOICE : 1800,00 EUR",
                    "Microcapsules with Perfluoro 3 600,00 1800,00",
                ]
            ),
        },
    )

    raw_values = cast(Mapping[str, object], payload["raw_values"])
    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    # 中文注释：电子 PDF 文本层不是视觉模型返回，但它是当前 invoice OCR 的正式
    # deterministic extraction 分支。核心字段完整时可以给出“高置信解析”解释信号；
    # 该信号仍不参与 checker 决策，也不是 confirmed_value 业务事实。
    assert raw_values["parsing_notes"] == "deterministic_ocr_text_parse"
    assert raw_values["parsing_confidence"] == "high"
    assert normalized_values["parsing_confidence"] == "high"
    assert normalized_values["ocr_confidence"] == 0.95


def test_deterministic_xlsx_parse_projects_high_ocr_confidence() -> None:
    """结构化 XLS 凭证完整命中核心字段时，也应有 OCR 置信度展示值。"""

    payload = build_parse_invoice_payload(
        SkillContext(company_id="company-demo", role="finance", channel="desktop"),
        {
            "source_file_id": "file-deterministic-xls-confidence",
            "raw_values": {
                "supplier_name": "NEW INNOVATION TECHNOLOGIES COMPANY SIA",
                "invoice_number": "NIT2021-009",
                "invoice_date": "2021-10-11",
                "amount_ttc": 14000.0,
                "currency": "EUR",
                "document_kind": "facture",
                "parsing_notes": "deterministic_xlsx_parse",
            },
        },
    )

    normalized_values = cast(Mapping[str, object], payload["normalized_values"])

    assert normalized_values["parsing_confidence"] == "high"
    assert normalized_values["ocr_confidence"] == 0.95


def test_provider_response_without_confidence_gets_medium_when_core_fields_exist() -> None:
    """视觉 OCR provider 漏返回 confidence 时，用保守 medium 值保持 DB 字段可筛选。"""

    raw_values = invoice_values_from_payload(
        {
            "supplier_name": "Skrivanek Baltic SIA",
            "invoice_number": "LV21/00920",
            "invoice_date": "2021-12-22",
            "amount_ttc": 32.43,
            "currency": "EUR",
            "document_kind": "invoice",
            "line_items": [
                {
                    "description": "Rakstisks tulkojums ar stilistisko uzlabošanu",
                    "quantity": 1,
                    "amount": 24.3,
                }
            ],
        },
        require_required_keys=True,
    )

    assert raw_values["parsing_confidence"] == "medium"
