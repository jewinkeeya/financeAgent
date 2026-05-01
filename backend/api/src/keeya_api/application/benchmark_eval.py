from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, status
from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from keeya_api.infra.task_notification_store import (
    insert_task_notification,
    latest_task_message_version,
)
from keeya_api.infra.telemetry import aggregate_intent_classification_ira
from keeya_contracts.auth import AuthContext
from keeya_contracts.base import StrictContractModel
from keeya_domain import (
    AppRole,
    Channel,
    RequestSource,
    SourceChannel,
    TaskState,
    VerificationStatus,
)
from migrations.schema import audit_logs, job_items, jobs

BENCHMARK_EVAL_JOB_TYPE = "benchmark_eval"
BENCHMARK_EVAL_BUSINESS_REF_TYPE = "benchmark_suite"
BENCHMARK_EVAL_SUMMARY_FILE_NAME = "benchmark_eval_summary.json"
BENCHMARK_EVAL_REPORT_FILE_NAME = "benchmark_eval_report.txt"
SUPPORTED_BENCHMARK_EVAL_SUITES: tuple[str, ...] = (
    "ocr_offline",
    "ocr_prompt",
    "non_ocr_prompt",
)
DEFAULT_BENCHMARK_EVAL_SUITES: tuple[str, ...] = ("ocr_offline", "ocr_prompt")
BENCHMARK_EVAL_JOB_ITEM_KEYS: tuple[str, ...] = (
    "prepare_input",
    "run_benchmarks",
    "persist_report",
    "publish_notification",
)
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


class BenchmarkEvalRequestContract(StrictContractModel):
    # SUPPORTED 代表 API 可显式提交的 suite 集合，DEFAULT 代表默认发布门禁。
    # 新增 non_ocr_prompt 不能隐式进入默认 suites，否则会改变既有发布门禁行为。
    suites: list[str] = Field(default_factory=lambda: list(DEFAULT_BENCHMARK_EVAL_SUITES))


class BenchmarkEvalTaskAcceptedResponseContract(StrictContractModel):
    accepted: bool
    status: str
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    business_ref_type: str
    business_ref_id: str
    job_version: int
    message_version: int
    suites: list[str]
    json_summary_path: str
    text_report_path: str
    message: str


class BenchmarkEvalTaskSummaryResponseContract(StrictContractModel):
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    business_ref_type: str
    business_ref_id: str
    job_version: int
    message_version: int
    suites: list[str]
    json_summary_path: str
    text_report_path: str
    latest_message: str | None = None
    failure_reason: str | None = None


@dataclass(frozen=True, slots=True)
class BenchmarkEvalSubmission:
    job_id: str
    task_state: TaskState
    is_new: bool


@dataclass(frozen=True, slots=True)
class BenchmarkEvalJobRecord:
    job_id: str
    company_id: str
    source_channel: SourceChannel
    initiator_id: str
    task_state: TaskState
    verification_status: VerificationStatus
    business_ref_id: str
    dedupe_key: str
    job_version: int
    latest_message: str | None
    failure_reason: str | None
    created_at: str
    current_job_item_id: str | None

    @property
    def suites(self) -> tuple[str, ...]:
        return tuple(part for part in self.business_ref_id.split("+") if part)


@dataclass(frozen=True, slots=True)
class BenchmarkEvalTaskSummary:
    job_id: str
    job_type: str
    task_state: TaskState
    verification_status: VerificationStatus
    business_ref_type: str
    business_ref_id: str
    job_version: int
    message_version: int
    suites: tuple[str, ...]
    json_summary_path: str
    text_report_path: str
    latest_message: str | None
    failure_reason: str | None


def aggregate_ira_score(company_id: str, window_days: int) -> float:
    window_end = datetime.now(UTC)
    window_start = window_end - timedelta(days=max(0, window_days))
    # IRA 是 telemetry 派生观察值，不是 benchmark release gate。
    # 这里仅把 benchmark_eval 对外 helper 固定在 PRD 15 的时间窗口口径上，
    # 实际读取由 telemetry infra 负责，确保写入 helper 和聚合 helper 使用同一事实源。
    return aggregate_intent_classification_ira(
        company_id=company_id,
        window_start=window_start,
        window_end=window_end,
    )


