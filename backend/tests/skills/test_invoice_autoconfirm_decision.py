import json
from pathlib import Path
from typing import cast

from keeya_skills.ingestion.invoice_autoconfirm_decision import (
    CORE_FIELDS,
    AutoconfirmDecision,
    decide_autoconfirm,
)
from keeya_skills.ingestion.invoice_autoconfirm_signals import EnhancementSignals

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "invoice"


def load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8")))


def make_payload(**overrides: object) -> dict[str, object]:
    payload = load_fixture("pass_facture.json")
    payload.update(overrides)
    return payload


def test_core_fields_constant_matches_prd_definition() -> None:
    """
    测试说明：
    测试场景标识：
    test_core_fields_constant_matches_prd_definition
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert CORE_FIELDS == ("amount_ttc", "invoice_date")


def test_decide_autoconfirm_passes_valid_facture_without_risks() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_passes_valid_facture_without_risks
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(ocr_json=load_fixture("pass_facture.json"))

    assert result == AutoconfirmDecision("PASS", (), ())


def test_decide_autoconfirm_fails_when_amount_ttc_is_zero() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_fails_when_amount_ttc_is_zero
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(ocr_json=make_payload(amount_ttc=0))

    assert result.outcome == "FAIL"
    assert result.reason_codes == ("OCR_CORE_FIELD_PARTIAL_MISSING",)
    assert result.missing_core_fields == ("amount_ttc",)


def test_decide_autoconfirm_allows_missing_supplier_name() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_allows_missing_supplier_name
    确认 supplier_name 不再作为自动确认核心字段。
    若失败通常说明供应商名为空仍会错误阻断 OCR PASS。
    """
    result = decide_autoconfirm(
        ocr_json=make_payload(
            invoice_date=None,
            supplier_name="",
        )
    )

    assert result.outcome == "FAIL"
    assert result.reason_codes == ("OCR_CORE_FIELD_PARTIAL_MISSING",)
    assert result.missing_core_fields == ("invoice_date",)

    supplier_only_missing = decide_autoconfirm(ocr_json=make_payload(supplier_name=""))

    assert supplier_only_missing.outcome == "PASS"
    assert supplier_only_missing.reason_codes == ()
    assert supplier_only_missing.missing_core_fields == ()


def test_decide_autoconfirm_fails_for_non_voucher_document() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_fails_for_non_voucher_document
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(ocr_json=make_payload(document_type="devis"))

    assert result.outcome == "FAIL"
    assert result.reason_codes == ("NON_VOUCHER_DOCUMENT",)
    assert result.missing_core_fields == ()


def test_decide_autoconfirm_ignores_amount_triangle_mismatch() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_ignores_amount_triangle_mismatch
    确认金额三角不一致不再从 legal validation 冒泡成 FAIL。
    若失败通常说明旧的 HT+TVA=TTC 硬约束仍在自动确认路径生效。
    """
    result = decide_autoconfirm(
        ocr_json=make_payload(
            amount_ht=100.0,
            tva_amount=20.0,
            amount_ttc=120.05,
        )
    )

    assert result.outcome == "PASS"
    assert result.reason_codes == ()
    assert result.missing_core_fields == ()


def test_decide_autoconfirm_allows_missing_supplier_identifier() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_allows_missing_supplier_identifier
    supplier SIRET/SIREN 缺失不再触发人工确认；核心字段齐全时仍允许自动确认。
    """
    result = decide_autoconfirm(ocr_json=make_payload(supplier_siren=None, supplier_siret=None))

    assert result.outcome == "PASS"
    assert result.reason_codes == ()
    assert result.missing_core_fields == ()


def test_decide_autoconfirm_file_corrupted_overrides_other_content() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_file_corrupted_overrides_other_content
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(
        ocr_json=load_fixture("pass_facture.json"),
        file_usable=False,
    )

    assert result.outcome == "FAIL"
    assert result.reason_codes == ("FILE_CORRUPTED",)
    assert result.missing_core_fields == ()


def test_decide_autoconfirm_keeps_pass_when_parsing_confidence_is_low() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_keeps_pass_when_parsing_confidence_is_low
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(ocr_json=make_payload(parsing_confidence="low"))

    assert result.outcome == "PASS"
    assert result.reason_codes == ()


def test_decide_autoconfirm_appends_low_confidence_only_when_already_warn() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_appends_low_confidence_only_when_already_warn
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(
        ocr_json=make_payload(
            invoice_number=None,
            parsing_confidence="low",
        )
    )

    assert result.outcome == "WARN"
    assert result.reason_codes == ("LEGAL_ELEMENT_RISK", "PARSING_CONFIDENCE_LOW")


def test_decide_autoconfirm_marks_pass_as_enhanced_when_signal_hits() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_marks_pass_as_enhanced_when_signal_hits
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(
        ocr_json=load_fixture("pass_facture.json"),
        enhancement_signals=EnhancementSignals(
            approval_context_match=False,
            transaction_candidate_match=True,
            supplier_trust_hit=False,
            ocr_confidence_high=False,
        ),
    )

    assert result.outcome == "PASS"
    assert result.reason_codes == ("ENHANCED_AUTOCONFIRM",)


def test_decide_autoconfirm_does_not_upgrade_warn_with_enhancement_signals() -> None:
    """
    测试说明：
    测试场景标识：
    test_decide_autoconfirm_does_not_upgrade_warn_with_enhancement_signals
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = decide_autoconfirm(
        ocr_json=make_payload(invoice_number=None),
        enhancement_signals=EnhancementSignals(
            approval_context_match=True,
            transaction_candidate_match=True,
            supplier_trust_hit=True,
            ocr_confidence_high=True,
        ),
    )

    assert result.outcome == "WARN"
    assert result.reason_codes == ("LEGAL_ELEMENT_RISK",)
