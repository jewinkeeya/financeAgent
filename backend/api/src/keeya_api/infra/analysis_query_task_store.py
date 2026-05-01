from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_domain import RequestSource, SourceChannel, TaskState, VerificationStatus
from migrations.schema import (  # type: ignore[import-untyped]
    audit_logs,
    bank_accounts,
    classifications,
    job_items,
    jobs,
    report_artifacts,
    transactions,
)  # type: ignore[import-untyped]

ANALYSIS_QUERY_JOB_TYPE = "analysis_query"
ANALYSIS_QUERY_BUSINESS_REF_TYPE = "analysis_query"
ANALYSIS_QUERY_CHECKER_NAME = "analysis_query_checker"
ANALYSIS_QUERY_CHECKER_RULE_VERSION = "analysis_query_checker_v1"
ANALYSIS_QUERY_TIMEOUT_SECONDS = 30
ANALYSIS_QUERY_PAYLOAD_SCHEMA_VERSION = "analysis_query_task_payload_v1"
ANALYSIS_QUERY_DATASET_VERSION_PREFIX = "analysis_dataset_v1:"
ANALYSIS_QUERY_TASK_ITEM_KEYS: tuple[str, ...] = (
    "prepare_input",
    "execute_query",
    "run_checker",
    "publish_notification",
)
ANALYSIS_QUERY_MAX_QUESTION_LENGTH = 1000
ANALYSIS_QUERY_MAX_SQL_DRAFT_LENGTH = 4000
_TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.EXPIRED,
    }
)
_REQUEST_SOURCE_BY_SOURCE_CHANNEL = {
    SourceChannel.DESKTOP: RequestSource.PAGE_ACTION,
    SourceChannel.TEAM_BOT: RequestSource.BOT_CARD,
    SourceChannel.SHARE: RequestSource.WEBHOOK,
    SourceChannel.SYSTEM: RequestSource.SCHEDULER,
}


class AnalysisQueryPayloadError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AnalysisQueryTaskSubmission:
    job_id: str
    task_state: TaskState
    is_new: bool
    dataset_version: str


@dataclass(frozen=True, slots=True)
class AnalysisQueryTaskReplayPayload:
    question: str
    sql_draft: str | None
    visualization: str
    period_from: str | None
    period_to: str | None
    normalized_question_hash: str
    dataset_version: str


@dataclass(frozen=True, slots=True)
class AnalysisQueryTaskJobRecord:
    job_id: str
    company_id: str
    job_type: str
    source_channel: SourceChannel
    initiator_id: str
    business_ref_type: str
    business_ref_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    dedupe_key: str
    job_version: int
    latest_message: str | None
    failure_reason: str | None
    timeout_reason: str | None
    current_job_item_id: str | None
    started_at: datetime | None
    deadline_at: datetime | None


@dataclass(frozen=True, slots=True)
class AnalysisQueryTaskRunningClaim:
    acquired: bool
    job: AnalysisQueryTaskJobRecord | None


@dataclass(frozen=True, slots=True)
class AnalysisQueryCheckerResult:
    status: VerificationStatus
    reason_code: str | None
    reason_codes: tuple[str, ...]
    summary: str
    details: dict[str, object]


def create_analysis_query_task_submission(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    question: str,
    normalized_question_hash: str,
    sql_draft: str | None,
    visualization: str,
    period_from: str | None,
    period_to: str | None,
    accepted_message: str,
) -> AnalysisQueryTaskSubmission:
    try:
        return _create_analysis_query_task_submission_once(
            company_id=company_id,
            initiator_id=initiator_id,
            source_channel=source_channel,
            question=question,
            normalized_question_hash=normalized_question_hash,
            sql_draft=sql_draft,
            visualization=visualization,
            period_from=period_from,
            period_to=period_to,
            accepted_message=accepted_message,
        )
    except IntegrityError:
        # 并发提交同一问题时，唯一约束会让其中一个事务胜出。
        # 冲突后只重读同一 company/dedupe 的 winner，不能补写第二组 job_items，
        # 否则 worker 会把一次查询动作执行两遍。
        with get_engine().begin() as connection:
            dataset_version = compute_analysis_query_dataset_version(
                connection,
                company_id=company_id,
            )
            dedupe_key = build_analysis_query_dedupe_key(
                company_id=company_id,
                normalized_question_hash=normalized_question_hash,
                dataset_version=dataset_version,
            )
            existing = _load_job_by_dedupe(
                connection,
                company_id=company_id,
                dedupe_key=dedupe_key,
            )
            if existing is None:
                raise
            return AnalysisQueryTaskSubmission(
                job_id=str(existing["id"]),
                task_state=TaskState(str(existing["task_state"])),
                is_new=False,
                dataset_version=dataset_version,
            )


