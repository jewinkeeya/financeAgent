from __future__ import annotations

from dataclasses import dataclass

from keeya_contracts.shared import (
    ClassificationRunResponseContract,
    MatchInvoiceResponseContract,
)
from keeya_domain import ClassificationStatus, VerificationStatus

LOW_CONFIDENCE_THRESHOLD = 0.75


@dataclass(frozen=True, slots=True)
class CheckerResult:
    status: VerificationStatus
    reason_code: str | None
    summary: str
    reason_codes: tuple[str, ...]


def evaluate_classification_checker(
    response: ClassificationRunResponseContract,
) -> CheckerResult:
    total = len(response.items)
    if total == 0:
        return CheckerResult(
            status=VerificationStatus.WARN,
            reason_code="classification.empty_scope",
            summary="classification checker WARN: no transactions were in scope",
            reason_codes=("classification.empty_scope",),
        )

    failed_count = int(response.failed_count)
    classified_items = [
        item
        for item in response.items
        if item.pcg_code is not None
        and item.classification_status
        not in {ClassificationStatus.PENDING, ClassificationStatus.CLASSIFICATION_FAILED}
    ]
    low_confidence_count = sum(
        1
        for item in response.items
        if (item.confidence is not None and item.confidence < LOW_CONFIDENCE_THRESHOLD)
        or "low_confidence_review_required" in item.reason_codes
    )
    manual_review_warning = any(
        any("overdue" in code or "manual_review" in code for code in item.reason_codes)
        for item in response.items
    )
    coverage = len(classified_items) / total
    low_confidence_ratio = low_confidence_count / total

    candidates: list[tuple[VerificationStatus, str]] = []
    if coverage < 0.70:
        candidates.append((VerificationStatus.FAIL, "classification.coverage_low"))
    elif coverage < 0.90:
        candidates.append((VerificationStatus.WARN, "classification.coverage_warning"))
    if low_confidence_ratio > 0.30:
        candidates.append((VerificationStatus.FAIL, "classification.low_confidence_high"))
    elif low_confidence_ratio >= 0.10:
        candidates.append((VerificationStatus.WARN, "classification.low_confidence_warning"))
    if failed_count >= total:
        candidates.append((VerificationStatus.FAIL, "classification.failed_all"))
    elif failed_count > 0:
        candidates.append((VerificationStatus.WARN, "classification.failed_items"))
    if manual_review_warning:
        candidates.append((VerificationStatus.WARN, "classification.manual_review_warning"))

    return _checker_result_from_candidates(
        candidates,
        pass_summary="classification checker PASS",
        warning_prefix="classification checker",
    )


def evaluate_reconciliation_checker(
    response: MatchInvoiceResponseContract,
) -> CheckerResult:
    total_items = len(response.items)
    if total_items == 0:
        return CheckerResult(
            status=VerificationStatus.FAIL,
            reason_code="reconciliation.empty_result",
            summary="reconciliation checker FAIL: no match items were produced",
            reason_codes=("reconciliation.empty_result",),
        )

    denominator = response.matched_count + response.unmatched_count
    if denominator <= 0:
        denominator = total_items
    match_rate = response.matched_count / denominator
    match_statuses = {str(item.match_status) for item in response.items}
    has_conflict = bool(
        match_statuses
        & {"multiple_candidates", "conflict", "conflicting_match", "partial_match"}
    ) or any(item.policy_warning is not None for item in response.items)

    candidates: list[tuple[VerificationStatus, str]] = []
    if response.matched_count == 0 or match_statuses == {"no_match"}:
        candidates.append((VerificationStatus.FAIL, "reconciliation.all_unmatched"))
    if match_rate < 0.40:
        candidates.append((VerificationStatus.FAIL, "reconciliation.match_rate_low"))
    elif match_rate < 0.70:
        candidates.append((VerificationStatus.WARN, "reconciliation.match_rate_warning"))
    if has_conflict:
        candidates.append((VerificationStatus.WARN, "reconciliation.conflict_warning"))

    return _checker_result_from_candidates(
        candidates,
        pass_summary="reconciliation checker PASS",
        warning_prefix="reconciliation checker",
    )


def _checker_result_from_candidates(
    candidates: list[tuple[VerificationStatus, str]],
    *,
    pass_summary: str,
    warning_prefix: str,
) -> CheckerResult:
    if not candidates:
        return CheckerResult(
            status=VerificationStatus.PASS,
            reason_code=None,
            summary=pass_summary,
            reason_codes=(),
        )
    candidates.sort(key=lambda item: _verification_severity(item[0]), reverse=True)
    status_value = candidates[0][0]
    reason_codes = tuple(dict.fromkeys(reason for _, reason in candidates))
    return CheckerResult(
        status=status_value,
        reason_code=reason_codes[0],
        summary=f"{warning_prefix} {status_value.value}: {reason_codes[0]}",
        reason_codes=reason_codes,
    )


def _verification_severity(status_value: VerificationStatus) -> int:
    return {
        VerificationStatus.PENDING: 0,
        VerificationStatus.PASS: 1,
        VerificationStatus.WARN: 2,
        VerificationStatus.FAIL: 3,
    }[status_value]