def submit_benchmark_eval(
    request: BenchmarkEvalRequestContract,
    auth_context: AuthContext,
) -> BenchmarkEvalTaskAcceptedResponseContract:
    _assert_benchmark_eval_submit_allowed(auth_context)
    suites = _normalize_suite_selection(request.suites)
    source_channel = _resolve_submission_source_channel(auth_context)
    submission = create_benchmark_eval_submission(
        company_id=auth_context.company_id,
        initiator_id=auth_context.actor_id,
        source_channel=source_channel,
        suites=suites,
    )
    summary = get_benchmark_eval_task_summary(
        company_id=auth_context.company_id,
        job_id=submission.job_id,
    )
    return BenchmarkEvalTaskAcceptedResponseContract(
        accepted=True,
        status="accepted",
        job_id=summary.job_id,
        job_type=summary.job_type,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        business_ref_type=summary.business_ref_type,
        business_ref_id=summary.business_ref_id,
        job_version=summary.job_version,
        message_version=summary.message_version,
        suites=list(summary.suites),
        json_summary_path=summary.json_summary_path,
        text_report_path=summary.text_report_path,
        message=(
            "benchmark eval task accepted"
            if submission.is_new
            else f"benchmark eval task already active: {summary.job_id}"
        ),
    )


def get_benchmark_eval_task(
    *,
    auth_context: AuthContext,
    job_id: str,
) -> BenchmarkEvalTaskSummaryResponseContract:
    summary = get_benchmark_eval_task_summary(company_id=auth_context.company_id, job_id=job_id)
    return BenchmarkEvalTaskSummaryResponseContract(
        job_id=summary.job_id,
        job_type=summary.job_type,
        task_state=summary.task_state,
        verification_status=summary.verification_status,
        business_ref_type=summary.business_ref_type,
        business_ref_id=summary.business_ref_id,
        job_version=summary.job_version,
        message_version=summary.message_version,
        suites=list(summary.suites),
        json_summary_path=summary.json_summary_path,
        text_report_path=summary.text_report_path,
        latest_message=summary.latest_message,
        failure_reason=summary.failure_reason,
    )


def create_benchmark_eval_submission(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    suites: tuple[str, ...],
) -> BenchmarkEvalSubmission:
    engine = get_engine()
    suite_key = _build_suite_key(suites)
    active_dedupe_key = _build_active_dedupe_key(suite_key)
    with engine.begin() as connection:
        existing_job = connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == BENCHMARK_EVAL_JOB_TYPE,
                jobs.c.dedupe_key == active_dedupe_key,
            )
        ).mappings().one_or_none()
        if existing_job is not None:
            return BenchmarkEvalSubmission(
                job_id=str(existing_job["id"]),
                task_state=TaskState(existing_job["task_state"]),
                is_new=False,
            )

        now = _utc_now()
        job_id = str(uuid4())
        item_ids = {item_key: str(uuid4()) for item_key in BENCHMARK_EVAL_JOB_ITEM_KEYS}

        # benchmark 任务既需要“活跃任务去重”，又必须允许同一 suite 组合后续重复跑。
        # 这里先占用固定的 `:active` dedupe key；worker 在成功/失败终态会把 dedupe key
        # 改写为带 job_id 的终态 key，从而释放下次提交所需的活跃占位，不必为此引入 migration。
        connection.execute(
            jobs.insert().values(
                id=job_id,
                company_id=company_id,
                job_type=BENCHMARK_EVAL_JOB_TYPE,
                source_channel=source_channel.value,
                initiator_id=initiator_id,
                business_ref_type=BENCHMARK_EVAL_BUSINESS_REF_TYPE,
                business_ref_id=suite_key,
                task_state=TaskState.QUEUED.value,
                verification_status=VerificationStatus.PENDING.value,
                dedupe_key=active_dedupe_key,
                latest_message="benchmark eval task accepted",
                job_version=1,
                current_job_item_id=item_ids["prepare_input"],
                max_attempts=1,
                retryable=False,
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
                    "max_attempts": 1,
                    "retryable": False,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["run_benchmarks"],
                    "job_id": job_id,
                    "item_key": "run_benchmarks",
                    "seq_no": 2,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "max_attempts": 1,
                    "retryable": False,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["persist_report"],
                    "job_id": job_id,
                    "item_key": "persist_report",
                    "seq_no": 3,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "max_attempts": 1,
                    "retryable": False,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": item_ids["publish_notification"],
                    "job_id": job_id,
                    "item_key": "publish_notification",
                    "seq_no": 4,
                    "task_state": TaskState.PENDING.value,
                    "job_version": 1,
                    "max_attempts": 1,
                    "retryable": False,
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
            summary="benchmark eval task accepted",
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
            reason=f"benchmark_suites:{suite_key}",
            created_at=now,
        )
        return BenchmarkEvalSubmission(
            job_id=job_id,
            task_state=TaskState.QUEUED,
            is_new=True,
        )


def get_next_queued_benchmark_eval_job(job_id: str | None = None) -> BenchmarkEvalJobRecord | None:
    engine = get_engine()
    with engine.begin() as connection:
        statement = select(jobs).where(
            jobs.c.job_type == BENCHMARK_EVAL_JOB_TYPE,
            jobs.c.task_state == TaskState.QUEUED.value,
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)
        row = connection.execute(statement.order_by(jobs.c.created_at)).mappings().first()
        if row is None:
            return None
        return _row_to_job_record(row)


def mark_benchmark_eval_job_running(job_id: str) -> BenchmarkEvalJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _load_benchmark_job_row(connection, job_id=job_id)
        if TaskState(current_job["task_state"]) is not TaskState.QUEUED:
            return _row_to_job_record(current_job)

        item_map = _load_job_item_map(connection, job_id)
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["prepare_input"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=now,
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["run_benchmarks"]["id"])
            .values(
                task_state=TaskState.RUNNING.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                attempt_count=job_items.c.attempt_count + 1,
                updated_at=now,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=TaskState.RUNNING.value,
                current_job_item_id=item_map["run_benchmarks"]["id"],
                latest_message="benchmark eval running",
                attempt_count=jobs.c.attempt_count + 1,
                failure_reason=None,
                timeout_reason=None,
                started_at=func.coalesce(jobs.c.started_at, now),
                updated_at=now,
            )
        )
        return _row_to_job_record(_load_benchmark_job_row(connection, job_id=job_id))


