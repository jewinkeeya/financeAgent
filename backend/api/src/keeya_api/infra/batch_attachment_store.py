from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.infra.ocr_task_store import (
    OCR_JOB_TYPE,
    OcrTaskSummary,
    get_ocr_task_summary,
)
from keeya_domain import AppRole, RequestSource, SourceChannel, TaskState, VerificationStatus
from migrations.schema import (  # type: ignore[import-untyped]
    audit_logs,
    job_items,
    jobs,
    source_files,
)

BATCH_ATTACHMENT_JOB_TYPE = "batch_attachment_process"
BATCH_ATTACHMENT_BUSINESS_REF_TYPE = "source_batch"
SOURCE_FILE_NOT_FOUND_ERROR_CODE = "SOURCE_FILE_NOT_FOUND_OR_NOT_ACCESSIBLE"
OCR_RESULT_FAILED_ERROR_CODE = "OCR_RESULT_FAILED"
OCR_SUBMISSION_REJECTED_ERROR_CODE = "OCR_SUBMISSION_REJECTED"

_STRUCTURED_REASON_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]+$")


class BatchAttachmentStoreError(RuntimeError):
    pass


class BatchManifestConflictError(BatchAttachmentStoreError):
    def __init__(self, source_batch_id: str) -> None:
        super().__init__(
            f"batch manifest does not match existing source_batch_id={source_batch_id}"
        )
        self.reason_code = "CONFLICT_BATCH_SET"
        self.source_batch_id = source_batch_id


class BatchContextNotFoundError(BatchAttachmentStoreError):
    def __init__(self, source_batch_id: str) -> None:
        super().__init__(f"batch context not found for source_batch_id={source_batch_id}")
        self.reason_code = "BATCH_NOT_FOUND"
        self.source_batch_id = source_batch_id


@dataclass(frozen=True, slots=True)
class BatchAttachmentManifestItem:
    id: str
    source_file_id: str
    error_code: str | None
    failure_reason: str | None
    next_action: str | None


@dataclass(frozen=True, slots=True)
class BatchAttachmentContext:
    job_id: str
    source_batch_id: str
    batch_hash: str
    items: tuple[BatchAttachmentManifestItem, ...]

    @property
    def source_file_ids(self) -> tuple[str, ...]:
        return tuple(item.source_file_id for item in self.items)


@dataclass(frozen=True, slots=True)
class OcrJobSnapshot:
    source_file_id: str
    job_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    required_action_type: str | None
    error_code: str | None


def get_or_create_batch_context(
    *,
    company_id: str,
    source_batch_id: str,
    source_file_ids: Sequence[str],
    source_channel: SourceChannel,
    initiator_id: str,
) -> BatchAttachmentContext:
    engine = get_engine()
    try:
        with engine.begin() as connection:
            existing = _load_batch_job(connection, company_id, source_batch_id)
            if existing is not None:
                manifest = _load_batch_manifest(connection, str(existing["id"]))
                if manifest != tuple(source_file_ids):
                    raise BatchManifestConflictError(source_batch_id)
                return _context_from_row(connection, existing)

            return _create_batch_context(
                connection,
                company_id=company_id,
                source_batch_id=source_batch_id,
                source_file_ids=source_file_ids,
                source_channel=source_channel,
                initiator_id=initiator_id,
            )
    except IntegrityError as exc:
        # 并发重复提交可能同时越过首次查询并撞上 jobs 的 company+dedupe
        # 唯一键；这里回读已落库 manifest，保持 source_batch_id 的幂等语义。
        with engine.begin() as connection:
            existing = _load_batch_job(connection, company_id, source_batch_id)
            if existing is None:
                raise
            manifest = _load_batch_manifest(connection, str(existing["id"]))
            if manifest != tuple(source_file_ids):
                raise BatchManifestConflictError(source_batch_id) from exc
            return _context_from_row(connection, existing)


def get_batch_context(*, company_id: str, source_batch_id: str) -> BatchAttachmentContext:
    engine = get_engine()
    with engine.begin() as connection:
        row = _load_batch_job(connection, company_id, source_batch_id)
        if row is None:
            raise BatchContextNotFoundError(source_batch_id)
        return _context_from_row(connection, row)


def source_file_exists_for_company(*, company_id: str, source_file_id: str) -> bool:
    engine = get_engine()
    with engine.begin() as connection:
        return (
            connection.execute(
                select(source_files.c.id).where(
                    source_files.c.company_id == company_id,
                    source_files.c.id == source_file_id,
                )
            ).one_or_none()
            is not None
        )


