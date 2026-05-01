from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import Connection

from keeya_domain import (
    Channel,
    SourceChannel,
    TaskState,
    VerificationStatus,
)
from migrations.schema import (
    job_items,
    jobs,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .checksum_guard import (
    _guard_cross_employee_checksum_duplicate,
    _load_ocr_checksum_candidate_jobs,
)
from .models import (
    OCR_BUSINESS_REF_TYPE,
    OCR_JOB_ITEM_KEYS,
    OCR_JOB_TYPE,
    OcrChecksumDuplicateConflictError,
    OcrJobRecord,
    RequiredActionConflictError,
)
from .recovery import (
    _load_job_row,
)
from .storage import (
    _insert_audit_log,
    _insert_notification,
    _row_to_job_record,
)
from .value_helpers import (
    _build_deeplink,
    _build_job_dedupe_key,
    _request_source_for_source_channel,
)


def _create_or_reuse_ocr_submission_in_connection(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    source_channel: SourceChannel,
    initiator_id: str,
    source_file_owner_id: str | None = None,
    old_job_id: str | None = None,
    reuse_checksum_candidates: bool = False,
    now: datetime,
) -> OcrJobRecord:
    _guard_cross_employee_checksum_duplicate(
        connection,
        company_id=company_id,
        source_file_id=source_file_id,
        source_file_owner_id=source_file_owner_id or initiator_id,
        source_channel=source_channel,
    )
    dedupe_key = _build_job_dedupe_key(source_file_id)
    existing = connection.execute(
        select(jobs).where(
            jobs.c.company_id == company_id,
            jobs.c.dedupe_key == dedupe_key,
        )
    ).mappings().one_or_none()
    if existing is not None:
        if old_job_id is not None:
            if (
                existing["source_channel"] != source_channel.value
                or existing["initiator_id"] != initiator_id
                or existing["business_ref_id"] != source_file_id
            ):
                raise RequiredActionConflictError(
                    "replacement OCR job conflicts with an existing submission",
                    job_id=str(existing["id"]),
                    reason_code="replacement_job_conflict",
                    job_version=int(existing["job_version"]),
                )
            linked_old_job = connection.execute(
                select(jobs.c.id).where(
                    jobs.c.company_id == company_id,
                    jobs.c.superseded_by_job_id == existing["id"],
                )
            ).mappings().first()
            if linked_old_job is not None and linked_old_job["id"] != old_job_id:
                raise RequiredActionConflictError(
                    "replacement OCR job is already linked to another OCR task",
                    job_id=str(existing["id"]),
                    reason_code="replacement_job_conflict",
                    job_version=int(existing["job_version"]),
                )
        return _row_to_job_record(existing)

    if reuse_checksum_candidates:
        checksum_candidates = _load_ocr_checksum_candidate_jobs(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
            source_file_owner_id=source_file_owner_id or initiator_id,
        )
        if checksum_candidates:
            # 普通 OCR 提交必须沿用 checksum 级 active dedupe。
            # 这里放在 connection-scoped helper 中，确保 API 新提交和员工补传提交
            # 共享同一套 job/job_items 创建代码，同时不改变 replacement 路径对
            # old_job_id/superseded_by_job_id 的额外 CAS 约束。
            if source_channel is SourceChannel.TEAM_BOT:
                return _row_to_job_record(checksum_candidates[0])
            if len(checksum_candidates) == 1:
                return _row_to_job_record(checksum_candidates[0])
            raise OcrChecksumDuplicateConflictError(
                "same checksum has multiple visible OCR tasks"
            )

    # 补传文件使用现有 OCR job 结构，不新增版本表。
    # 这里必须和 `create_ocr_submission()` 写入同构的 job/job_items/accepted 通知，
    # 但放在调用方事务里，确保“旧卡 supersede”和“新 job 创建”要么同时成功，要么同时回滚。
    job_id = str(uuid4())
    item_ids = {item_key: str(uuid4()) for item_key in OCR_JOB_ITEM_KEYS}
    connection.execute(
        jobs.insert().values(
            id=job_id,
            company_id=company_id,
            job_type=OCR_JOB_TYPE,
            source_channel=source_channel.value,
            initiator_id=initiator_id,
            business_ref_type=OCR_BUSINESS_REF_TYPE,
            business_ref_id=source_file_id,
            task_state=TaskState.QUEUED.value,
            verification_status=VerificationStatus.PENDING.value,
            dedupe_key=dedupe_key,
            latest_message="invoice OCR task accepted",
            job_version=1,
            current_job_item_id=item_ids["prepare_input"],
            created_at=now,
            updated_at=now,
        )
    )
    connection.execute(
        job_items.insert(),
        [
            {
                "id": item_ids["prepare_input"],
                "job_id": job_id,
                "item_key": "prepare_input",
                "seq_no": 1,
                "task_state": TaskState.QUEUED.value,
                "job_version": 1,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["parse_document"],
                "job_id": job_id,
                "item_key": "parse_document",
                "seq_no": 2,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["run_checker"],
                "job_id": job_id,
                "item_key": "run_checker",
                "seq_no": 3,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["persist_result"],
                "job_id": job_id,
                "item_key": "persist_result",
                "seq_no": 4,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "created_at": now,
                "updated_at": now,
            },
            {
                "id": item_ids["publish_notification"],
                "job_id": job_id,
                "item_key": "publish_notification",
                "seq_no": 5,
                "task_state": TaskState.PENDING.value,
                "job_version": 1,
                "created_at": now,
                "updated_at": now,
            },
        ],
    )
    _insert_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=initiator_id,
        channel=Channel(source_channel.value),
        event_type="accepted",
        task_state=TaskState.QUEUED,
        object_type=OCR_BUSINESS_REF_TYPE,
        object_id=source_file_id,
        summary="invoice OCR task accepted",
        required_actor_role=None,
        next_action=None,
        deadline_at=None,
        deeplink_url=_build_deeplink(job_id),
    )
    _insert_audit_log(
        connection,
        company_id=company_id,
        actor_id=initiator_id,
        actor_role=None,
        action="job.created",
        object_type="job",
        object_id=job_id,
        request_source=_request_source_for_source_channel(source_channel),
        job_id=job_id,
        reason=None,
        created_at=now,
    )
    return _row_to_job_record(_load_job_row(connection, job_id))
