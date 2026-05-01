from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from sqlalchemy import delete, select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.application.export_prepare import (
    EXPORT_BUSINESS_REF_TYPE,
    EXPORT_FILE_RESULT_REF_TYPE,
    EXPORT_PREPARE_TASK_ITEM_KEYS,
    EXPORT_PREPARE_TELEMETRY_MESSAGE_TEMPLATE,
    EXPORT_PREPARE_TOOL_NAME,
    parse_export_prepare_dedupe_key,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.export_checker import (
    EXPORT_CHECKER_NAME,
    EXPORT_CHECKER_RULE_VERSION,
    ExportCheckerResult,
    evaluate_export_checker,
)
from keeya_api.infra.export_store import (
    EXPORT_PREPARE_JOB_TYPE,
    build_export_file_name,
    build_export_id,
    build_export_payload,
    build_storage_key,
    export_file_row_to_contract,
    get_export_file_by_id,
    get_export_file_by_unique_key,
    get_report_artifact_by_id,
    insert_export_file,
    write_export_bytes,
)
from keeya_api.infra.export_store import (
    render_export_content as default_render_export_content,
)
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.reporting_store import backfill_report_file_materialization
from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_contracts.shared import ReportExportFileContract
from keeya_domain import TaskState, VerificationStatus
from migrations.schema import export_files, job_items, jobs  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

EXPORT_PREPARE_TIMEOUT_SECONDS = 20
_TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.SUCCEEDED.value,
        TaskState.FAILED.value,
        TaskState.CANCELLED.value,
        TaskState.EXPIRED.value,
    }
)

ExportRenderCallable = Callable[[RowMapping, str], bytes]


class ExportPrepareExecutionResult(TypedDict):
    job_id: str
    task_state: str
    verification_status: str
    reason_code: str | None
    summary: str


@dataclass(frozen=True, slots=True)
class ExportPrepareJobRecord:
    job_id: str
    company_id: str
    source_channel: str
    initiator_id: str
    business_ref_type: str
    business_ref_id: str
    task_state: str
    verification_status: str
    dedupe_key: str
    job_version: int
    latest_message: str | None
    failure_reason: str | None
    timeout_reason: str | None


class _ExportPrepareTimeout(Exception):
    def __init__(self, *, item_key: str, observed_at: datetime) -> None:
        super().__init__(f"export_prepare timeout at {item_key}")
        self.item_key = item_key
        self.observed_at = observed_at


class _ExportCheckerFailure(Exception):
    def __init__(self, checker_result: ExportCheckerResult) -> None:
        super().__init__(checker_result.reason_code or "export_checker_failed")
        self.checker_result = checker_result