def get_analysis_query_task_job(job_id: str) -> AnalysisQueryTaskJobRecord:
    with get_engine().begin() as connection:
        return _row_to_job_record(_load_analysis_query_job(connection, job_id=job_id))


def get_next_queued_analysis_query_task_job(
    job_id: str | None = None,
) -> AnalysisQueryTaskJobRecord | None:
    with get_engine().begin() as connection:
        statement = select(jobs).where(
            jobs.c.job_type == ANALYSIS_QUERY_JOB_TYPE,
            jobs.c.task_state == TaskState.QUEUED.value,
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)
        row = connection.execute(statement.order_by(jobs.c.created_at.asc())).mappings().first()
        return _row_to_job_record(row) if row is not None else None


def mark_analysis_query_task_running(
    job_id: str,
    *,
    now: datetime | None = None,
) -> AnalysisQueryTaskRunningClaim:
    observed_at = now or _utc_now()
    deadline_at = observed_at + timedelta(seconds=ANALYSIS_QUERY_TIMEOUT_SECONDS)
    with get_engine().begin() as connection:
        # queued -> running 必须由数据库条件更新抢占，避免两个 worker
        # 同时执行同一个 NL2SQL 查询。抢占失败只返回当前状态，不调用执行服务。
        update_result = connection.execute(
            update(jobs)
            .where(
                jobs.c.id == job_id,
                jobs.c.job_type == ANALYSIS_QUERY_JOB_TYPE,
                jobs.c.task_state == TaskState.QUEUED.value,
            )
            .values(
                task_state=TaskState.RUNNING.value,
                latest_message="analysis query running",
                attempt_count=jobs.c.attempt_count + 1,
                failure_reason=None,
                timeout_reason=None,
                started_at=func.coalesce(jobs.c.started_at, observed_at),
                deadline_at=deadline_at,
                updated_at=observed_at,
            )
        )
        if update_result.rowcount != 1:
            row = (
                connection.execute(
                    select(jobs).where(
                        jobs.c.id == job_id,
                        jobs.c.job_type == ANALYSIS_QUERY_JOB_TYPE,
                    )
                )
                .mappings()
                .one_or_none()
            )
            return AnalysisQueryTaskRunningClaim(
                acquired=False,
                job=_row_to_job_record(row) if row is not None else None,
            )
        item_map = _load_job_item_map(connection, job_id)
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["prepare_input"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, observed_at),
                finished_at=observed_at,
                updated_at=observed_at,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["execute_query"]["id"])
            .values(
                task_state=TaskState.RUNNING.value,
                started_at=func.coalesce(job_items.c.started_at, observed_at),
                attempt_count=job_items.c.attempt_count + 1,
                lease_owner=job_id,
                lease_expires_at=deadline_at,
                heartbeat_at=observed_at,
                last_error=None,
                updated_at=observed_at,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                current_job_item_id=item_map["execute_query"]["id"],
                updated_at=observed_at,
            )
        )
        return AnalysisQueryTaskRunningClaim(
            acquired=True,
            job=_row_to_job_record(_load_analysis_query_job(connection, job_id=job_id)),
        )


