import json
from pathlib import Path
from typing import cast

import pytest

from keeya_skills.ingestion.invoice_legal_element_validator import (
    AMOUNT_INCONSISTENCY_FAIL,
    LEGAL_ELEMENT_RISK,
    NON_VOUCHER_DOCUMENT,
    TVA_RATE_OUT_OF_RANGE,
    validate_legal_elements,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "invoice"


def load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8")))


def make_payload(**overrides: object) -> dict[str, object]:
    payload = load_fixture("pass_facture.json")
    payload.update(overrides)
    return payload


def test_validate_legal_elements_passes_valid_facture_fixture() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_passes_valid_facture_fixture
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = validate_legal_elements(load_fixture("pass_facture.json"))

    assert result.status == "PASS"
    assert result.reason_codes == ()
    assert tuple(rule.rule_name for rule in result.rule_results) == (
        "document_type",
        "supplier_identifier",
        "supplier_tva_no",
        "invoice_number",
        "amount_triangle",
        "tva_rate",
    )


def test_validate_legal_elements_warns_for_missing_invoice_number_fixture() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_warns_for_missing_invoice_number_fixture
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = validate_legal_elements(load_fixture("warn_missing_invoice_number.json"))

    assert result.status == "WARN"
    assert LEGAL_ELEMENT_RISK in result.reason_codes
    invoice_number_rule = next(
        rule for rule in result.rule_results if rule.rule_name == "invoice_number"
    )
    assert invoice_number_rule.status == "WARN"


def test_validate_legal_elements_fails_for_non_voucher_fixture() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_fails_for_non_voucher_fixture
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = validate_legal_elements(load_fixture("fail_proforma.json"))

    assert result.status == "FAIL"
    assert NON_VOUCHER_DOCUMENT in result.reason_codes


def test_validate_legal_elements_ignores_amount_triangle_mismatch_fixture() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_ignores_amount_triangle_mismatch_fixture
    确认金额三角不再作为 legal element 硬失败条件。
    若失败通常说明 HT/TVA/TTC 不完整或不一致时仍会阻断 OCR。
    """
    result = validate_legal_elements(load_fixture("fail_amount_triangle.json"))

    assert result.status == "PASS"
    assert AMOUNT_INCONSISTENCY_FAIL not in result.reason_codes


def test_validate_legal_elements_treats_supplier_identifier_as_optional_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_treats_supplier_identifier_as_optional_metadata
    供应商 SIRET/SIREN 只作为可选元数据；缺失、9 位 SIREN 或格式异常都不能触发
    LEGAL_ELEMENT_RISK，避免非法国/跨境凭证被法国税号规则误拦。
    """
    missing_identifier = validate_legal_elements(
        make_payload(supplier_siren=None, supplier_siret=None)
    )
    siren_only = validate_legal_elements(make_payload(supplier_siren="123456789"))
    invalid_identifier = validate_legal_elements(make_payload(supplier_siren="1234AB5678901X"))

    for result in (missing_identifier, siren_only, invalid_identifier):
        assert result.status == "PASS"
        assert LEGAL_ELEMENT_RISK not in result.reason_codes
        supplier_identifier_rule = next(
            rule for rule in result.rule_results if rule.rule_name == "supplier_identifier"
        )
        assert supplier_identifier_rule.status == "PASS"


def test_validate_legal_elements_treats_supplier_tva_as_optional_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_treats_supplier_tva_as_optional_metadata
    供应商 TVA/VAT 号缺失或格式不符只能保留为可选候选字段，不能把凭证推进人工复核。
    """
    missing_tva = validate_legal_elements(make_payload(supplier_tva_no=None))
    invalid_tva = validate_legal_elements(make_payload(supplier_tva_no="NOT-A-TVA-NUMBER"))

    for result in (missing_tva, invalid_tva):
        assert result.status == "PASS"
        assert LEGAL_ELEMENT_RISK not in result.reason_codes
        supplier_tva_rule = next(
            rule for rule in result.rule_results if rule.rule_name == "supplier_tva_no"
        )
        assert supplier_tva_rule.status == "PASS"


@pytest.mark.parametrize(
    ("rate", "tax_amount", "total_amount"),
    (
        (20.0, 20.0, 120.0),
        (10.0, 10.0, 110.0),
        (5.5, 5.5, 105.5),
        (2.1, 2.1, 102.1),
    ),
)
def test_validate_legal_elements_accepts_supported_tva_rates(
    rate: float,
    tax_amount: float,
    total_amount: float,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_accepts_supported_tva_rates
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = validate_legal_elements(
        make_payload(
            amount_ht=100.0,
            tva_rate=rate,
            tva_amount=tax_amount,
            amount_ttc=total_amount,
        )
    )

    assert result.status == "PASS"


@pytest.mark.parametrize("rate", (0.0, 21.0, 23.0))
def test_validate_legal_elements_accepts_european_vat_rates(rate: float) -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_accepts_european_vat_rates
    欧洲市场不能用法国四档 TVA 规则误拦 0%、21%、23% 等常见 VAT 场景。
    """
    result = validate_legal_elements(
        make_payload(
            amount_ht=100.0,
            tva_rate=rate,
            tva_amount=rate,
            amount_ttc=100.0 + rate,
        )
    )

    assert result.status == "PASS"
    assert TVA_RATE_OUT_OF_RANGE not in result.reason_codes


def test_validate_legal_elements_does_not_apply_france_rate_to_unknown_jurisdiction() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_does_not_apply_france_rate_to_unknown_jurisdiction
    未知国家不能默认按法国税率判 WARN；税率仅作为非阻断诊断。
    """
    result = validate_legal_elements(
        make_payload(amount_ht=100.0, tva_rate=8.5, tva_amount=8.5, amount_ttc=108.5)
    )

    assert result.status == "PASS"
    assert TVA_RATE_OUT_OF_RANGE not in result.reason_codes


def test_validate_legal_elements_amount_triangle_tolerance_boundary() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_amount_triangle_tolerance_boundary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    boundary_pass = validate_legal_elements(
        make_payload(amount_ht=100.0, tva_amount=20.0, amount_ttc=120.01)
    )
    boundary_fail = validate_legal_elements(
        make_payload(amount_ht=100.0, tva_amount=20.0, amount_ttc=120.0101)
    )

    assert boundary_pass.status == "PASS"
    assert boundary_fail.status == "PASS"
    assert AMOUNT_INCONSISTENCY_FAIL not in boundary_fail.reason_codes


def test_validate_legal_elements_receipt_warns_when_invoice_number_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_receipt_warns_when_invoice_number_missing
    supplier identifier / TVA 已经是可选元数据；receipt 仍因凭证编号缺失进入人工确认。
    """
    result = validate_legal_elements(
        make_payload(
            document_type="receipt",
            supplier_siren=None,
            supplier_tva_no=None,
            invoice_number=None,
        )
    )

    assert result.status == "WARN"
    assert LEGAL_ELEMENT_RISK in result.reason_codes


def test_validate_legal_elements_keeps_fail_priority_when_warn_rules_also_hit() -> None:
    """
    测试说明：
    测试场景标识：
    test_validate_legal_elements_keeps_fail_priority_when_warn_rules_also_hit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = validate_legal_elements(
        make_payload(
            document_type="proforma",
            supplier_tva_no=None,
            invoice_number=None,
        )
    )

    assert result.status == "FAIL"
    assert NON_VOUCHER_DOCUMENT in result.reason_codes
    assert LEGAL_ELEMENT_RISK in result.reason_codes