def process_queued_export_prepare_job(
    job_id: str | None = None,
    *,
    render_export_content: ExportRenderCallable | None = None,
) -> ExportPrepareExecutionResult | None:
    queued_job = _get_next_queued_job(job_id)
    if queued_job is None:
        return None

    started_at = _utc_now()
    running_job = _claim_job_running(queued_job.job_id, now=started_at)
    if running_job is None:
        return None
    deadline_at = started_at + timedelta(seconds=EXPORT_PREPARE_TIMEOUT_SECONDS)
    renderer = render_export_content or _default_render_export_content
    completed_checker_result: ExportCheckerResult | None = None
    persisted_export_contract: ReportExportFileContract | None = None

    try:
        artifact_row, export_format = _run_prepare_input(
            job=running_job,
            deadline_at=deadline_at,
        )
        payload = _run_render_file(
            job=running_job,
            artifact_row=artifact_row,
            export_format=export_format,
            deadline_at=deadline_at,
            render_export_content=renderer,
        )
        checker_result = _run_checker(
            job=running_job,
            payload=payload,
            deadline_at=deadline_at,
        )
        # checker 一旦完成就先落入 job_check_results，再进入业务结果
        # 持久化。这样后续 persist_result 或 publish_notification 超时/异常时，
        # telemetry 的 verification.completed 与结构化 checker 事实源保持一致。
        _record_checker_result(running_job.job_id, checker_result)
        completed_checker_result = checker_result
        if checker_result.status != VerificationStatus.PASS.value:
            final_job = _finalize_failed(
                job=running_job,
                reason_code=checker_result.reason_code or "export_checker_failed",
                summary=checker_result.summary,
                timeout_reason=None,
                deadline_at=deadline_at,
            )
            _log_task_telemetry(
                job=final_job,
                checker_result=checker_result,
                export_file=None,
                runtime_failed=False,
            )
            return _execution_result(final_job, checker_result.reason_code, checker_result.summary)

        try:
            export_row = _run_persist_result(
                job=running_job,
                artifact_row=artifact_row,
                payload=payload,
                deadline_at=deadline_at,
            )
        except _ExportCheckerFailure as exc:
            _record_checker_result(running_job.job_id, exc.checker_result)
            # 唯一冲突重读正式 export_files 时可能把先前渲染文件的 PASS
            # 改判为既有正式行的 FAIL。外层超时/异常兜底必须使用最新 checker 事实，
            # 否则 telemetry 会和 job_check_results 的最终结论不一致。
            completed_checker_result = exc.checker_result
            final_job = _finalize_failed(
                job=running_job,
                reason_code=exc.checker_result.reason_code or "export_checker_failed",
                summary=exc.checker_result.summary,
                timeout_reason=None,
                deadline_at=deadline_at,
            )
            _log_task_telemetry(
                job=final_job,
                checker_result=exc.checker_result,
                export_file=None,
                runtime_failed=False,
            )
            return _execution_result(
                final_job,
                exc.checker_result.reason_code,
                exc.checker_result.summary,
            )

        export_contract = export_file_row_to_contract(export_row)
        persisted_export_contract = export_contract
        final_job = _finalize_succeeded(
            job=running_job,
            export_file=export_contract,
            summary=checker_result.summary,
            deadline_at=deadline_at,
        )
        _log_task_telemetry(
            job=final_job,
            checker_result=checker_result,
            export_file=export_contract,
            runtime_failed=False,
        )
        return _execution_result(final_job, None, checker_result.summary)
    except _ExportPrepareTimeout as timeout:
        reason_code = f"export_prepare_timeout:{timeout.item_key}"
        if timeout.item_key == "publish_notification" and persisted_export_contract is not None:
            _delete_export_files_for_job(running_job.job_id)
        failed_job = _finalize_failed(
            job=running_job,
            reason_code=reason_code,
            summary="export prepare timed out",
            timeout_reason=reason_code,
            deadline_at=None,
        )
        _log_task_telemetry(
            job=failed_job,
            checker_result=completed_checker_result,
            export_file=None,
            runtime_failed=True,
        )
        return _execution_result(failed_job, reason_code, "export prepare timed out")
    except Exception as exc:
        # runtime exception 表示 render、存储或 DB 收敛没有完成，
        # 不能伪造 checker result，也不能把半成品文件登记为正式 `export_files`。
        if persisted_export_contract is not None:
            _delete_export_files_for_job(running_job.job_id)
        failed_job = _finalize_failed(
            job=running_job,
            reason_code="export_prepare_runtime_failed",
            summary="export prepare failed",
            timeout_reason=None,
            deadline_at=None,
        )
        _log_task_telemetry(
            job=failed_job,
            checker_result=completed_checker_result,
            export_file=None,
            runtime_failed=True,
        )
        raise RuntimeError("export_prepare worker failed") from exc