def mark_analysis_query_task_succeeded(
    job_id: str,
    *,
    checker_result: AnalysisQueryCheckerResult,
    now: datetime | None = None,
) -> AnalysisQueryTaskJobRecord:
    observed_at = now or _utc_now()
    verification_status = VerificationStatus(checker_result.status)
    notification_event_type = (
        "completed" if verification_status is VerificationStatus.PASS else "failed"
    )
    audit_action = (
        "job.succeeded"
        if verification_status is VerificationStatus.PASS
        else "job.succeeded_checker_failed"
    )
    with get_engine().begin() as connection:
        current_job = _load_analysis_query_job(connection, job_id=job_id)
        if TaskState(str(current_job["task_state"])) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)
        item_map = _load_job_item_map(connection, job_id)
        _mark_all_items_succeeded(connection, item_map=item_map, now=observed_at)
        # Checker FAIL 表示查询链路已经完成但结果不可交付，因此主任务
        # 仍写 `succeeded`，可信边界只由 `verification_status=FAIL` 表达。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.SUCCEEDED.value,
                verification_status=verification_status.value,
                current_job_item_id=item_map["publish_notification"]["id"],
                latest_message=checker_result.summary,
                failure_reason=None,
                timeout_reason=None,
                finished_at=observed_at,
                updated_at=observed_at,
            )
        )
        record_current_version_job_check_result(
            connection,
            job_id=job_id,
            checker_name=ANALYSIS_QUERY_CHECKER_NAME,
            status=verification_status.value,
            reason_codes=checker_result.reason_codes,
            summary=checker_result.summary,
            details=checker_result.details,
            rule_version=ANALYSIS_QUERY_CHECKER_RULE_VERSION,
            checked_at=observed_at,
        )
        refreshed = _load_analysis_query_job(connection, job_id=job_id)
        _insert_notification(
            connection,
            job_row=refreshed,
            event_type=notification_event_type,
            task_state=TaskState.SUCCEEDED,
            summary=checker_result.summary,
        )
        _insert_audit_log(
            connection,
            job_row=refreshed,
            action=audit_action,
            reason=checker_result.reason_code,
            created_at=observed_at,
        )
        return _row_to_job_record(refreshed)


def mark_analysis_query_task_failed(
    job_id: str,
    *,
    summary_message: str,
    failure_reason: str,
    timeout_reason: str | None = None,
    now: datetime | None = None,
) -> AnalysisQueryTaskJobRecord:
    observed_at = now or _utc_now()
    with get_engine().begin() as connection:
        current_job = _load_analysis_query_job(connection, job_id=job_id)
        if TaskState(str(current_job["task_state"])) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)
        item_map = _load_job_item_map(connection, job_id)
        _mark_unfinished_items_failed(
            connection,
            item_map=item_map,
            failure_reason=failure_reason,
            now=observed_at,
        )
        # payload/auth/runtime/timeout 没有完成确定性 Checker，因此不得写
        # `job_check_results`。这里用 failed 终态表达执行链路失败，而不是业务不可信。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.FAILED.value,
                verification_status=VerificationStatus.FAIL.value,
                latest_message=summary_message,
                failure_reason=failure_reason,
                timeout_reason=timeout_reason,
                finished_at=observed_at,
                updated_at=observed_at,
            )
        )
        refreshed = _load_analysis_query_job(connection, job_id=job_id)
        _insert_notification(
            connection,
            job_row=refreshed,
            event_type="failed",
            task_state=TaskState.FAILED,
            summary=summary_message,
        )
        _insert_audit_log(
            connection,
            job_row=refreshed,
            action="job.failed",
            reason=failure_reason,
            created_at=observed_at,
        )
        return _row_to_job_record(refreshed)


def load_analysis_query_replay_payload(
    job: AnalysisQueryTaskJobRecord,
) -> AnalysisQueryTaskReplayPayload:
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(audit_logs.c.reason).where(
                    audit_logs.c.job_id == job.job_id,
                    audit_logs.c.action == "job.created",
                    audit_logs.c.object_type == "job",
                )
            )
            .scalars()
            .all()
        )
    if len(rows) != 1:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    payload = _parse_replay_payload(rows[0])
    try:
        expected_dedupe_key = build_analysis_query_dedupe_key(
            company_id=job.company_id,
            normalized_question_hash=payload.normalized_question_hash,
            dataset_version=payload.dataset_version,
        )
    except ValueError as exc:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid") from exc
    if expected_dedupe_key != job.dedupe_key:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    return payload


def compute_analysis_query_dataset_version(
    connection: Connection,
    *,
    company_id: str,
) -> str:
    # dataset_version 只读取每张分析相关表的数量和最新版本元数据。
    # 它不是业务结果真相，只是 PRD 要求“同一数据快照”幂等的轻量指纹。
    payload = {
        "transactions": _count_and_max_updated_at(connection, transactions, company_id),
        "classifications": _count_and_max_updated_at(connection, classifications, company_id),
        "bank_accounts": _count_and_max_updated_at(connection, bank_accounts, company_id),
        "report_artifacts": _report_artifact_fingerprint(connection, company_id),
    }
    digest = sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    return f"{ANALYSIS_QUERY_DATASET_VERSION_PREFIX}{digest}"


