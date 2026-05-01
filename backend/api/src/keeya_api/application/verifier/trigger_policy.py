from __future__ import annotations

from keeya_api.application.verifier.models import (
    VerifierEvidenceBundle,
    VerifierTriggerDecision,
)

_EXPLICIT_VERIFIER_FLAGS = frozenset(
    {
        "verifier_required",
        "ocr_verifier_required",
    }
)
_OCR_AMOUNT_AMBIGUITY_REASONS = frozenset(
    {
        "amount_triangle_failed",
        "AMOUNT_INCONSISTENCY_FAIL",
        "amount_triangle_mismatch",
        "ocr_amount_conflict",
        "multiple_amount_candidates",
    }
)
REGRESSION_VERIFIER_OPERATIONS: dict[str, dict[str, str]] = {
    "classification": {
        "update_classification": "classification_writeback_requires_verifier",
    },
    "reconciliation": {
        "update_classification": "classification_writeback_requires_verifier",
    },
    "approval": {
        "approve_request": "approval_decision_requires_verifier",
        "reject_request": "approval_decision_requires_verifier",
        "return_for_supplement": "approval_decision_requires_verifier",
    },
    "approvals": {
        "approve_request": "approval_decision_requires_verifier",
        "reject_request": "approval_decision_requires_verifier",
        "return_for_supplement": "approval_decision_requires_verifier",
    },
    "reporting": {
        "generate_report": "report_finalize_requires_verifier",
    },
    "reports": {
        "generate_report": "report_finalize_requires_verifier",
    },
    "ocr": {
        "confirm_parsed_fields": "confirmed_value_requires_verifier",
        "parse_bank_statement": "bank_statement_intake_requires_verifier",
        "bank_statement_intake": "bank_statement_intake_requires_verifier",
        "invoice_confirmed_value_promotion": "confirmed_value_requires_verifier",
    },
    "bank_statement": {
        "parse_bank_statement": "bank_statement_intake_requires_verifier",
        "bank_statement_intake": "bank_statement_intake_requires_verifier",
        "continue_import": "bank_statement_intake_requires_verifier",
    },
}


def should_require_verifier(
    evidence: VerifierEvidenceBundle,
) -> VerifierTriggerDecision:
    # Verifier 是高风险补充层，不是每个 Checker 的第二遍执行。
    # 触发策略必须显式、窄范围且可审计，否则会把确定性 Checker 退化成
    # “模型觉得可以”的模糊门禁。
    if _has_explicit_verifier_flag(evidence):
        return VerifierTriggerDecision(
            required=True,
            reason_code="verifier_required_flag",
            summary="Runtime payload explicitly requested independent verification.",
        )

    if _has_ocr_amount_ambiguity(evidence):
        return VerifierTriggerDecision(
            required=True,
            reason_code="ocr_amount_ambiguity",
            summary="OCR amount fields contain a high-risk ambiguity.",
        )

    if _has_primary_checker_conflict(evidence):
        return VerifierTriggerDecision(
            required=True,
            reason_code="primary_checker_conflict",
            summary="Primary execution status conflicts with deterministic Checker.",
        )

    return VerifierTriggerDecision(
        required=False,
        reason_code=None,
        summary="No Verifier Agent trigger matched.",
    )


def should_require_regression_verifier(
    *,
    module_hint: str,
    operation: str | None,
) -> VerifierTriggerDecision:
    # 中文注释：主动回归 verifier 只允许由明确 module+operation 触发。
    # free-form 主聊天没有 operation，因此只能消费 verifier 输出，不能把自己当入口。
    normalized_module = module_hint.strip().lower()
    normalized_operation = operation.strip() if isinstance(operation, str) else ""
    reason_code = REGRESSION_VERIFIER_OPERATIONS.get(normalized_module, {}).get(
        normalized_operation
    )
    if reason_code is None:
        return VerifierTriggerDecision(
            required=False,
            reason_code=None,
            summary="No active regression verifier trigger matched.",
        )
    return VerifierTriggerDecision(
        required=True,
        reason_code=reason_code,
        summary="High-risk tool operation requires structured verifier evidence.",
    )


def _has_explicit_verifier_flag(evidence: VerifierEvidenceBundle) -> bool:
    return any(flag in _EXPLICIT_VERIFIER_FLAGS for flag in evidence.trigger_flags)


def _has_ocr_amount_ambiguity(evidence: VerifierEvidenceBundle) -> bool:
    if evidence.job_type != "invoice_ocr":
        return False
    if evidence.checker_failure_type == "amount_triangle_mismatch":
        return True
    return any(
        reason_code in _OCR_AMOUNT_AMBIGUITY_REASONS
        for reason_code in evidence.checker_reason_codes
    )


def _has_primary_checker_conflict(evidence: VerifierEvidenceBundle) -> bool:
    return (
        evidence.primary_verification_status is not None
        and evidence.primary_verification_status is not evidence.checker_status
    )