def _run_prepare_input(
    *,
    job: ExportPrepareJobRecord,
    deadline_at: datetime,
) -> tuple[RowMapping, str]:
    _raise_if_timed_out("prepare_input", deadline_at)
    _mark_item_running(job.job_id, "prepare_input")
    fields = parse_export_prepare_dedupe_key(job.dedupe_key)
    if fields.company_id is not None and fields.company_id != job.company_id:
        raise ValueError("export_prepare_dedupe_company_mismatch")
    if fields.artifact_id != job.business_ref_id or fields.job_type != EXPORT_PREPARE_JOB_TYPE:
        raise ValueError("export_prepare_dedupe_business_ref_mismatch")
    with get_engine().begin() as connection:
        artifact_row = get_report_artifact_by_id(connection, artifact_id=fields.artifact_id)
    if artifact_row is None:
        raise ValueError("report_artifact_not_found")
    if str(artifact_row["company_id"]) != job.company_id:
        raise ValueError("cross_company_artifact_denied")
    if str(artifact_row["source_version"]) != fields.source_version:
        raise ValueError("export_prepare_source_version_mismatch")
    _raise_if_timed_out("prepare_input", deadline_at)
    _mark_item_succeeded(job.job_id, "prepare_input")
    return artifact_row, fields.export_format


def _run_render_file(
    *,
    job: ExportPrepareJobRecord,
    artifact_row: RowMapping,
    export_format: str,
    deadline_at: datetime,
    render_export_content: ExportRenderCallable,
) -> dict[str, object]:
    _raise_if_timed_out("render_file", deadline_at)
    _mark_item_running(job.job_id, "render_file")
    export_id = build_export_id(
        company_id=job.company_id,
        artifact_id=str(artifact_row["id"]),
        export_format=export_format,
        source_version=str(artifact_row["source_version"]),
    )
    file_name = build_export_file_name(artifact_row=artifact_row, export_format=export_format)
    storage_key = build_storage_key(
        company_id=job.company_id,
        artifact_id=str(artifact_row["id"]),
        export_id=export_id,
        file_name=file_name,
    )
    content = render_export_content(artifact_row, export_format)
    checksum, size_bytes = write_export_bytes(storage_key=storage_key, content=content)
    payload = build_export_payload(
        artifact_row=artifact_row,
        job_id=job.job_id,
        export_format=export_format,
        checksum=checksum,
        size_bytes=size_bytes,
        generated_at=_utc_now(),
    )
    _raise_if_timed_out("render_file", deadline_at)
    _mark_item_succeeded(job.job_id, "render_file")
    return payload


def _run_checker(
    *,
    job: ExportPrepareJobRecord,
    payload: dict[str, object],
    deadline_at: datetime,
) -> ExportCheckerResult:
    _raise_if_timed_out("run_checker", deadline_at)
    _mark_item_running(job.job_id, "run_checker")
    checker_result = evaluate_export_checker(payload)
    _raise_if_timed_out("run_checker", deadline_at)
    _mark_item_succeeded(job.job_id, "run_checker")
    return checker_result


def _run_persist_result(
    *,
    job: ExportPrepareJobRecord,
    artifact_row: RowMapping,
    payload: dict[str, object],
    deadline_at: datetime,
) -> RowMapping:
    _raise_if_timed_out("persist_result", deadline_at)
    _mark_item_running(job.job_id, "persist_result")
    with get_engine().begin() as connection:
        try:
            with connection.begin_nested():
                insert_export_file(connection, payload=payload)
        except IntegrityError:
            existing = get_export_file_by_unique_key(
                connection,
                company_id=job.company_id,
                artifact_id=str(artifact_row["id"]),
                export_format=str(payload["export_format"]),
                source_version=str(payload["source_version"]),
            )
            if existing is None:
                raise
            existing_checker = evaluate_export_checker(existing)
            if existing_checker.status != VerificationStatus.PASS.value:
                raise _ExportCheckerFailure(existing_checker) from None
            row = existing
        else:
            persisted = get_export_file_by_id(
                connection,
                company_id=job.company_id,
                artifact_id=str(artifact_row["id"]),
                export_id=str(payload["id"]),
            )
            if persisted is None:
                raise RuntimeError("export file was not persisted")
            row = persisted
        # 一旦正式 export_files 行确定（包括并发冲突复用既有行），立即把
        # `report_files` 的 hash/size 回填。这样“版本-文件追溯表”就能和实体文件
        # 校验值保持一致，形成 PRD 12.9 期望的闭环。
        backfill_report_file_materialization(
            connection,
            artifact_id=str(artifact_row["id"]),
            export_format=str(row["export_format"]),
            file_path=str(row["storage_key"]),
            file_hash=str(row["checksum"]) if row["checksum"] is not None else None,
            file_size=int(row["size_bytes"]) if row["size_bytes"] is not None else None,
        )
    try:
        _raise_if_timed_out("persist_result", deadline_at)
        _mark_item_succeeded(job.job_id, "persist_result")
    except Exception:
        if str(row["job_id"]) == job.job_id:
            _delete_export_files_for_job(job.job_id)
        raise
    return row