def build_analysis_query_dedupe_key(
    *,
    company_id: str,
    normalized_question_hash: str,
    dataset_version: str,
) -> str:
    q_hash = _extract_hash_hex(normalized_question_hash, prefix="sha256:")
    dataset_hash = _extract_hash_hex(dataset_version, prefix=ANALYSIS_QUERY_DATASET_VERSION_PREFIX)
    dedupe_key = (
        f"aq:v1:c:{_len_prefixed_value(company_id)}:"
        f"jt:{ANALYSIS_QUERY_JOB_TYPE}:q:{q_hash}:dv:{dataset_hash}"
    )
    if len(dedupe_key) > 255:
        raise ValueError("analysis query dedupe key exceeds 255 characters")
    return dedupe_key


def _create_analysis_query_task_submission_once(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    question: str,
    normalized_question_hash: str,
    sql_draft: str | None,
    visualization: str,
    period_from: str | None,
    period_to: str | None,
    accepted_message: str,
) -> AnalysisQueryTaskSubmission:
    question_for_payload = _normalize_payload_question(question)
    sql_draft_for_payload = _normalize_payload_sql_draft(sql_draft)
    now = _utc_now()
    with get_engine().begin() as connection:
        dataset_version = compute_analysis_query_dataset_version(
            connection,
            company_id=company_id,
        )
        dedupe_key = build_analysis_query_dedupe_key(
            company_id=company_id,
            normalized_question_hash=normalized_question_hash,
            dataset_version=dataset_version,
        )
        existing = _load_job_by_dedupe(
            connection,
            company_id=company_id,
            dedupe_key=dedupe_key,
        )
        if existing is not None:
            return AnalysisQueryTaskSubmission(
                job_id=str(existing["id"]),
                task_state=TaskState(str(existing["task_state"])),
                is_new=False,
                dataset_version=dataset_version,
            )
        job_id = str(uuid4())
        item_ids = {item_key: str(uuid4()) for item_key in ANALYSIS_QUERY_TASK_ITEM_KEYS}
        payload = AnalysisQueryTaskReplayPayload(
            question=question_for_payload,
            sql_draft=sql_draft_for_payload,
            visualization=visualization,
            period_from=period_from,
            period_to=period_to,
            normalized_question_hash=normalized_question_hash,
            dataset_version=dataset_version,
        )
        with connection.begin_nested():
            connection.execute(
                jobs.insert().values(
                    id=job_id,
                    company_id=company_id,
                    job_type=ANALYSIS_QUERY_JOB_TYPE,
                    source_channel=source_channel.value,
                    initiator_id=initiator_id,
                    business_ref_type=ANALYSIS_QUERY_BUSINESS_REF_TYPE,
                    business_ref_id=_build_business_ref_id(normalized_question_hash),
                    task_state=TaskState.QUEUED.value,
                    verification_status=VerificationStatus.PENDING.value,
                    dedupe_key=dedupe_key,
                    latest_message=accepted_message,
                    job_version=1,
                    current_job_item_id=item_ids["prepare_input"],
                    max_attempts=1,
                    retryable=False,
                    created_at=now,
                    updated_at=now,
                )
            )
            _insert_task_items(connection, job_id=job_id, item_ids=item_ids, now=now)
            job_row = _load_analysis_query_job(connection, job_id=job_id)
            _insert_notification(
                connection,
                job_row=job_row,
                event_type="accepted",
                task_state=TaskState.QUEUED,
                summary=accepted_message,
            )
            _insert_audit_log(
                connection,
                job_row=job_row,
                action="job.created",
                reason=_payload_to_json(payload),
                created_at=now,
            )
        return AnalysisQueryTaskSubmission(
            job_id=job_id,
            task_state=TaskState.QUEUED,
            is_new=True,
            dataset_version=dataset_version,
        )


def _insert_task_items(
    connection: Connection,
    *,
    job_id: str,
    item_ids: dict[str, str],
    now: datetime,
) -> None:
    connection.execute(
        job_items.insert(),
        [
            {
                "id": item_ids[item_key],
                "job_id": job_id,
                "item_key": item_key,
                "seq_no": index,
                "task_state": TaskState.QUEUED.value if index == 1 else TaskState.PENDING.value,
                "job_version": 1,
                "max_attempts": 1,
                "retryable": False,
                "created_at": now,
                "updated_at": now,
            }
            for index, item_key in enumerate(ANALYSIS_QUERY_TASK_ITEM_KEYS, start=1)
        ],
    )


