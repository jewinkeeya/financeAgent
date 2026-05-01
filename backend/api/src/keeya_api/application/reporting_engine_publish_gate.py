from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_contracts.shared import ReportGenerateRequestContract, ReportIssueContract
from keeya_domain import VerificationStatus


@dataclass(frozen=True, slots=True)
class StrictStatutoryPublishGateDecision:
    allow_publish: bool
    verification_status: VerificationStatus
    reason_codes: tuple[str, ...]
    issue_codes: tuple[str, ...]
    evidence: dict[str, object]


def evaluate_strict_statutory_publish_gate(
    *,
    request: ReportGenerateRequestContract,
    warnings: Sequence[ReportIssueContract],
    errors: Sequence[ReportIssueContract],
) -> StrictStatutoryPublishGateDecision:
    """Evaluate whether strict/statutory report output may be finalized."""

    strict_or_statutory = bool(request.strict_mode) or request.report_family != "operating"
    warning_codes = _issue_codes(warnings)
    error_codes = _issue_codes(errors)
    issue_codes = (*warning_codes, *error_codes)
    status = _status_for_issues(warning_codes=warning_codes, error_codes=error_codes)
    allow_publish = (not strict_or_statutory) or status is VerificationStatus.PASS
    reason_codes = (
        issue_codes
        if issue_codes
        else ("strict_statutory_publish_gate_passed",)
    )
    # AI 编辑注释：这个 gate 只消费本次 reporting checker 已经产生的 warning/error，
    # 不读取聊天缓存、不写业务状态，也不把 WARN 降级成可忽略提示；定稿前阻断才能
    # 保证 report_versions/report_artifacts 不出现“带严重 warning 的正式版本”。
    return StrictStatutoryPublishGateDecision(
        allow_publish=allow_publish,
        verification_status=status,
        reason_codes=tuple(reason_codes),
        issue_codes=tuple(issue_codes),
        evidence={
            "strict_mode": bool(request.strict_mode),
            "report_family": request.report_family,
            "warning_codes": list(warning_codes),
            "error_codes": list(error_codes),
            "finalize": bool(request.finalize),
        },
    )


def publish_gate_to_sync_decision(
    decision: StrictStatutoryPublishGateDecision,
    *,
    sync_decision: SyncVerifierGateDecision | None = None,
) -> SyncVerifierGateDecision:
    evidence = {
        "verdict": decision.verification_status.value,
        "reason_codes": list(decision.reason_codes),
        "provider_error_code": None,
        "degraded": False,
        "strict_statutory_publish_gate": dict(decision.evidence),
    }
    if sync_decision is not None:
        evidence["sync_gate_evidence"] = dict(sync_decision.evidence)
    return SyncVerifierGateDecision(
        allow_write=decision.allow_publish,
        verification_status=decision.verification_status,
        reason_codes=decision.reason_codes,
        degraded=False,
        provider_error_code=None,
        human_review_required=not decision.allow_publish,
        evidence=evidence,
    )


def _status_for_issues(
    *,
    warning_codes: tuple[str, ...],
    error_codes: tuple[str, ...],
) -> VerificationStatus:
    if error_codes:
        return VerificationStatus.FAIL
    if warning_codes:
        return VerificationStatus.WARN
    return VerificationStatus.PASS


def _issue_codes(issues: Sequence[ReportIssueContract]) -> tuple[str, ...]:
    return tuple(issue.code for issue in issues if issue.code)
