from __future__ import annotations

from datetime import UTC, datetime

from keeya_api.infra.ocr_task.confirmation_promotion import (
    promote_confirmed_fields_after_checker_pass,
)
from keeya_api.infra.ocr_task.models import OcrProcessingDecision
from keeya_domain import VerificationStatus


def test_confirmed_field_promotion_projects_parsing_confidence_alias() -> None:
    """运行时自动确认不能丢失 provider 的 OCR 置信度别名。"""

    promotion = promote_confirmed_fields_after_checker_pass(
        decision=OcrProcessingDecision(
            verification_status=VerificationStatus.PASS,
            required_action_type=None,
            checker_message="OCR completed",
            reason_codes=(),
            failure_type=None,
        ),
        normalized_values={
            "supplier_name": "Demo Supplier",
            "invoice_date": "2026-04-28",
            "amount_ttc": 42.5,
            "currency": "EUR",
            "document_kind": "facture",
            "parsing_confidence": "high",
        },
        now=datetime(2026, 4, 28, tzinfo=UTC),
    )

    assert promotion.confirmed_fields is not None
    assert promotion.confirmed_fields["ocr_confidence"] == 0.95


def test_confirmed_field_promotion_accepts_negative_credit_invoice_amount() -> None:
    """贷项发票的负 TTC 金额仍应在 checker PASS 后自动确认。"""

    promotion = promote_confirmed_fields_after_checker_pass(
        decision=OcrProcessingDecision(
            verification_status=VerificationStatus.PASS,
            required_action_type=None,
            checker_message="OCR completed",
            reason_codes=(),
            failure_type=None,
        ),
        normalized_values={
            "supplier_name": "Redmond",
            "invoice_date": "2021-08-31",
            "amount_ttc": -10000.0,
            "currency": "EUR",
            "document_kind": "facture",
            "parsing_confidence": "high",
        },
        now=datetime(2026, 4, 28, tzinfo=UTC),
    )

    assert promotion.confirmed_fields is not None
    assert promotion.confirmed_fields["amount_ttc"] == -10000.0
    assert promotion.confirmed_fields["ocr_confidence"] == 0.95