def _load_job_by_dedupe(
    connection: Connection,
    *,
    company_id: str,
    dedupe_key: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == ANALYSIS_QUERY_JOB_TYPE,
                jobs.c.dedupe_key == dedupe_key,
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_analysis_query_job(connection: Connection, *, job_id: str) -> RowMapping:
    row = (
        connection.execute(
            select(jobs).where(
                jobs.c.id == job_id,
                jobs.c.job_type == ANALYSIS_QUERY_JOB_TYPE,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError(f"analysis_query task not found for job_id={job_id}")
    return row


def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, RowMapping]:
    rows = (
        connection.execute(select(job_items).where(job_items.c.job_id == job_id))
        .mappings()
        .all()
    )
    item_map = {str(row["item_key"]): row for row in rows}
    missing = [
        item_key for item_key in ANALYSIS_QUERY_TASK_ITEM_KEYS if item_key not in item_map
    ]
    if missing:
        raise ValueError(f"analysis_query task items missing: {', '.join(missing)}")
    return item_map


def _mark_all_items_succeeded(
    connection: Connection,
    *,
    item_map: dict[str, RowMapping],
    now: datetime,
) -> None:
    for item_key in ANALYSIS_QUERY_TASK_ITEM_KEYS:
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map[item_key]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=func.coalesce(job_items.c.finished_at, now),
                updated_at=now,
            )
        )


def _mark_unfinished_items_failed(
    connection: Connection,
    *,
    item_map: dict[str, RowMapping],
    failure_reason: str,
    now: datetime,
) -> None:
    for item_key in ANALYSIS_QUERY_TASK_ITEM_KEYS:
        item = item_map[item_key]
        if TaskState(str(item["task_state"])) is TaskState.SUCCEEDED:
            continue
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item["id"])
            .values(
                task_state=TaskState.FAILED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                last_error=failure_reason,
                updated_at=now,
            )
        )


def _row_to_job_record(row: RowMapping) -> AnalysisQueryTaskJobRecord:
    return AnalysisQueryTaskJobRecord(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        job_type=str(row["job_type"]),
        source_channel=SourceChannel(str(row["source_channel"])),
        initiator_id=str(row["initiator_id"]),
        business_ref_type=str(row["business_ref_type"]),
        business_ref_id=str(row["business_ref_id"]),
        task_state=TaskState(str(row["task_state"])),
        verification_status=VerificationStatus(str(row["verification_status"])),
        dedupe_key=str(row["dedupe_key"]),
        job_version=int(row["job_version"]),
        latest_message=str(row["latest_message"]) if row["latest_message"] is not None else None,
        failure_reason=str(row["failure_reason"]) if row["failure_reason"] is not None else None,
        timeout_reason=str(row["timeout_reason"]) if row["timeout_reason"] is not None else None,
        current_job_item_id=(
            str(row["current_job_item_id"]) if row["current_job_item_id"] is not None else None
        ),
        started_at=row["started_at"] if isinstance(row["started_at"], datetime) else None,
        deadline_at=row["deadline_at"] if isinstance(row["deadline_at"], datetime) else None,
    )


def _insert_notification(
    connection: Connection,
    *,
    job_row: RowMapping,
    event_type: str,
    task_state: TaskState,
    summary: str,
) -> None:
    insert_task_notification(
        connection,
        job_id=str(job_row["id"]),
        company_id=str(job_row["company_id"]),
        recipient_id=str(job_row["initiator_id"]),
        channel=str(job_row["source_channel"]),
        event_type=event_type,
        job_type=ANALYSIS_QUERY_JOB_TYPE,
        task_state=task_state.value,
        object_type=str(job_row["business_ref_type"]),
        object_id=str(job_row["business_ref_id"]),
        summary=summary,
        required_actor_role=None,
        next_action=None,
        deeplink_url=f"/tasks/{job_row['id']}",
        deadline_at=None,
    )


def _insert_audit_log(
    connection: Connection,
    *,
    job_row: RowMapping,
    action: str,
    reason: str | None,
    created_at: datetime,
) -> None:
    source_channel = SourceChannel(str(job_row["source_channel"]))
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            company_id=str(job_row["company_id"]),
            actor_id=str(job_row["initiator_id"]),
            actor_role=None,
            action=action,
            object_type="job",
            object_id=str(job_row["id"]),
            request_source=_REQUEST_SOURCE_BY_SOURCE_CHANNEL[source_channel].value,
            job_id=str(job_row["id"]),
            reason=reason,
            created_at=created_at,
        )
    )


