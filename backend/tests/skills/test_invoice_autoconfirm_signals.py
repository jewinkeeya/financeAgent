import json
from pathlib import Path
from typing import cast

from keeya_skills.ingestion.invoice_autoconfirm_signals import (
    EnhancementSignals,
    approval_context_match,
    ocr_confidence_high,
    supplier_trust_hit,
    transaction_candidate_match,
)
from keeya_skills.ingestion.invoice_document_type_matrix import (
    classify_document_type,
    is_allowed_in_formal_flow,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "invoice"


def load_fixture(name: str) -> dict[str, object]:
    return cast(dict[str, object], json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8")))


def test_approval_context_match_requires_amount_date_and_supplier_alignment() -> None:
    """
    测试说明：
    测试场景标识：
    test_approval_context_match_requires_amount_date_and_supplier_alignment
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = load_fixture("pass_facture.json")

    assert (
        approval_context_match(
            payload,
            {
                "amount_ttc": 120.0,
                "invoice_date": "2026-03-18",
                "supplier_name": "atelier demo",
            },
        )
        is True
    )
    assert approval_context_match(payload, {"amount_ttc": 999.0}) is False


def test_transaction_candidate_match_uses_amount_and_date_window() -> None:
    """
    测试说明：
    测试场景标识：
    test_transaction_candidate_match_uses_amount_and_date_window
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = load_fixture("pass_facture.json")
    matching_candidates = (
        {
            "amount": -120.0,
            "transaction_date": "2026-03-19",
            "description": "ATELIER DEMO",
        },
    )
    non_matching_candidates = (
        {
            "amount": -999.0,
            "transaction_date": "2026-04-30",
            "description": "OTHER",
        },
    )

    assert transaction_candidate_match(payload, matching_candidates) is True
    assert transaction_candidate_match(payload, non_matching_candidates) is False


def test_supplier_trust_hit_requires_two_confirmed_matches() -> None:
    """
    测试说明：
    测试场景标识：
    test_supplier_trust_hit_requires_two_confirmed_matches
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = load_fixture("pass_facture.json")

    assert supplier_trust_hit(
        payload,
        (
            {"supplier_name": "Atelier Demo", "confirmed": True},
            {"supplier_name": "atelier demo", "confirmed": True},
        ),
    ) is True
    assert supplier_trust_hit(
        payload,
        ({"supplier_name": "Atelier Demo", "confirmed": True},),
    ) is False


def test_ocr_confidence_high_reads_both_supported_aliases() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_confidence_high_reads_both_supported_aliases
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert ocr_confidence_high({"parsing_confidence": "high"}) is True
    assert ocr_confidence_high({"ocr_confidence": "high"}) is True
    assert ocr_confidence_high({"parsing_confidence": "low"}) is False


def test_proforma_stays_rejected_even_when_all_enhancement_signals_hit() -> None:
    """
    测试说明：
    测试场景标识：
    test_proforma_stays_rejected_even_when_all_enhancement_signals_hit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = load_fixture("fail_proforma.json")
    signals = EnhancementSignals(
        approval_context_match=approval_context_match(
            payload,
            {
                "amount_ttc": 240.0,
                "invoice_date": "2026-03-20",
                "supplier_name": "Studio Proforma",
            },
        ),
        transaction_candidate_match=transaction_candidate_match(
            payload,
            (
                {
                    "amount": -240.0,
                    "transaction_date": "2026-03-21",
                    "description": "STUDIO PROFORMA",
                },
            ),
        ),
        supplier_trust_hit=supplier_trust_hit(
            payload,
            (
                {"supplier_name": "Studio Proforma", "confirmed": True},
                {"supplier_name": "studio proforma", "confirmed": True},
            ),
        ),
        ocr_confidence_high=ocr_confidence_high(payload),
    )

    assert signals == EnhancementSignals(True, True, True, True)
    assert is_allowed_in_formal_flow(classify_document_type(payload)) is False


def test_scanned_fixture_stays_out_of_formal_flow() -> None:
    """
    测试说明：
    测试场景标识：
    test_scanned_fixture_stays_out_of_formal_flow
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    payload = load_fixture("fail_scanned.json")
    signals = EnhancementSignals(
        approval_context_match=approval_context_match(payload, {"amount_ttc": 100.0}),
        transaction_candidate_match=transaction_candidate_match(payload, ()),
        supplier_trust_hit=supplier_trust_hit(payload, ()),
        ocr_confidence_high=ocr_confidence_high(payload),
    )

    assert signals == EnhancementSignals(False, False, False, False)
    assert classify_document_type(payload) == "other"
    assert is_allowed_in_formal_flow("other") is False
