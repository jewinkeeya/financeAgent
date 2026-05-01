from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.ingestion import service as ingestion_service

from .excel_fixture_helpers import build_xlsx_workbook, read_biff8_xls_receipt_workbook


def _invoice_provider_result(raw_values: Mapping[str, object]) -> SimpleNamespace:
    """构造只暴露 OCR service 需要字段的 provider 替身返回值。"""

    # 中文注释：测试替身不能模拟 `confirmed_values` 写入，因为 PRD08 要求
    # Gemini/provider 只产出 OCR 候选字段，是否可信仍必须由 service 后续
    # normalization + checker 决定。
    return SimpleNamespace(
        raw_values=dict(raw_values),
        provider="fake_gemini",
        model="fake-gemini-ocr",
        prompt_ref="backend/prompts/ocr/invoice_extract_v1.md",
        latency_ms=7,
        error_code=None,
        raw_response_excerpt='{"raw_values":["invoice_date"]}',
        trace=None,
    )


def test_pdf_text_layer_parses_zero_pvn_tax_fields_and_skips_visual_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """电子 PDF 文本层命中时，只走确定性解析并在 trace 中说明视觉 OCR 被跳过。"""

    provider_calls: list[dict[str, object]] = []

    def fail_if_called(**kwargs: object) -> object:
        provider_calls.append(dict(kwargs))
        raise AssertionError("pdf text layer parse must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_called),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "file-pdf-text-layer-pvn-zero",
            "ocr_text": "\n".join(
                [
                    "INVOICE",
                    "Invoice Nr. 0005/01112018",
                    "Invoice Date 01.11.2018",
                    "TOTAL AMOUNT INVOICE : 820,00 EUR",
                    "PVN 0% 0,00",
                    "Total 820,00",
                ]
            ),
        },
    )
    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])
    checker = cast(Mapping[str, object], result.payload["checker"])

    assert provider_calls == []
    # 中文注释：样例没有可见供应商，parser 必须保持 supplier_name 为空，
    # 不能从文件名、标题、金额行或税率行猜一个供应商主体。
    assert normalized_values["supplier_name"] is None
    assert normalized_values["invoice_number"] == "0005/01112018"
    assert normalized_values["invoice_date"] == "2018-11-01"
    assert normalized_values["amount_ttc"] == 820.0
    assert normalized_values["tva_rate"] == 0.0
    assert normalized_values["tva_amount"] == 0.0
    assert normalized_values["amount_ht"] == 820.0
    assert normalized_values["currency"] == "EUR"
    assert checker["checker_name"] == "invoice_parse_checker"
    assert checker["verification_status"] == "PASS"
    assert "TVA_RATE_OUT_OF_RANGE" not in checker["reason_codes"]
    assert trace["attempted"] is False
    assert trace["provider_call_status"] == "skipped"
    assert trace["skip_reason"] == "deterministic_pdf_text_layer_parse_hit"
    assert trace["deterministic_parse_source"] == "pdf_text_layer"


def test_pdf_text_layer_parses_latvian_total_amount_label() -> None:
    """拉脱维亚语 `Kopējā summa` 是含税/应付总额，必须填入 amount_ttc。"""

    context = SkillContext(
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

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "Rekins-Dainis.pdf",
            "ocr_text": "\n".join(
                [
                    "RĒĶINS Nr. NIT2019-002",
                    "Izrakstīšanas datums: 30.01.2019",
                    "Pakalpojumu nosaukums PVN likme Daudzums Cena Summa",
                    "paraugi 21% 1,00 580,165 580,17",
                    "PVN 21% 121,83",
                    "Kopējā summa: 702,00 EUR",
                ]
            ),
            "ocr_tables": [
                [
                    [
                        "Nr.",
                        "Darbu / pakalpojumu nosaukums",
                        "PVN likme",
                        "Daudzums",
                        "Cena, EUR",
                        "Summa, EUR",
                    ],
                    ["1", "paraugi", "21%", "1,00", "580,165", "580,17"],
                    ["Kopējā summa:", None, None, None, None, "702,00"],
                ]
            ],
        },
    )

    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    checker = cast(Mapping[str, object], result.payload["checker"])

    assert normalized_values["invoice_date"] == "2019-01-30"
    assert normalized_values["amount_ttc"] == 702.0
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []


def test_pdf_text_layer_ignores_vat_substrings_in_address_for_tax_amount() -> None:
    """VAT/PVN 税额抽取不能把 `private Bag X7297` 这类地址片段误读成税额。"""

    context = SkillContext(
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

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "invoice-pvn-zero-with-private-address.pdf",
            "ocr_text": "\n".join(
                [
                    "INVOICE Nr. 003/03042019",
                    "Date: 03.04.2019",
                    "VAT reg. number: LV50203066901",
                    "VAT number: 4860270539",
                    "Legal address: Postnet Suit 399, private Bag X7297",
                    "PVN 0% 0,00",
                    "TOTAL AMOUNT INVOICE : 531,00 EUR",
                ]
            ),
        },
    )

    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])

    assert normalized_values["tva_rate"] == 0.0
    assert normalized_values["tva_amount"] == 0.0
    assert normalized_values["amount_ttc"] == 531.0