def mark_benchmark_eval_job_succeeded(
    job_id: str,
    *,
    summary_message: str,
) -> BenchmarkEvalJobRecord:
    return _finalize_benchmark_eval_job(
        job_id=job_id,
        task_state=TaskState.SUCCEEDED,
        verification_status=VerificationStatus.PASS,
        summary_message=summary_message,
        failure_reason=None,
        notification_event_type="completed",
        audit_action="job.succeeded",
    )


def mark_benchmark_eval_job_failed(
    job_id: str,
    *,
    summary_message: str,
    failure_reason: str,
) -> BenchmarkEvalJobRecord:
    return _finalize_benchmark_eval_job(
        job_id=job_id,
        task_state=TaskState.FAILED,
        verification_status=VerificationStatus.FAIL,
        summary_message=summary_message,
        failure_reason=failure_reason,
        notification_event_type="failed",
        audit_action="job.failed",
    )


def get_benchmark_eval_task_summary(
    *,
    company_id: str,
    job_id: str,
) -> BenchmarkEvalTaskSummary:
    engine = get_engine()
    with engine.begin() as connection:
        row = connection.execute(
            select(jobs).where(
                jobs.c.company_id == company_id,
                jobs.c.id == job_id,
                jobs.c.job_type == BENCHMARK_EVAL_JOB_TYPE,
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"benchmark eval task not found for company_id={company_id} job_id={job_id}",
            )
        message_version = latest_task_message_version(connection, job_id)
        job_output_dir = resolve_benchmark_eval_job_output_dir(job_id)
        return BenchmarkEvalTaskSummary(
            job_id=str(row["id"]),
            job_type=str(row["job_type"]),
            task_state=TaskState(row["task_state"]),
            verification_status=VerificationStatus(row["verification_status"]),
            business_ref_type=str(row["business_ref_type"]),
            business_ref_id=str(row["business_ref_id"]),
            job_version=int(row["job_version"]),
            message_version=message_version,
            suites=_suites_from_business_ref_id(str(row["business_ref_id"])),
            json_summary_path=str(job_output_dir / BENCHMARK_EVAL_SUMMARY_FILE_NAME),
            text_report_path=str(job_output_dir / BENCHMARK_EVAL_REPORT_FILE_NAME),
            latest_message=(
                str(row["latest_message"]) if row["latest_message"] is not None else None
            ),
            failure_reason=(
                str(row["failure_reason"]) if row["failure_reason"] is not None else None
            ),
        )


def resolve_benchmark_eval_output_root() -> Path:
    configured_root = os.getenv("KEEYA_BENCHMARK_OUTPUT_ROOT")
    if configured_root:
        return Path(configured_root).expanduser().resolve()
    repo_root = _find_repo_root(Path(__file__).resolve())
    return (repo_root / ".local" / "benchmark-eval").resolve()


def resolve_benchmark_eval_job_output_dir(job_id: str) -> Path:
    # benchmark artifact 路径必须能仅凭 `job_id` 重建，
    # 这样 API summary 与 worker 终态都能引用同一条 canonical 路径，
    # 不需要额外结果表，也不会出现“worker 返回过一次路径、后续查询却找不到”的漂移问题。
    return resolve_benchmark_eval_output_root() / job_id


def _finalize_benchmark_eval_job(
    *,
    job_id: str,
    task_state: TaskState,
    verification_status: VerificationStatus,
    summary_message: str,
    failure_reason: str | None,
    notification_event_type: str,
    audit_action: str,
) -> BenchmarkEvalJobRecord:
    engine = get_engine()
    now = _utc_now()
    with engine.begin() as connection:
        current_job = _load_benchmark_job_row(connection, job_id=job_id)
        current_task_state = TaskState(current_job["task_state"])
        if current_task_state in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)

        item_map = _load_job_item_map(connection, job_id)
        run_benchmarks_values = {
            "task_state": (
                TaskState.SUCCEEDED.value
                if task_state is TaskState.SUCCEEDED
                else TaskState.FAILED.value
            ),
            "finished_at": now,
            "last_error": failure_reason,
            "updated_at": now,
        }
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["run_benchmarks"]["id"])
            .values(**run_benchmarks_values)
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["persist_report"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item_map["publish_notification"]["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                started_at=func.coalesce(job_items.c.started_at, now),
                finished_at=now,
                updated_at=now,
            )
        )

        suite_key = str(current_job["business_ref_id"])
        # 终态时必须释放 `:active` dedupe，占位只应该保护“当前仍在跑的那一轮”。
        # 如果这里不改写 dedupe_key，同一 suite 组合会被永久锁死，benchmark 就无法重复评测。
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(
                task_state=task_state.value,
                verification_status=verification_status.value,
                current_job_item_id=item_map["publish_notification"]["id"],
                latest_message=summary_message,
                failure_reason=failure_reason,
                dedupe_key=_build_terminal_dedupe_key(
                    suite_key=suite_key,
                    task_state=task_state,
                    job_id=job_id,
                ),
                finished_at=now,
                updated_at=now,
            )
        )
        refreshed_job = _load_benchmark_job_row(connection, job_id=job_id)
        _insert_notification(
            connection,
            job_id=job_id,
            company_id=str(refreshed_job["company_id"]),
            recipient_id=str(refreshed_job["initiator_id"]),
            channel=Channel(str(refreshed_job["source_channel"])),
            event_type=notification_event_type,
            task_state=task_state,
            summary=summary_message,
        )
        _insert_audit_log(
            connection,
            company_id=str(refreshed_job["company_id"]),
            actor_id=str(refreshed_job["initiator_id"]),
            actor_role=None,
            action=audit_action,
            object_type="job",
            object_id=job_id,
            request_source=_request_source_for_source_channel(
                SourceChannel(str(refreshed_job["source_channel"]))
            ),
            job_id=job_id,
            reason=failure_reason,
            created_at=now,
        )
        return _row_to_job_record(refreshed_job)


