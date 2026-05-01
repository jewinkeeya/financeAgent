from __future__ import annotations

from collections.abc import Mapping

from fastapi import status

from keeya_api.application.reporting_engine import ReportingError
from keeya_api.application.reporting_version_service import _row_to_report_artifact
from keeya_api.infra.database import get_engine
from keeya_api.infra.reporting_store import get_report_artifact_row
from keeya_contracts.auth import AuthContext

OWNER_REVIEW_ACTIONS = ("retry_generation", "mark_undeliverable", "contact_admin")


def get_report_owner_review_checklist(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> dict[str, object]:
    """Return a read-only owner review checklist for one report artifact.

    AI 编辑注释：老板端复核只读已存 artifact 的 checker warning/error。
    这里不写 approval 状态、不提供 finalize override，也不重新计算报表，避免
    owner UI 绕过 strict statutory publish gate。
    """

    with get_engine().begin() as connection:
        row = get_report_artifact_row(
            connection,
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
        )
    if row is None:
        raise ReportingError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="report artifact not found",
        )
    artifact = _row_to_report_artifact(row)
    warning_items = [
        _issue_item(issue.model_dump(mode="json"), severity="WARN")
        for issue in artifact.warnings
    ]
    error_items = [
        _issue_item(issue.model_dump(mode="json"), severity="FAIL")
        for issue in artifact.errors
    ]
    items = [*error_items, *warning_items]
    if not items:
        items = [
            {
                "item_id": f"{artifact.id}:checker_passed",
                "severity": "PASS",
                "code": "checker_passed",
                "message": "Checker passed for this stored artifact.",
                "available_actions": ["retry_generation"],
            }
        ]
    return {
        "artifact_id": artifact.id,
        "checker_verdict": artifact.verification_status.value,
        "review_state": _review_state(
            checker_verdict=artifact.verification_status.value,
            issue_count=len(error_items) + len(warning_items),
        ),
        "can_finalize_override": False,
        "available_actions": list(OWNER_REVIEW_ACTIONS),
        "items": items,
    }


def _issue_item(issue: Mapping[str, object], *, severity: str) -> dict[str, object]:
    code = str(issue.get("code") or "report_checker_issue")
    return {
        "item_id": code,
        "severity": severity,
        "code": code,
        "message": str(issue.get("message") or code),
        "available_actions": list(OWNER_REVIEW_ACTIONS),
    }


def _review_state(*, checker_verdict: str, issue_count: int) -> str:
    if checker_verdict == "FAIL":
        return "marked_undeliverable"
    if issue_count > 0 or checker_verdict == "WARN":
        return "pending_review"
    return "review_passed"