def load_ocr_job_snapshot(
    *,
    company_id: str,
    source_file_id: str,
) -> OcrJobSnapshot | None:
    engine = get_engine()
    with engine.begin() as connection:
        job_row = _load_exact_ocr_job_row(
            connection,
            company_id=company_id,
            source_file_id=source_file_id,
        )
        if job_row is None:
            job_row = _load_checksum_ocr_job_candidate(
                connection,
                company_id=company_id,
                source_file_id=source_file_id,
            )
    if job_row is None:
        return None

    summary = get_ocr_task_summary(company_id=company_id, job_id=str(job_row["id"]))
    with engine.begin() as connection:
        refreshed_job = connection.execute(
            select(jobs).where(jobs.c.id == summary.job_id)
        ).mappings().one()
        error_code = _derive_error_code(connection, summary=summary, job_row=refreshed_job)

    return OcrJobSnapshot(
        source_file_id=source_file_id,
        job_id=summary.job_id,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        required_action_type=(
            summary.required_action_type.value if summary.required_action_type is not None else None
        ),
        error_code=error_code,
    )


def compute_batch_hash(source_file_ids: Sequence[str]) -> str:
    # 批次 hash 绑定 manifest 的有序文件序列，不能排序后再算。
    # PRD 08 的批量桌面视图需要逐文件定位异常；同一 source_batch_id 下顺序变化
    # 代表不同的用户可见批次集合，必须触发 CONFLICT_BATCH_SET 而不是复用旧 parent。
    payload = json.dumps(list(source_file_ids), ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_exact_ocr_job_row(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == OCR_JOB_TYPE,
                jobs.c.business_ref_type == "source_file",
                jobs.c.business_ref_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_checksum_ocr_job_candidate(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping | None:
    source_file_row = (
        connection.execute(
            select(source_files.c.checksum).where(
                source_files.c.company_id == company_id,
                source_files.c.id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    if source_file_row is None:
        return None

    # 单文件 OCR 提交已经按 checksum 复用既有 job；批量快照也必须沿用同一个
    # 读取口径。这里只读取同公司同 checksum 的最早 OCR job，并把它投影到当前
    # manifest file_id，避免重复创建 child job 或把复用结果误算成批次失败。
    return (
        connection.execute(
            select(jobs)
            .join(
                source_files,
                (jobs.c.company_id == source_files.c.company_id)
                & (jobs.c.business_ref_id == source_files.c.id),
            )
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == OCR_JOB_TYPE,
                jobs.c.business_ref_type == "source_file",
                source_files.c.company_id == company_id,
                source_files.c.checksum == source_file_row["checksum"],
            )
            .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
        )
        .mappings()
        .first()
    )


def sync_batch_context_state(
    *,
    company_id: str,
    source_batch_id: str,
    items: Sequence[Mapping[str, object]],
) -> None:
    engine = get_engine()
    with engine.begin() as connection:
        batch_row = _load_batch_job(connection, company_id, source_batch_id)
        if batch_row is None:
            raise BatchContextNotFoundError(source_batch_id)

        manifest_rows = _load_batch_manifest_rows(connection, str(batch_row["id"]))
        item_by_file = {str(item["file_id"]): item for item in items}
        item_state_by_file = {
            file_id: _batch_item_status_to_task_state(str(item["status"])).value
            for file_id, item in item_by_file.items()
        }
        now = _utc_now()

        # parent batch job 只同步批次快照状态，真正 OCR 生命周期仍由
        # invoice_ocr job 自己推进；这里更新 job_items 是为了让任务系统能追踪批次 manifest，
        # 不是新增第二套 OCR 状态机。
        for manifest_row in manifest_rows:
            file_id = _manifest_source_file_id(manifest_row)
            item = item_by_file.get(file_id)
            status_value = item_state_by_file.get(file_id, TaskState.FAILED.value)
            connection.execute(
                update(job_items)
                .where(job_items.c.id == manifest_row["id"])
                .values(
                    task_state=status_value,
                    blocked_action_type=(
                        str(item["next_action"])
                        if item is not None and item.get("next_action") is not None
                        else None
                    ),
                    last_error=_encode_manifest_error(item),
                    updated_at=now,
                    finished_at=now if status_value != TaskState.RUNNING.value else None,
                )
            )

        has_processing = any(item["status"] == "processing" for item in items)
        has_failed = any(item["status"] == "failed" for item in items)
        has_action = any(item["status"] == "requires_user_action" for item in items)
        parent_state = TaskState.RUNNING if has_processing else TaskState.SUCCEEDED
        verification_status = _batch_verification_status(
            has_processing=has_processing,
            has_failed=has_failed,
            has_action=has_action,
        )
        current_item_id = _select_current_batch_item_id(manifest_rows, items)

        connection.execute(
            update(jobs)
            .where(jobs.c.id == batch_row["id"])
            .values(
                task_state=parent_state.value,
                verification_status=verification_status.value,
                current_job_item_id=current_item_id,
                latest_message=(
                    "batch attachment processing"
                    if has_processing
                    else "batch attachment processing completed"
                ),
                started_at=func.coalesce(jobs.c.started_at, now),
                finished_at=None if has_processing else now,
                updated_at=now,
            )
        )


def _create_batch_context(
    connection: Connection,
    *,
    company_id: str,
    source_batch_id: str,
    source_file_ids: Sequence[str],
    source_channel: SourceChannel,
    initiator_id: str,
) -> BatchAttachmentContext:
    now = _utc_now()
    batch_job_id = str(uuid4())
    manifest_item_ids = [str(uuid4()) for _ in source_file_ids]

    connection.execute(
        jobs.insert().values(
            id=batch_job_id,
            company_id=company_id,
            job_type=BATCH_ATTACHMENT_JOB_TYPE,
            source_channel=source_channel.value,
            initiator_id=initiator_id,
            required_actor_role=AppRole.FINANCE.value,
            business_ref_type=BATCH_ATTACHMENT_BUSINESS_REF_TYPE,
            business_ref_id=source_batch_id,
            task_state=TaskState.QUEUED.value,
            verification_status=VerificationStatus.PENDING.value,
            dedupe_key=f"{BATCH_ATTACHMENT_JOB_TYPE}:{source_batch_id}",
            latest_message="batch attachment process accepted",
            job_version=1,
            current_job_item_id=manifest_item_ids[0] if manifest_item_ids else None,
            created_at=now,
            updated_at=now,
        )
    )
    connection.execute(
        job_items.insert(),
        [
            {
                "id": item_id,
                "job_id": batch_job_id,
                "item_key": f"f{index:03d}",
                "seq_no": index,
                "task_state": TaskState.QUEUED.value,
                "job_version": 1,
                "resume_target": source_file_id,
                "created_at": now,
                "updated_at": now,
            }
            for index, (item_id, source_file_id) in enumerate(
                zip(manifest_item_ids, source_file_ids, strict=True),
                start=1,
            )
        ],
    )
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            company_id=company_id,
            actor_id=initiator_id,
            actor_role=AppRole.FINANCE.value,
            action="job.created",
            object_type="job",
            object_id=batch_job_id,
            request_source=RequestSource.PAGE_ACTION.value,
            job_id=batch_job_id,
            reason=None,
            created_at=now,
        )
    )
    return _context_from_row(connection, _load_job_by_id(connection, batch_job_id))


def _context_from_row(connection: Connection, row: RowMapping) -> BatchAttachmentContext:
    manifest_rows = _load_batch_manifest_rows(connection, str(row["id"]))
    items = tuple(_manifest_item_from_row(manifest_row) for manifest_row in manifest_rows)
    return BatchAttachmentContext(
        job_id=str(row["id"]),
        source_batch_id=str(row["business_ref_id"]),
        batch_hash=compute_batch_hash(tuple(item.source_file_id for item in items)),
        items=items,
    )


def _manifest_item_from_row(row: RowMapping) -> BatchAttachmentManifestItem:
    error_code, failure_reason, next_action = _decode_manifest_error(row)
    return BatchAttachmentManifestItem(
        id=str(row["id"]),
        source_file_id=_manifest_source_file_id(row),
        error_code=error_code,
        failure_reason=failure_reason,
        next_action=next_action,
    )


def _load_batch_job(
    connection: Connection,
    company_id: str,
    source_batch_id: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == BATCH_ATTACHMENT_JOB_TYPE,
                jobs.c.business_ref_type == BATCH_ATTACHMENT_BUSINESS_REF_TYPE,
                jobs.c.business_ref_id == source_batch_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_job_by_id(connection: Connection, job_id: str) -> RowMapping:
    return connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()


def _load_batch_manifest(connection: Connection, batch_job_id: str) -> tuple[str, ...]:
    return tuple(
        _manifest_source_file_id(row) for row in _load_batch_manifest_rows(connection, batch_job_id)
    )


def _load_batch_manifest_rows(connection: Connection, batch_job_id: str) -> list[RowMapping]:
    return list(
        connection.execute(
            select(job_items).where(job_items.c.job_id == batch_job_id).order_by(job_items.c.seq_no)
        )
        .mappings()
        .all()
    )


def _derive_error_code(
    connection: Connection,
    *,
    summary: OcrTaskSummary,
    job_row: RowMapping,
) -> str | None:
    if summary.task_state not in {
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.EXPIRED,
        TaskState.REQUIRES_USER_ACTION,
    } and summary.verification_status is not VerificationStatus.FAIL:
        return None

    # 失败码只从结构化 reason 中提取，不读取 latest_message/checker_message。
    # 这样可以避免把自然语言 OCR 说明反向解析成业务错误码，符合 merge-plan 的错误边界。
    audit_reason = _latest_structured_audit_reason(connection, summary.job_id)
    if audit_reason is not None:
        return audit_reason

    for column_name in ("timeout_reason", "expired_reason"):
        reason_code = _normalize_structured_reason(job_row[column_name])
        if reason_code is not None:
            return reason_code
    if summary.task_state in {TaskState.FAILED, TaskState.CANCELLED, TaskState.EXPIRED}:
        return OCR_RESULT_FAILED_ERROR_CODE
    if summary.verification_status is VerificationStatus.FAIL:
        return OCR_RESULT_FAILED_ERROR_CODE
    return None


def _latest_structured_audit_reason(connection: Connection, job_id: str) -> str | None:
    rows = (
        connection.execute(
            select(audit_logs.c.reason)
            .where(
                audit_logs.c.job_id == job_id,
                audit_logs.c.action.in_(("job.completed", "job.requires_user_action")),
                audit_logs.c.reason.is_not(None),
            )
            .order_by(audit_logs.c.created_at.desc())
        )
        .scalars()
        .all()
    )
    for reason in rows:
        first_reason = str(reason).split(",", 1)[0].strip()
        normalized = _normalize_structured_reason(first_reason)
        if normalized is not None:
            return normalized
    return None


def _normalize_structured_reason(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized_value = value.strip()
    if not normalized_value or not _STRUCTURED_REASON_PATTERN.fullmatch(normalized_value):
        return None
    # 单词型 failure_reason 可能来自 Python 异常文本，例如 "timeout" 或
    # "boom"；只有含结构化分隔符的 reason_codes 才能转换成业务错误码。
    if not any(separator in normalized_value for separator in ("_", ":", ".", "-")):
        return None
    return re.sub(r"[^A-Za-z0-9]+", "_", normalized_value).strip("_").upper()


def _batch_item_status_to_task_state(status: str) -> TaskState:
    if status == "processing":
        return TaskState.RUNNING
    if status == "confirmed":
        return TaskState.SUCCEEDED
    if status == "requires_user_action":
        return TaskState.REQUIRES_USER_ACTION
    return TaskState.FAILED


def _batch_verification_status(
    *,
    has_processing: bool,
    has_failed: bool,
    has_action: bool,
) -> VerificationStatus:
    # parent batch 的 verification_status 是任务系统严重级摘要，不是完成度。
    # 因此即使还有 processing item，只要已有文件级失败也必须优先暴露 FAIL。
    if has_failed:
        return VerificationStatus.FAIL
    if has_action:
        return VerificationStatus.WARN
    if has_processing:
        return VerificationStatus.PENDING
    return VerificationStatus.PASS


def _select_current_batch_item_id(
    manifest_rows: Sequence[RowMapping],
    items: Sequence[Mapping[str, object]],
) -> str | None:
    if not manifest_rows:
        return None
    priority_by_file = {
        str(item["file_id"]): _status_priority(str(item["status"]))
        for item in items
    }
    return str(
        min(
            manifest_rows,
            key=lambda row: (
                priority_by_file.get(_manifest_source_file_id(row), 99),
                int(row["seq_no"]),
            ),
        )["id"]
    )


def _status_priority(status: str) -> int:
    if status == "processing":
        return 0
    if status == "requires_user_action":
        return 1
    if status == "failed":
        return 2
    return 3


def _encode_manifest_error(item: Mapping[str, object] | None) -> str | None:
    if item is None or item.get("status") != "failed":
        return None
    return json.dumps(
        {
            "error_code": item.get("error_code"),
            "failure_reason": item.get("failure_reason"),
            "next_action": item.get("next_action"),
        },
        ensure_ascii=True,
        sort_keys=True,
    )


def _decode_manifest_error(row: RowMapping) -> tuple[str | None, str | None, str | None]:
    last_error = row["last_error"]
    fallback_next_action = (
        str(row["blocked_action_type"]) if row["blocked_action_type"] else None
    )
    if not isinstance(last_error, str) or not last_error:
        return None, None, fallback_next_action
    try:
        payload = json.loads(last_error)
    except json.JSONDecodeError:
        return None, last_error, fallback_next_action
    if not isinstance(payload, Mapping):
        return None, last_error, fallback_next_action
    return (
        str(payload["error_code"]) if payload.get("error_code") is not None else None,
        str(payload["failure_reason"]) if payload.get("failure_reason") is not None else None,
        str(payload["next_action"]) if payload.get("next_action") is not None else None,
    )


def _manifest_source_file_id(row: RowMapping) -> str:
    return str(row["resume_target"] or row["item_key"])


def _utc_now() -> datetime:
    return datetime.now(UTC)