def _assert_benchmark_eval_submit_allowed(auth_context: AuthContext) -> None:
    if auth_context.role in {AppRole.SYSTEM, AppRole.FINANCE}:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="benchmark eval submission requires finance or system role",
    )


def _resolve_submission_source_channel(auth_context: AuthContext) -> SourceChannel:
    if auth_context.role is AppRole.SYSTEM:
        return SourceChannel.SYSTEM
    return SourceChannel(auth_context.channel.value)


def _normalize_suite_selection(raw_suites: list[str]) -> tuple[str, ...]:
    # suite 组合要先去重和排序，再写入 `business_ref_id` / dedupe key；
    # 否则同一语义请求只因为顺序不同就会生成两条活跃任务，破坏 benchmark 任务幂等边界。
    normalized = tuple(sorted({str(value) for value in raw_suites}))
    if not normalized:
        raise ValueError("benchmark eval requires at least one suite")
    unsupported = [suite for suite in normalized if suite not in SUPPORTED_BENCHMARK_EVAL_SUITES]
    if unsupported:
        raise ValueError(f"unsupported benchmark suites: {', '.join(unsupported)}")
    return normalized


def _suites_from_business_ref_id(business_ref_id: str) -> tuple[str, ...]:
    suites = tuple(part for part in business_ref_id.split("+") if part)
    if not suites:
        raise ValueError(f"invalid benchmark suite key: {business_ref_id}")
    return suites