def _payload_to_json(payload: AnalysisQueryTaskReplayPayload) -> str:
    return json.dumps(
        {
            "schema_version": ANALYSIS_QUERY_PAYLOAD_SCHEMA_VERSION,
            "question": payload.question,
            "sql_draft": payload.sql_draft,
            "visualization": payload.visualization,
            "period_from": payload.period_from,
            "period_to": payload.period_to,
            "normalized_question_hash": payload.normalized_question_hash,
            "dataset_version": payload.dataset_version,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse_replay_payload(raw_payload: object) -> AnalysisQueryTaskReplayPayload:
    try:
        parsed = json.loads(str(raw_payload))
    except json.JSONDecodeError as exc:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid") from exc
    if not isinstance(parsed, dict):
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    if parsed.get("schema_version") != ANALYSIS_QUERY_PAYLOAD_SCHEMA_VERSION:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    try:
        question = _normalize_payload_question(_required_str(parsed, "question"))
        sql_draft = _normalize_payload_sql_draft(_optional_str(parsed, "sql_draft"))
    except ValueError as exc:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid") from exc
    visualization = _required_str(parsed, "visualization")
    normalized_question_hash = _required_str(parsed, "normalized_question_hash")
    dataset_version = _required_str(parsed, "dataset_version")
    if _hash_normalized_question(question) != normalized_question_hash:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    return AnalysisQueryTaskReplayPayload(
        question=question,
        sql_draft=sql_draft,
        visualization=visualization,
        period_from=_optional_str(parsed, "period_from"),
        period_to=_optional_str(parsed, "period_to"),
        normalized_question_hash=normalized_question_hash,
        dataset_version=dataset_version,
    )


def _required_str(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    return value


def _optional_str(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise AnalysisQueryPayloadError("analysis_query_payload_invalid")
    return value


def _count_and_max_updated_at(
    connection: Connection,
    table: Any,
    company_id: str,
) -> dict[str, object]:
    row = (
        connection.execute(
            select(func.count(table.c.id), func.max(table.c.updated_at)).where(
                table.c.company_id == company_id
            )
        )
        .tuples()
        .one()
    )
    return {"count": int(row[0]), "max_updated_at": _jsonable(row[1])}


def _report_artifact_fingerprint(
    connection: Connection,
    company_id: str,
) -> dict[str, object]:
    row = (
        connection.execute(
            select(
                func.count(report_artifacts.c.id),
                func.max(report_artifacts.c.generated_at),
                func.max(report_artifacts.c.source_version),
            ).where(report_artifacts.c.company_id == company_id)
        )
        .tuples()
        .one()
    )
    return {
        "count": int(row[0]),
        "max_generated_at": _jsonable(row[1]),
        "max_source_version": row[2],
    }


def _normalize_payload_question(question: str) -> str:
    normalized = question.strip()
    if not normalized:
        raise ValueError("analysis query question is required")
    if len(normalized) > ANALYSIS_QUERY_MAX_QUESTION_LENGTH:
        raise ValueError("analysis query question exceeds 1000 characters")
    return normalized


def _normalize_payload_sql_draft(sql_draft: str | None) -> str | None:
    if sql_draft is None:
        return None
    normalized = sql_draft.strip()
    if not normalized:
        return None
    if len(normalized) > ANALYSIS_QUERY_MAX_SQL_DRAFT_LENGTH:
        raise ValueError("analysis query sql_draft exceeds 4000 characters")
    return normalized


def _hash_normalized_question(question: str) -> str:
    normalized_question = " ".join(question.strip().split()).casefold()
    return f"sha256:{sha256(normalized_question.encode('utf-8')).hexdigest()}"


def _build_business_ref_id(normalized_question_hash: str) -> str:
    q_hash = _extract_hash_hex(normalized_question_hash, prefix="sha256:")
    return f"analysis_query:{q_hash[:24]}"


def _extract_hash_hex(value: str, *, prefix: str) -> str:
    if not value.startswith(prefix):
        raise ValueError(f"analysis query hash must start with {prefix}")
    hash_value = value[len(prefix) :]
    if len(hash_value) != 64 or any(
        character not in "0123456789abcdef" for character in hash_value
    ):
        raise ValueError("analysis query hash must be a sha256 hex digest")
    return hash_value


def _len_prefixed_value(value: str) -> str:
    return f"{len(value)}:{value}"


def _jsonable(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _utc_now() -> datetime:
    return datetime.now(UTC)