def _get_next_queued_job(job_id: str | None) -> ExportPrepareJobRecord | None:
    with get_engine().begin() as connection:
        statement = select(jobs).where(
            jobs.c.job_type == EXPORT_PREPARE_JOB_TYPE,
            jobs.c.task_state == TaskState.QUEUED.value,
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)
        row = connection.execute(statement.order_by(jobs.c.created_at.asc())).mappings().first()
    return _row_to_job_record(row) if row is not None else None


def _claim_job_running(job_id: str, *, now: datetime) -> ExportPrepareJobRecord | None:
    deadline_at = now + timedelta(seconds=EXPORT_PREPARE_TIMEOUT_SECONDS)
    with get_engine().begin() as connection:
        try:
            item_map = _load_job_item_map(connection, job_id)
        except ValueError:
            _fail_job_without_complete_items(
                connection,
                job_id=job_id,
                now=now,
                reason="export_job_items_incomplete",
            )
            return None
        result = connection.execute(
            update(jobs)
            .where(
                jobs.c.id == job_id,
                jobs.c.job_type == EXPORT_PREPARE_JOB_TYPE,
                jobs.c.task_state == TaskState.QUEUED.value,
            )
            .values(
                task_state=TaskState.RUNNING.value,
                verification_status=VerificationStatus.PENDING.value,
                latest_message="export prepare running",
                failure_reason=None,
                timeout_reason=None,
                started_at=now,
                deadline_at=deadline_at,
                current_job_item_id=item_map["prepare_input"]["id"],
                updated_at=now,
            )
        )
        if result.rowcount != 1:
            return None
        return _row_to_job_record(_load_export_job(connection, job_id=job_id))


def _finalize_succeeded(
    *,
    job: ExportPrepareJobRecord,
    export_file: ReportExportFileContract,
    summary: str,
    deadline_at: datetime,
) -> ExportPrepareJobRecord:
    _raise_if_timed_out("publish_notification", deadline_at)
    now = _utc_now()
    with get_engine().begin() as connection:
        item_map = _load_job_item_map(connection, job.job_id)
        _mark_item_running_in_connection(connection, item_map["publish_notification"], now=now)
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.SUCCEEDED.value,
                verification_status=VerificationStatus.PASS.value,
                latest_message=summary,
                failure_reason=None,
                timeout_reason=None,
                current_job_item_id=item_map["publish_notification"]["id"],
                finished_at=now,
                updated_at=now,
            )
        )
        refreshed = _load_export_job(connection, job_id=job.job_id)
        _insert_notification(
            connection,
            job_row=refreshed,
            event_type="completed",
            task_state=TaskState.SUCCEEDED,
            summary=summary,
            deeplink_url=export_file.download_url or f"/reports/{job.business_ref_id}/export",
        )
        _raise_if_timed_out("publish_notification", deadline_at)
        _mark_item_succeeded_in_connection(connection, item_map["publish_notification"], now=now)
        return _row_to_job_record(_load_export_job(connection, job_id=job.job_id))