def _build_suite_key(suites: tuple[str, ...]) -> str:
    return "+".join(suites)


def _build_active_dedupe_key(suite_key: str) -> str:
    return f"{BENCHMARK_EVAL_JOB_TYPE}:{suite_key}:active"


def _build_terminal_dedupe_key(
    *,
    suite_key: str,
    task_state: TaskState,
    job_id: str,
) -> str:
    return f"{BENCHMARK_EVAL_JOB_TYPE}:{suite_key}:{task_state.value}:{job_id}"


def _load_benchmark_job_row(connection: Connection, *, job_id: str) -> RowMapping:
    row = connection.execute(
        select(jobs).where(
            jobs.c.id == job_id,
            jobs.c.job_type == BENCHMARK_EVAL_JOB_TYPE,
        )
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"benchmark eval task not found for job_id={job_id}",
        )
    return row


def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, RowMapping]:
    rows = connection.execute(
        select(job_items).where(job_items.c.job_id == job_id)
    ).mappings().all()
    return {str(row["item_key"]): row for row in rows}


def _row_to_job_record(row: RowMapping) -> BenchmarkEvalJobRecord:
    return BenchmarkEvalJobRecord(
        job_id=str(row["id"]),
        company_id=str(row["company_id"]),
        source_channel=SourceChannel(str(row["source_channel"])),
        initiator_id=str(row["initiator_id"]),
        task_state=TaskState(str(row["task_state"])),
        verification_status=VerificationStatus(str(row["verification_status"])),
        business_ref_id=str(row["business_ref_id"]),
        dedupe_key=str(row["dedupe_key"]),
        job_version=int(row["job_version"]),
        latest_message=str(row["latest_message"]) if row["latest_message"] is not None else None,
        failure_reason=str(row["failure_reason"]) if row["failure_reason"] is not None else None,
        created_at=_datetime_to_iso(row["created_at"]),
        current_job_item_id=(
            str(row["current_job_item_id"]) if row["current_job_item_id"] is not None else None
        ),
    )


def _insert_notification(
    connection: Connection,
    *,
    job_id: str,
    company_id: str,
    recipient_id: str,
    channel: Channel,
    event_type: str,
    task_state: TaskState,
    summary: str,
) -> None:
    # benchmark eval 是系统任务，但它仍然发布到同一张
    # notifications 兼容表；这里统一复用任务通知 store，避免系统任务和
    # 人工任务在消息版本、dedupe_key 与投递 log 上分叉。
    insert_task_notification(
        connection,
        job_id=job_id,
        company_id=company_id,
        recipient_id=recipient_id,
        channel=channel.value,
        event_type=event_type,
        job_type=BENCHMARK_EVAL_JOB_TYPE,
        task_state=task_state.value,
        object_type=BENCHMARK_EVAL_BUSINESS_REF_TYPE,
        object_id=job_id,
        summary=summary,
        required_actor_role=None,
        next_action=None,
        deeplink_url=_build_deeplink(job_id),
        deadline_at=None,
    )


def _insert_audit_log(
    connection: Connection,
    *,
    company_id: str,
    actor_id: str,
    actor_role: str | None,
    action: str,
    object_type: str,
    object_id: str,
    request_source: RequestSource,
    job_id: str | None,
    reason: str | None,
    created_at: datetime,
) -> None:
    connection.execute(
        audit_logs.insert().values(
            id=str(uuid4()),
            company_id=company_id,
            actor_id=actor_id,
            actor_role=actor_role,
            action=action,
            object_type=object_type,
            object_id=object_id,
            request_source=request_source.value,
            job_id=job_id,
            reason=reason,
            created_at=created_at,
        )
    )


def _build_deeplink(job_id: str) -> str:
    return f"/tasks/{job_id}"


def _request_source_for_source_channel(source_channel: SourceChannel) -> RequestSource:
    return _REQUEST_SOURCE_BY_SOURCE_CHANNEL[source_channel]


def _find_repo_root(start: Path) -> Path:
    for candidate in [start.parent, *start.parents]:
        if (candidate / "pyproject.toml").exists():
            return candidate
    raise RuntimeError(f"unable to locate repository root from {start}")


def _datetime_to_iso(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    raise TypeError(f"unsupported datetime value: {value!r}")


def _utc_now() -> datetime:
    return datetime.now(UTC)