def test_pdf_text_layer_calls_provider_when_core_date_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文本层已有金额但缺核心日期时，应调用 provider 只补缺失候选值。"""

    provider_calls: list[dict[str, object]] = []

    def extract_invoice_fields(**kwargs: object) -> object:
        provider_calls.append(dict(kwargs))
        # 中文注释：provider 返回一个不同金额用于证明 service 只补缺失字段，
        # 不覆盖 PDF 文本层已经确定解析出的含税总额。
        return _invoice_provider_result(
            {
                "document_type": "receipt",
                "invoice_number": "RCPT-301",
                "invoice_date": "2024-03-12",
                "amount_ttc": "999.00",
                "confirmed_values": {"invoice_date": "2024-03-12"},
            }
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=extract_invoice_fields),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "receipt-core-date-missing.pdf",
            "ocr_text": "\n".join(
                [
                    "RECEIPT",
                    "Total amount 301,00 EUR",
                ]
            ),
        },
    )

    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    checker = cast(Mapping[str, object], result.payload["checker"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert len(provider_calls) == 1
    assert normalized_values["document_kind"] == "receipt"
    assert normalized_values["invoice_number"] == "RCPT-301"
    assert normalized_values["invoice_date"] == "2024-03-12"
    assert normalized_values["amount_ttc"] == 301.0
    assert result.payload["confirmed_values"] == {}
    assert checker["verification_status"] == "PASS"
    assert trace["provider_call_status"] == "attempted"
    assert trace["skip_reason"] is None


def test_pdf_text_layer_skips_provider_when_only_invoice_number_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只缺单个非核心 WARN 字段时，不为了 invoice_number 单独调用 Gemini。"""

    provider_calls: list[dict[str, object]] = []

    def fail_if_called(**kwargs: object) -> object:
        provider_calls.append(dict(kwargs))
        raise AssertionError("single missing invoice_number must not call provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_called),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "invoice-only-number-missing.pdf",
            "structured_output": {"document_type": "receipt"},
            "ocr_text": "\n".join(
                [
                    "Date 12.03.2024",
                    "Total amount 301,00 EUR",
                ]
            ),
        },
    )

    checker = cast(Mapping[str, object], result.payload["checker"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert provider_calls == []
    assert checker["verification_status"] == "WARN"
    assert "LEGAL_ELEMENT_RISK" in checker["reason_codes"]
    assert trace["provider_call_status"] == "skipped"
    assert trace["skip_reason"] == "deterministic_pdf_text_layer_parse_hit"


def test_pdf_text_layer_skips_provider_for_explicit_non_voucher_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """明确 devis/proforma/CB/转账等非正式凭证证据时，直接非凭证失败收口。"""

    provider_calls: list[dict[str, object]] = []

    def fail_if_called(**kwargs: object) -> object:
        provider_calls.append(dict(kwargs))
        raise AssertionError("strong non-voucher evidence must not call provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_called),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "quote-not-voucher.pdf",
            "ocr_text": "\n".join(
                [
                    "DEVIS",
                    "Total amount 301,00 EUR",
                ]
            ),
        },
    )

    checker = cast(Mapping[str, object], result.payload["checker"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert provider_calls == []
    assert checker["verification_status"] == "FAIL"
    assert "NON_VOUCHER_DOCUMENT" in checker["reason_codes"]
    assert trace["provider_call_status"] == "skipped"


def test_pdf_text_layer_calls_provider_when_two_recoverable_warn_gaps_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """核心字段齐全但缺编号和正式类型两个可补缺口时，调用 provider 复核补值。"""

    provider_calls: list[dict[str, object]] = []

    def extract_invoice_fields(**kwargs: object) -> object:
        provider_calls.append(dict(kwargs))
        return _invoice_provider_result(
            {
                "document_type": "receipt",
                "invoice_number": "RCPT-2024-301",
            }
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=extract_invoice_fields),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "ambiguous-document-two-warn-gaps.pdf",
            "structured_output": {"document_type": "other"},
            "ocr_text": "\n".join(
                [
                    "Cafe Saint Martin",
                    "Date 12.03.2024",
                    "Total amount 301,00 EUR",
                ]
            ),
        },
    )

    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    checker = cast(Mapping[str, object], result.payload["checker"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert len(provider_calls) == 1
    assert normalized_values["document_kind"] == "receipt"
    assert normalized_values["invoice_number"] == "RCPT-2024-301"
    assert normalized_values["invoice_date"] == "2024-03-12"
    assert normalized_values["amount_ttc"] == 301.0
    assert checker["verification_status"] == "PASS"
    assert trace["provider_call_status"] == "attempted"


@pytest.mark.parametrize(
    ("filename", "mime_type", "expected_kind", "expected_total"),
    [
        (
            "invoice.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "facture",
            120.0,
        ),
        ("receipt.xls", "application/vnd.ms-excel", "receipt", 18.4),
    ],
)
def test_excel_invoice_values_normalize_without_confirming_or_visual_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    filename: str,
    mime_type: str,
    expected_kind: str,
    expected_total: float,
) -> None:
    """结构化 Excel 候选值走同一 normalization/checker，不写 confirmed_values。"""

    workbook_path = tmp_path / filename
    if filename.endswith(".xls"):
        workbook_path.write_bytes(read_biff8_xls_receipt_workbook())
    else:
        workbook_path.write_bytes(
            build_xlsx_workbook(
                [
                    (
                        "Invoice",
                        [
                            ["Document", "Invoice"],
                            ["Vendor", "Acme SAS"],
                            ["Invoice number", "INV-2026-VALUES"],
                            ["Invoice date", "2026-04-25"],
                            ["Amount HT", "100.00"],
                            ["VAT amount", "20.00"],
                            ["Total TTC", "120.00"],
                            ["Currency", "EUR"],
                        ],
                    )
                ]
            )
        )

    def fail_if_called(**_kwargs: object) -> object:
        raise AssertionError("Excel invoice path must not call visual OCR provider")

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fail_if_called),
        raising=False,
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": f"source-file-{filename}",
            "source_file_path": str(workbook_path),
            "mime_type": mime_type,
        },
    )

    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])

    assert normalized_values["document_kind"] == expected_kind
    assert normalized_values["amount_ttc"] == expected_total
    assert result.payload["confirmed_values"] == {}
    assert trace["trace_type"] == "deterministic_xlsx_parse"
    assert trace["provider_call_status"] == "skipped"