def _finalize_failed(
    *,
    job: ExportPrepareJobRecord,
    reason_code: str,
    summary: str,
    timeout_reason: str | None,
    deadline_at: datetime | None,
) -> ExportPrepareJobRecord:
    if deadline_at is not None:
        _raise_if_timed_out("publish_notification", deadline_at)
    now = _utc_now()
    with get_engine().begin() as connection:
        item_map = _load_job_item_map(connection, job.job_id)
        _mark_unfinished_items_failed(
            connection,
            item_map=item_map,
            reason_code=reason_code,
            now=now,
        )
        _mark_item_running_in_connection(connection, item_map["publish_notification"], now=now)
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job.job_id)
            .values(
                task_state=TaskState.FAILED.value,
                verification_status=VerificationStatus.FAIL.value,
                latest_message=summary,
                failure_reason=reason_code,
                timeout_reason=timeout_reason,
                current_job_item_id=item_map["publish_notification"]["id"],
                finished_at=now,
                updated_at=now,
            )
        )
        refreshed = _load_export_job(connection, job_id=job.job_id)
        _insert_notification(
            connection,
            job_row=refreshed,
            event_type="failed",
            task_state=TaskState.FAILED,
            summary=summary,
            deeplink_url=f"/reports/{job.business_ref_id}/export",
        )
        if deadline_at is not None:
            _raise_if_timed_out("publish_notification", deadline_at)
        _mark_item_succeeded_in_connection(connection, item_map["publish_notification"], now=now)
        return _row_to_job_record(_load_export_job(connection, job_id=job.job_id))


def _record_checker_result(job_id: str, checker_result: ExportCheckerResult) -> None:
    with get_engine().begin() as connection:
        record_current_version_job_check_result(
            connection,
            job_id=job_id,
            checker_name=EXPORT_CHECKER_NAME,
            status=checker_result.status,
            reason_codes=checker_result.reason_codes,
            summary=checker_result.summary,
            details=checker_result.details,
            rule_version=EXPORT_CHECKER_RULE_VERSION,
            checked_at=_utc_now(),
        )


def _delete_export_files_for_job(job_id: str) -> None:
    with get_engine().begin() as connection:
        # publish_notification 已经超时的 job 不能留下可被 fast path
        # 当作正式交付的 `export_files`。只按当前 job_id 删除本 worker 刚登记的
        # 派生结果，避免误删并发 winner 或历史可交付文件。
        connection.execute(delete(export_files).where(export_files.c.job_id == job_id))


def _mark_item_running(job_id: str, item_key: str) -> None:
    now = _utc_now()
    with get_engine().begin() as connection:
        item_map = _load_job_item_map(connection, job_id)
        item = item_map[item_key]
        _mark_item_running_in_connection(connection, item, now=now)
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id, jobs.c.task_state == TaskState.RUNNING.value)
            .values(current_job_item_id=item["id"], updated_at=now)
        )


def _mark_item_succeeded(job_id: str, item_key: str) -> None:
    now = _utc_now()
    with get_engine().begin() as connection:
        item = _load_job_item_map(connection, job_id)[item_key]
        _mark_item_succeeded_in_connection(connection, item, now=now)


def _mark_item_running_in_connection(
    connection: Connection,
    item: RowMapping,
    *,
    now: datetime,
) -> None:
    connection.execute(
        update(job_items)
        .where(job_items.c.id == item["id"])
        .values(
            task_state=TaskState.RUNNING.value,
            started_at=now,
            attempt_count=job_items.c.attempt_count + 1,
            lease_owner=str(item["job_id"]),
            heartbeat_at=now,
            last_error=None,
            updated_at=now,
        )
    )


