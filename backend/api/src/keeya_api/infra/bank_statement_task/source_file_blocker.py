from __future__ import annotations

from collections.abc import Mapping, Sequence

from keeya_domain import RequiredActionType, VerificationStatus

from .models import BankStatementJobRecord, BankStatementProcessingDecision
from .processing import apply_bank_statement_processing_decision

STORAGE_OBJECT_MISSING = "STORAGE_OBJECT_MISSING"
STORAGE_BLOCKER_SURFACE = "storage"
STORAGE_RECOMMENDED_ACTION = "retry_after_fix"


def apply_bank_statement_source_file_blocker(
    job: BankStatementJobRecord,
    *,
    message: str,
    source_file_snapshot: Mapping[str, object] | None = None,
    raw_rows: Sequence[Mapping[str, object]] = (),
    normalized_rows: Sequence[Mapping[str, object]] = (),
) -> BankStatementJobRecord:
    """把 worker 侧原始 source_file 不可用收口为可恢复待办。

    中文注释：这里复用 bank_statement task store 的正式 decision 入口创建
    `upload_missing_file` work_item、notification 与 checker result，不触碰 19 号持有
    的通用 `work_item_service`。这保证 storage blocker 和普通 checker blocker 共享
    jobs/job_items/work_items 的幂等语义。
    """

    checker_payload = build_source_file_blocker_checker_payload(job=job, message=message)
    return apply_bank_statement_processing_decision(
        job,
        BankStatementProcessingDecision(
            verification_status=VerificationStatus.FAIL,
            required_action_type=RequiredActionType.UPLOAD_MISSING_FILE,
            checker_message=message,
            reason_codes=(STORAGE_OBJECT_MISSING,),
            failure_type="source_file_missing",
            details=_blocker_details(job),
        ),
        source_file_snapshot=source_file_snapshot,
        raw_rows=raw_rows,
        normalized_rows=normalized_rows,
        checker_payload=checker_payload,
        prompt_runtime_metadata=None,
    )


def build_source_file_blocker_checker_payload(
    *,
    job: BankStatementJobRecord,
    message: str,
) -> dict[str, object]:
    return {
        "verification_status": VerificationStatus.FAIL.value,
        "required_action_type": RequiredActionType.UPLOAD_MISSING_FILE.value,
        "checker_message": message,
        "reason_codes": [STORAGE_OBJECT_MISSING],
        "failure_type": "source_file_missing",
        **_blocker_details(job),
    }


def _blocker_details(job: BankStatementJobRecord) -> dict[str, object]:
    return {
        "reason_code": STORAGE_OBJECT_MISSING,
        "blocker_surface": STORAGE_BLOCKER_SURFACE,
        "recommended_action": STORAGE_RECOMMENDED_ACTION,
        "source_file_id": job.source_file_id,
        "job_id": job.job_id,
    }
