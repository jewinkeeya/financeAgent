from __future__ import annotations

from datetime import UTC, datetime

import pytest

from keeya_api.infra.ocr_task.confirmation_promotion import (
    AUTO_CONFIRM_ACTOR,
    AUTO_CONFIRM_REASON,
    promote_confirmed_fields_after_checker_pass,
)
from keeya_api.infra.ocr_task.models import OcrProcessingDecision
from keeya_domain import RequiredActionType, VerificationStatus
from keeya_skills.ingestion.invoice_legal_element_validator import (
    LEGAL_ELEMENT_RISK,
    NON_VOUCHER_DOCUMENT,
)
from keeya_skills.ingestion.invoice_ocr_checker import (
    OCR_CORE_FIELD_PARTIAL_MISSING,
    run_invoice_ocr_checker,
)


def test_ocr_autoconfirm_promotes_checker_pass_normalized_values_only() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_autoconfirm_promotes_checker_pass_normalized_values_only
    固定 PASS 自动确认 benchmark：runtime 只提升 normalized OCR 候选，不接收
    prompt/provider 的 confirmed_values。
    """

    now = datetime(2026, 4, 18, 9, 30, tzinfo=UTC)
    promotion = promote_confirmed_fields_after_checker_pass(
        decision=OcrProcessingDecision(
            verification_status=VerificationStatus.PASS,
            required_action_type=None,
            checker_message="OCR completed",
            reason_codes=(),
        ),
        normalized_values={
            "supplier_name": "Normalized Supplier",
            "invoice_number": "INV-NORMALIZED-1",
            "invoice_date": "2026-04-18",
            "amount_ttc": "120.50",
            "currency": "EUR",
            "suggested_pcg_code": "626",
            "line_items": [{"label": "service", "amount_minor": 12050}],
            "ignored_prompt_confirmed_value": "must not be promoted",
        },
        now=now,
    )

    assert promotion.promoted is True
    assert promotion.confirmed_fields == {
        "supplier_name": "Normalized Supplier",
        "invoice_number": "INV-NORMALIZED-1",
        "invoice_date": "2026-04-18",
        "amount_ttc": "120.50",
        "currency": "EUR",
        "suggested_pcg_code": "626",
        "line_items": [{"label": "service", "amount_minor": 12050}],
    }
    assert promotion.override_by == AUTO_CONFIRM_ACTOR == "system:ocr_runtime"
    assert promotion.override_reason == AUTO_CONFIRM_REASON == "auto_confirm_after_checker_pass"
    assert promotion.override_at == now


@pytest.mark.parametrize(
    "decision",
    [
        OcrProcessingDecision(
            verification_status=VerificationStatus.WARN,
            required_action_type=RequiredActionType.CONFIRM_FIELDS,
            checker_message="Finance confirmation required",
            reason_codes=("LEGAL_ELEMENT_RISK",),
        ),
        OcrProcessingDecision(
            verification_status=VerificationStatus.FAIL,
            required_action_type=RequiredActionType.MARK_INVALID,
            checker_message="Not a formal invoice",
            reason_codes=("NON_VOUCHER_DOCUMENT",),
            failure_type="non_formal_document",
        ),
    ],
)
def test_ocr_autoconfirm_does_not_promote_warn_or_fail(
    decision: OcrProcessingDecision,
) -> None:
    promotion = promote_confirmed_fields_after_checker_pass(
        decision=decision,
        normalized_values={
            "supplier_name": "Supplier",
            "invoice_date": "2026-04-18",
            "amount_ttc": "120.50",
            "currency": "EUR",
        },
        now=datetime(2026, 4, 18, tzinfo=UTC),
    )

    assert promotion.promoted is False
    assert promotion.confirmed_fields is None
    assert promotion.override_by is None
    assert promotion.override_reason is None
    assert promotion.override_at is None


def test_ocr_autoconfirm_promotes_without_supplier_name() -> None:
    """supplier_name 可空时，自动确认守卫只要求日期和 TTC 金额。"""

    promotion = promote_confirmed_fields_after_checker_pass(
        decision=OcrProcessingDecision(
            verification_status=VerificationStatus.PASS,
            required_action_type=None,
            checker_message="OCR completed",
            reason_codes=(),
        ),
        normalized_values={
            "invoice_date": "2026-04-18",
            "amount_ttc": "120.50",
            "currency": "EUR",
        },
        now=datetime(2026, 4, 18, tzinfo=UTC),
    )

    assert promotion.promoted is True
    assert promotion.confirmed_fields == {
        "invoice_date": "2026-04-18",
        "amount_ttc": "120.50",
        "currency": "EUR",
    }


@pytest.mark.parametrize(
    "normalized_values",
    [
        {"supplier_name": "Supplier", "amount_ttc": "120.50", "currency": "EUR"},
        {"supplier_name": "Supplier", "invoice_date": "2026-04-18", "amount_ttc": "0"},
    ],
)
def test_ocr_autoconfirm_requires_core_fields(
    normalized_values: dict[str, object],
) -> None:
    promotion = promote_confirmed_fields_after_checker_pass(
        decision=OcrProcessingDecision(
            verification_status=VerificationStatus.PASS,
            required_action_type=None,
            checker_message="OCR completed",
            reason_codes=(),
        ),
        normalized_values=normalized_values,
        now=datetime(2026, 4, 18, tzinfo=UTC),
    )

    assert promotion.promoted is False
    assert promotion.confirmed_fields is None


@pytest.mark.parametrize(
    (
        "sample_id",
        "ocr_values",
        "expected_status",
        "expected_reason_code",
        "expected_required_action_type",
    ),
    [
        (
            "core_field_missing_warn_guard",
            {
                "supplier_name": "SAS Missing Date",
                "amount_ttc": "120.50",
                "currency": "EUR",
                "document_type": "Facture",
            },
            "FAIL",
            OCR_CORE_FIELD_PARTIAL_MISSING,
            "upload_missing_file",
        ),
        (
            "legal_risk_missing_invoice_number",
            {
                "supplier_name": "SAS Missing Invoice Number",
                "invoice_date": "2026-04-18",
                "amount_ttc": "120.50",
                "currency": "EUR",
                "document_type": "Facture",
            },
            "WARN",
            LEGAL_ELEMENT_RISK,
            "confirm_fields",
        ),
        (
            "amount_mismatch",
            {
                "supplier_name": "SAS Amount Mismatch",
                "supplier_siren": "55210055400013",
                "supplier_tva_no": "FR12552100554",
                "invoice_number": "INV-MISMATCH-1",
                "invoice_date": "2026-04-18",
                "amount_ht": "100.00",
                "tva_amount": "20.00",
                "amount_ttc": "130.00",
                "currency": "EUR",
                "document_type": "Facture",
            },
            "PASS",
            None,
            None,
        ),
        (
            "devis_non_voucher",
            {
                "supplier_name": "SAS Devis",
                "supplier_siren": "55210055400013",
                "supplier_tva_no": "FR12552100554",
                "invoice_number": "DEVIS-1",
                "invoice_date": "2026-04-18",
                "amount_ttc": "120.50",
                "currency": "EUR",
                "document_kind": "devis",
            },
            "FAIL",
            NON_VOUCHER_DOCUMENT,
            "mark_invalid",
        ),
    ],
)
def test_ocr_autoconfirm_benchmark_checker_matrix_blocks_risky_samples(
    sample_id: str,
    ocr_values: dict[str, object],
    expected_status: str,
    expected_reason_code: str | None,
    expected_required_action_type: str | None,
) -> None:
    """benchmark 覆盖 PASS 以外的核心缺失、legal risk、金额 mismatch 和 Devis。"""

    checker = run_invoice_ocr_checker(ocr_values).snapshot()
    assert sample_id
    assert checker["status"] == expected_status
    if expected_reason_code is None:
        assert checker["reason_codes"] == []
    else:
        assert expected_reason_code in checker["reason_codes"]
    assert checker["required_action_type"] == expected_required_action_type