def _mark_item_succeeded_in_connection(
    connection: Connection,
    item: RowMapping,
    *,
    now: datetime,
) -> None:
    connection.execute(
        update(job_items)
        .where(job_items.c.id == item["id"])
        .values(
            task_state=TaskState.SUCCEEDED.value,
            finished_at=now,
            updated_at=now,
        )
    )


def _mark_unfinished_items_failed(
    connection: Connection,
    *,
    item_map: dict[str, RowMapping],
    reason_code: str,
    now: datetime,
) -> None:
    for item_key, item in item_map.items():
        if item_key == "publish_notification" or str(item["task_state"]) in {
            TaskState.SUCCEEDED.value,
            TaskState.FAILED.value,
        }:
            continue
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item["id"])
            .values(
                task_state=TaskState.FAILED.value,
                last_error=reason_code,
                finished_at=now,
                updated_at=now,
            )
        )


def _insert_notification(
    connection: Connection,
    *,
    job_row: RowMapping,
    event_type: str,
    task_state: TaskState,
    summary: str,
    deeplink_url: str,
) -> None:
    # 终态消息统一走 task_notification_store，复用 message_version 与
    # dedupe_key 规则；worker 不直接写 notifications，避免并发恢复时生成重复消息。
    insert_task_notification(
        connection,
        job_id=str(job_row["id"]),
        company_id=str(job_row["company_id"]),
        recipient_id=str(job_row["initiator_id"]),
        channel=str(job_row["source_channel"]),
        event_type=event_type,
        job_type=EXPORT_PREPARE_JOB_TYPE,
        task_state=task_state.value,
        object_type=str(job_row["business_ref_type"]),
        object_id=str(job_row["business_ref_id"]),
        summary=summary,
        required_actor_role=None,
        next_action="download" if event_type == "completed" else "retry",
        deeplink_url=deeplink_url,
        deadline_at=None,
        on_conflict="return_existing",
    )


def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, RowMapping]:
    rows = (
        connection.execute(select(job_items).where(job_items.c.job_id == job_id))
        .mappings()
        .all()
    )
    item_map = {str(row["item_key"]): row for row in rows}
    missing = [item_key for item_key in EXPORT_PREPARE_TASK_ITEM_KEYS if item_key not in item_map]
    if missing:
        raise ValueError(f"export_prepare task items missing: {', '.join(missing)}")
    actual_order = [int(item_map[item_key]["seq_no"]) for item_key in EXPORT_PREPARE_TASK_ITEM_KEYS]
    if actual_order != list(range(1, len(EXPORT_PREPARE_TASK_ITEM_KEYS) + 1)):
        raise ValueError("export_prepare task items sequence invalid")
    return item_map


def _fail_job_without_complete_items(
    connection: Connection,
    *,
    job_id: str,
    now: datetime,
    reason: str,
) -> RowMapping:
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.FAILED.value,
            verification_status=VerificationStatus.FAIL.value,
            latest_message=reason,
            failure_reason=reason,
            timeout_reason=None,
            finished_at=now,
            updated_at=now,
        )
    )
    return _load_export_job(connection, job_id=job_id)


