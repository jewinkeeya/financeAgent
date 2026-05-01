from __future__ import annotations

from dataclasses import replace

from keeya_api.application.verifier.models import (
    VerifierAgentResult,
    VerifierConflictResolution,
)
from keeya_domain import VerificationStatus

_STATUS_SEVERITY = {
    VerificationStatus.PASS: 0,
    VerificationStatus.WARN: 1,
    VerificationStatus.FAIL: 2,
}


def resolve_verifier_conflict(
    *,
    checker_status: VerificationStatus,
    checker_reason_codes: tuple[str, ...],
    checker_summary: str,
    checker_required_action_type: str | None,
    checker_failure_type: str | None,
    verifier_result: VerifierAgentResult,
) -> VerifierConflictResolution:
    # Verifier 是第二意见，只能提高风险或要求人工复核，不能把
    # deterministic Checker 已经拦下的结果自动放行。这里同时产出：
    # 1. job/invoice 要采用的最终交付状态；
    # 2. 写入 `job_check_results` 的 Verifier 行状态，保证恢复流程读取最新行时
    #    不会拿到一个比 deterministic Checker 更宽松的结论。
    if _severity(verifier_result.status) < _severity(checker_status):
        persisted_result = replace(
            verifier_result,
            status=checker_status,
            reason_code="verifier_conflict:deterministic_checker_more_severe",
            summary=(
                "Verifier result was less severe than the deterministic Checker; "
                "the Checker status is retained for delivery gating."
            ),
            suggested_action=_action_or_human_review(checker_required_action_type),
            conflict_detected=True,
        )
        return VerifierConflictResolution(
            final_status=checker_status,
            final_reason_codes=checker_reason_codes,
            final_summary=checker_summary,
            final_required_action_type=checker_required_action_type,
            final_failure_type=checker_failure_type,
            persisted_verifier_result=persisted_result,
        )

    if _severity(verifier_result.status) > _severity(checker_status):
        final_required_action_type = (
            checker_required_action_type
            if checker_required_action_type is not None
            else "confirm_fields"
        )
        return VerifierConflictResolution(
            final_status=verifier_result.status,
            final_reason_codes=_append_reason(
                checker_reason_codes,
                verifier_result.reason_code,
            ),
            final_summary=verifier_result.summary,
            final_required_action_type=final_required_action_type,
            final_failure_type=checker_failure_type or "verifier_agent",
            persisted_verifier_result=verifier_result,
        )

    return VerifierConflictResolution(
        final_status=checker_status,
        final_reason_codes=checker_reason_codes,
        final_summary=checker_summary,
        final_required_action_type=checker_required_action_type,
        final_failure_type=checker_failure_type,
        persisted_verifier_result=verifier_result,
    )


def _severity(status: VerificationStatus) -> int:
    return _STATUS_SEVERITY[status]


def _append_reason(
    reason_codes: tuple[str, ...],
    reason_code: str,
) -> tuple[str, ...]:
    if reason_code in reason_codes:
        return reason_codes
    return (*reason_codes, reason_code)


def _action_or_human_review(action_type: str | None) -> str:
    return action_type if action_type is not None else "human_review"