def test_provider_failure_trace_lands_without_overwriting_deterministic_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider 失败只能落 trace，不能覆盖文本层已确定的三层值候选。"""

    provider_calls: list[dict[str, object]] = []

    def extract_invoice_fields(**kwargs: object) -> object:
        provider_calls.append(dict(kwargs))
        # 中文注释：这个 provider 替身故意同时返回 error_code 和“看似完整”的
        # raw_values。service 必须以 error_code 为准，只记录失败 trace，不能把
        # 这些候选值写进 raw/normalized，更不能写 confirmed_values。
        return SimpleNamespace(
            raw_values={
                "invoice_date": "2024-03-12",
                "amount_ttc": "999.00",
                "document_type": "receipt",
            },
            provider="fake_gemini",
            model="fake-gemini-ocr",
            prompt_ref="backend/prompts/ocr/invoice_extract_v1.md",
            latency_ms=7,
            error_code="PROVIDER_TIMEOUT",
            raw_response_excerpt="provider timed out",
            trace=None,
            http_status=None,
            retry_count=3,
            last_attempt_at_iso="2026-04-26T12:00:00Z",
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=extract_invoice_fields),
        raising=False,
    )
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "ocr_preprocessing": {
                "original_format": "pdf",
                "output_format": "pdf",
                "pdf_text_usable": True,
            }
        },
    )

    result = dispatch_tool_call(
        "parse_invoice_document",
        context,
        {
            "source_file_id": "receipt-provider-timeout.pdf",
            "ocr_text": "\n".join(
                [
                    "RECEIPT",
                    "Total amount 301,00 EUR",
                ]
            ),
        },
    )

    raw_values = cast(Mapping[str, object], result.payload["raw_values"])
    normalized_values = cast(Mapping[str, object], result.payload["normalized_values"])
    checker = cast(Mapping[str, object], result.payload["checker"])
    trace = cast(Mapping[str, object], result.payload["ocr_provider_trace"])
    provider_traces = cast(list[Mapping[str, object]], result.payload["provider_traces"])

    assert len(provider_calls) == 1
    assert raw_values["invoice_date"] is None
    assert normalized_values["invoice_date"] is None
    assert normalized_values["amount_ttc"] == 301.0
    assert result.payload["confirmed_values"] == {}
    assert checker["verification_status"] == "FAIL"
    assert "OCR_CORE_FIELD_PARTIAL_MISSING" in checker["reason_codes"]
    assert trace["trace_type"] == "provider_failure"
    assert trace["reason_code"] == "PROVIDER_TIMEOUT"
    assert trace["error_code"] == "PROVIDER_TIMEOUT"
    assert trace["retry_count"] == 3
    assert provider_traces == [trace]