def _load_export_job(connection: Connection, *, job_id: str) -> RowMapping:
    row = (
        connection.execute(
            select(jobs).where(
                jobs.c.id == job_id,
                jobs.c.job_type == EXPORT_PREPARE_JOB_TYPE,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError(f"export_prepare job not found: {job_id}")
    return row


def _row_to_job_record(row: RowMapping) -> ExportPrepareJobRecord:
    return ExportPrepareJobRecord(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        source_channel=str(row["source_channel"]),
        initiator_id=str(row["initiator_id"]),
        business_ref_type=str(row["business_ref_type"]),
        business_ref_id=str(row["business_ref_id"]),
        task_state=str(row["task_state"]),
        verification_status=str(row["verification_status"]),
        dedupe_key=str(row["dedupe_key"]),
        job_version=int(row["job_version"]),
        latest_message=str(row["latest_message"]) if row["latest_message"] is not None else None,
        failure_reason=str(row["failure_reason"]) if row["failure_reason"] is not None else None,
        timeout_reason=str(row["timeout_reason"]) if row["timeout_reason"] is not None else None,
    )


def _execution_result(
    job: ExportPrepareJobRecord,
    reason_code: str | None,
    summary: str,
) -> ExportPrepareExecutionResult:
    return {
        "job_id": job.job_id,
        "task_state": job.task_state,
        "verification_status": job.verification_status,
        "reason_code": reason_code,
        "summary": summary,
    }


def _raise_if_timed_out(item_key: str, deadline_at: datetime) -> None:
    observed_at = _utc_now()
    if observed_at > deadline_at:
        raise _ExportPrepareTimeout(item_key=item_key, observed_at=observed_at)


def _default_render_export_content(artifact_row: RowMapping, export_format: str) -> bytes:
    return default_render_export_content(artifact_row=artifact_row, export_format=export_format)


def _log_task_telemetry(
    *,
    job: ExportPrepareJobRecord,
    checker_result: ExportCheckerResult | None,
    export_file: ReportExportFileContract | None,
    runtime_failed: bool,
) -> None:
    occurred_at = _utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")
    events = [
        _telemetry_event(
            event_type="task.state_changed",
            occurred_at=occurred_at,
            job=job,
            task_state=TaskState.RUNNING.value,
            verification_status=VerificationStatus.PENDING.value,
            extra={
                "previous_task_state": TaskState.QUEUED.value,
                "next_task_state": TaskState.RUNNING.value,
            },
        )
    ]
    if checker_result is not None:
        events.append(
            _telemetry_event(
                event_type="verification.completed",
                occurred_at=occurred_at,
                job=job,
                task_state=job.task_state,
                verification_status=checker_result.status,
                extra={"reason_codes": list(checker_result.reason_codes)},
            )
        )
    if export_file is not None:
        events.append(
            _telemetry_event(
                event_type="business.result_persisted",
                occurred_at=occurred_at,
                job=job,
                task_state=TaskState.SUCCEEDED.value,
                verification_status=VerificationStatus.PASS.value,
                extra={
                    "result_ref_type": EXPORT_FILE_RESULT_REF_TYPE,
                    "result_ref_id": export_file.export_id,
                    "export_format": export_file.export_format,
                    "download_url": export_file.download_url,
                    "checksum": export_file.checksum,
                    "size_bytes": export_file.size_bytes,
                },
            )
        )
    events.append(
        _telemetry_event(
            event_type="task.state_changed",
            occurred_at=occurred_at,
            job=job,
            task_state=job.task_state,
            verification_status=job.verification_status,
            extra={
                "previous_task_state": TaskState.RUNNING.value,
                "next_task_state": job.task_state,
                "runtime_failed": runtime_failed,
            },
        )
    )
    for event in events:
        logger.info(EXPORT_PREPARE_TELEMETRY_MESSAGE_TEMPLATE, event)


def _telemetry_event(
    *,
    event_type: str,
    occurred_at: str,
    job: ExportPrepareJobRecord,
    task_state: str,
    verification_status: str,
    extra: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "event_type": event_type,
        "occurred_at": occurred_at,
        "module": "reporting",
        "company_ref": job.company_id,
        "role": "finance",
        "channel": job.source_channel,
        "job_id": job.job_id,
        "job_type": EXPORT_PREPARE_JOB_TYPE,
        "business_ref_type": EXPORT_BUSINESS_REF_TYPE,
        "business_ref_id": job.business_ref_id,
        "task_state": task_state,
        "verification_status": verification_status,
        "tool_name": EXPORT_PREPARE_TOOL_NAME,
        **(extra or {}),
    }


def _utc_now() -> datetime:
    return datetime.now(UTC)
