from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import IntegrityError

from keeya_api.infra.database import get_engine
from keeya_api.infra.job_check_result_store import record_current_version_job_check_result
from keeya_api.infra.report_checker import (
    REPORT_GENERATION_CHECKER_NAME,
    REPORT_GENERATION_CHECKER_RULE_VERSION,
    ReportGenerationCheckerResult,
    compute_report_generation_source_version,
)
from keeya_api.infra.task_notification_store import insert_task_notification
from keeya_domain import RequestSource, SourceChannel, TaskState, VerificationStatus
from migrations.schema import audit_logs, job_items, jobs

REPORT_GENERATION_JOB_TYPE = "report_generation"
REPORT_GENERATION_BUSINESS_REF_TYPE = "report_period"
# 三表生成会同步完成 artifact 落库、PDF 导出准备和 checker；
# 本地真实数据下单个报表约数秒，三表一起生成需要更宽的运行窗口。
REPORT_GENERATION_TIMEOUT_SECONDS = 120
REPORT_GENERATION_TASK_ITEM_KEYS: tuple[str, ...] = (
    "prepare_input",
    "generate_report",
    "run_checker",
    "persist_result",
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
_RESUBMITTABLE_TASK_STATES = frozenset(
    {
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


@dataclass(frozen=True, slots=True)
class ReportGenerationTaskSubmission:
    job_id: str
    task_state: TaskState
    is_new: bool
    source_version: str


@dataclass(frozen=True, slots=True)
class ReportGenerationDedupeFields:
    company_id: str
    report_type: str
    export_format: str
    report_family: str
    requested_template: str | None
    strict_mode: bool
    compare_previous: bool
    period_from: str
    period_to: str
    source_version: str


@dataclass(frozen=True, slots=True)
class ReportGenerationTaskJobRecord:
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
class ReportGenerationTaskRunningClaim:
    acquired: bool
    job: ReportGenerationTaskJobRecord | None


def create_report_generation_task_submission(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    report_type: str,
    export_format: str,
    report_family: str,
    requested_template: str | None,
    strict_mode: bool,
    compare_previous: bool,
    period_from: str,
    period_to: str,
    accepted_message: str,
) -> ReportGenerationTaskSubmission:
    try:
        return _create_report_generation_task_submission_once(
            company_id=company_id,
            initiator_id=initiator_id,
            source_channel=source_channel,
            report_type=report_type,
            export_format=export_format,
            report_family=report_family,
            requested_template=requested_template,
            strict_mode=strict_mode,
            compare_previous=compare_previous,
            period_from=period_from,
            period_to=period_to,
            accepted_message=accepted_message,
        )
    except IntegrityError:
        # 唯一键冲突只能说明另一个并发提交已经抢到同一 source_version
        # 的 report_generation job。这里必须重读 winner 并返回旧 job_id，不能补插
        # 第二批 job_items，否则 worker 恢复时会看到同一业务动作的两套任务图。
        with get_engine().begin() as connection:
            source_version = compute_report_generation_source_version(
                connection,
                company_id=company_id,
                period_from=period_from,
                period_to=period_to,
            )
            existing = _load_job_by_dedupe(
                connection,
                company_id=company_id,
                dedupe_key=build_report_generation_dedupe_key(
                    company_id=company_id,
                    report_type=report_type,
                    export_format=export_format,
                    report_family=report_family,
                    requested_template=requested_template,
                    strict_mode=strict_mode,
                    compare_previous=compare_previous,
                    period_from=period_from,
                    period_to=period_to,
                    source_version=source_version,
                ),
            )
            if existing is None:
                raise
            return _submission_from_existing_report_generation_job(
                connection=connection,
                existing=existing,
                source_version=source_version,
                accepted_message=accepted_message,
                now=_utc_now(),
            )


def get_next_queued_report_generation_task_job(
    job_id: str | None = None,
) -> ReportGenerationTaskJobRecord | None:
    with get_engine().begin() as connection:
        statement = select(jobs).where(
            jobs.c.job_type == REPORT_GENERATION_JOB_TYPE,
            jobs.c.task_state == TaskState.QUEUED.value,
        )
        if job_id is not None:
            statement = statement.where(jobs.c.id == job_id)
        row = connection.execute(statement.order_by(jobs.c.created_at.asc())).mappings().first()
        return _row_to_job_record(row) if row is not None else None


def get_report_generation_task_job(job_id: str) -> ReportGenerationTaskJobRecord:
    with get_engine().begin() as connection:
        return _row_to_job_record(_load_report_generation_job(connection, job_id=job_id))


def mark_report_generation_task_running(
    job_id: str,
    *,
    now: datetime | None = None,
) -> ReportGenerationTaskRunningClaim:
    observed_at = now or _utc_now()
    deadline_at = observed_at + timedelta(seconds=REPORT_GENERATION_TIMEOUT_SECONDS)
    with get_engine().begin() as connection:
        # queued -> running 必须由 DB 条件更新抢占，避免两个 worker
        # 同时执行同一报表生成。抢占失败时只返回当前 job 状态，不调用业务生成逻辑。
        update_result = connection.execute(
            update(jobs)
            .where(
                jobs.c.id == job_id,
                jobs.c.job_type == REPORT_GENERATION_JOB_TYPE,
                jobs.c.task_state == TaskState.QUEUED.value,
            )
            .values(
                task_state=TaskState.RUNNING.value,
                latest_message="report generation running",
                attempt_count=jobs.c.attempt_count + 1,
                failure_reason=None,
                timeout_reason=None,
                started_at=func.coalesce(jobs.c.started_at, observed_at),
                deadline_at=deadline_at,
                updated_at=observed_at,
            )
        )
        if update_result.rowcount != 1:
            row = connection.execute(
                select(jobs).where(
                    jobs.c.id == job_id,
                    jobs.c.job_type == REPORT_GENERATION_JOB_TYPE,
                )
            ).mappings().one_or_none()
            return ReportGenerationTaskRunningClaim(
                acquired=False,
                job=_row_to_job_record(row) if row is not None else None,
            )
        try:
            item_map = _load_job_item_map(connection, job_id)
        except ValueError:
            failed_row = _fail_job_without_complete_items(
                connection,
                job_id=job_id,
                now=observed_at,
                reason="report_job_items_incomplete",
            )
            return ReportGenerationTaskRunningClaim(
                acquired=False,
                job=_row_to_job_record(failed_row),
            )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(current_job_item_id=item_map["prepare_input"]["id"], updated_at=observed_at)
        )
        return ReportGenerationTaskRunningClaim(
            acquired=True,
            job=_row_to_job_record(_load_report_generation_job(connection, job_id=job_id)),
        )


def mark_report_generation_item_running(
    job_id: str,
    item_key: str,
    *,
    now: datetime | None = None,
) -> None:
    observed_at = now or _utc_now()
    with get_engine().begin() as connection:
        item_map = _load_job_item_map(connection, job_id)
        item = item_map[item_key]
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item["id"])
            .values(
                task_state=TaskState.RUNNING.value,
                started_at=func.coalesce(job_items.c.started_at, observed_at),
                attempt_count=job_items.c.attempt_count + 1,
                lease_owner=job_id,
                heartbeat_at=observed_at,
                last_error=None,
                updated_at=observed_at,
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id, jobs.c.task_state == TaskState.RUNNING.value)
            .values(current_job_item_id=item["id"], updated_at=observed_at)
        )


def mark_report_generation_item_succeeded(
    job_id: str,
    item_key: str,
    *,
    now: datetime | None = None,
) -> None:
    observed_at = now or _utc_now()
    with get_engine().begin() as connection:
        item = _load_job_item_map(connection, job_id)[item_key]
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item["id"])
            .values(
                task_state=TaskState.SUCCEEDED.value,
                finished_at=observed_at,
                updated_at=observed_at,
            )
        )


def mark_report_generation_task_succeeded(
    job_id: str,
    *,
    checker_result: ReportGenerationCheckerResult,
    artifact_id: str | None,
    now: datetime | None = None,
) -> ReportGenerationTaskJobRecord:
    observed_at = now or _utc_now()
    verification_status = VerificationStatus(checker_result.status)
    notification_event_type = (
        "completed"
        if verification_status is VerificationStatus.PASS
        else "completed_with_warning"
        if verification_status is VerificationStatus.WARN
        else "failed"
    )
    audit_action = (
        "job.succeeded"
        if verification_status is VerificationStatus.PASS
        else "job.succeeded_with_warning"
        if verification_status is VerificationStatus.WARN
        else "job.succeeded_checker_failed"
    )
    with get_engine().begin() as connection:
        current_job = _load_report_generation_job(connection, job_id=job_id)
        if TaskState(str(current_job["task_state"])) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)
        item_map = _load_job_item_map(connection, job_id)
        _mark_remaining_items_succeeded(connection, item_map=item_map, now=observed_at)
        # Checker FAIL 仍然写 `task_state=succeeded`，因为报表生成链路
        # 已经执行完；可信度只由 `verification_status` 表达。这样前端/恢复流程能区分
        # “运行失败”与“运行完成但结果不可交付”。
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
            checker_name=REPORT_GENERATION_CHECKER_NAME,
            status=checker_result.status,
            reason_codes=checker_result.reason_codes,
            summary=checker_result.summary,
            details=checker_result.details | {"artifact_id": artifact_id},
            rule_version=REPORT_GENERATION_CHECKER_RULE_VERSION,
            checked_at=observed_at,
        )
        refreshed = _load_report_generation_job(connection, job_id=job_id)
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


def mark_report_generation_task_failed(
    job_id: str,
    *,
    summary_message: str,
    failure_reason: str,
    now: datetime | None = None,
) -> ReportGenerationTaskJobRecord:
    return _finalize_failed_report_generation_task(
        job_id=job_id,
        summary_message=summary_message,
        failure_reason=failure_reason,
        timeout_reason=None,
        now=now,
    )


def mark_report_generation_task_timeout_failed(
    job_id: str,
    *,
    item_key: str,
    now: datetime | None = None,
) -> ReportGenerationTaskJobRecord:
    timeout_reason = f"report_generation_timeout:{item_key}"
    return _finalize_failed_report_generation_task(
        job_id=job_id,
        summary_message="report generation timed out",
        failure_reason=timeout_reason,
        timeout_reason=timeout_reason,
        now=now,
    )


def build_report_generation_dedupe_key(
    *,
    company_id: str,
    report_type: str,
    export_format: str,
    report_family: str,
    requested_template: str | None,
    strict_mode: bool,
    compare_previous: bool,
    period_from: str,
    period_to: str,
    source_version: str,
) -> str:
    # source_version 可能包含冒号，因此 dedupe key 使用长度前缀而不是
    # 简单 join。key 仍显式包含 PRD 要求的 company/job_type/report_type/period/source
    # 语义，终态后不改写，确保同 source_version 重复提交继续命中旧 job。
    period = f"{period_from}/{period_to}"
    key = (
        # v3 新增 cp(compare_previous) 语义位，保持长度前缀协议不变。
        # 这样 worker 可以稳定重放“是否带前期对比”的请求，不会把 compare 请求误还原为默认值。
        "report_generation:v3:"
        f"c:{_len_prefixed_value(company_id)}:"
        f"jt:{_len_prefixed_value(REPORT_GENERATION_JOB_TYPE)}:"
        f"rt:{_len_prefixed_value(report_type)}:"
        f"ef:{_len_prefixed_value(export_format)}:"
        f"rf:{_len_prefixed_value(report_family)}:"
        f"tpl:{_len_prefixed_value(requested_template or '')}:"
        f"sm:{_len_prefixed_value('1' if strict_mode else '0')}:"
        f"cp:{_len_prefixed_value('1' if compare_previous else '0')}:"
        f"p:{_len_prefixed_value(period)}:"
        f"sv:{_len_prefixed_value(source_version)}"
    )
    if len(key) > 255:
        raise ValueError("report generation dedupe key exceeds 255 characters")
    return key


def parse_report_generation_source_version_from_dedupe(dedupe_key: str) -> str:
    return parse_report_generation_dedupe_fields(dedupe_key).source_version


def parse_report_generation_dedupe_fields(dedupe_key: str) -> ReportGenerationDedupeFields:
    # worker 重放请求时不能依赖 `business_ref_id` 的可读长串，因为
    # jobs.business_ref_id 只有 64 字符。dedupe key 承载幂等和请求语义；这里用固定
    # 顺序的长度前缀解析，避免 source_version 中的冒号破坏反解析。
    if dedupe_key.startswith("report_generation:v3:"):
        prefix = "report_generation:v3:"
        field_order = ("c", "jt", "rt", "ef", "rf", "tpl", "sm", "cp", "p", "sv")
    elif dedupe_key.startswith("report_generation:v2:"):
        prefix = "report_generation:v2:"
        field_order = ("c", "jt", "rt", "ef", "rf", "tpl", "sm", "p", "sv")
    elif dedupe_key.startswith("report_generation:v1:"):
        # 兼容历史队列：v1 不含 `export_format`，这里回填默认 `pdf`。
        prefix = "report_generation:v1:"
        field_order = ("c", "jt", "rt", "rf", "tpl", "sm", "p", "sv")
    else:
        raise ValueError(f"invalid report_generation dedupe key: {dedupe_key}")

    fields: dict[str, str] = {}
    payload = dedupe_key[len(prefix) :]
    for field_key in field_order:
        marker = f"{field_key}:"
        if not payload.startswith(marker):
            raise ValueError(f"invalid report_generation dedupe key: {dedupe_key}")
        value, payload = _parse_len_prefixed_value(payload[len(marker) :])
        fields[field_key] = value
        if field_key != "sv":
            if not payload.startswith(":"):
                raise ValueError(f"invalid report_generation dedupe key: {dedupe_key}")
            payload = payload[1:]
    if payload or fields["jt"] != REPORT_GENERATION_JOB_TYPE:
        raise ValueError(f"invalid report_generation dedupe key: {dedupe_key}")
    period_from, sep, period_to = fields["p"].partition("/")
    if not sep:
        raise ValueError(f"invalid report_generation dedupe key: {dedupe_key}")
    return ReportGenerationDedupeFields(
        company_id=fields["c"],
        report_type=fields["rt"],
        export_format=fields.get("ef") or "pdf",
        report_family=fields["rf"],
        requested_template=fields["tpl"] or None,
        strict_mode=fields["sm"] == "1",
        compare_previous=fields.get("cp", "0") == "1",
        period_from=period_from,
        period_to=period_to,
        source_version=fields["sv"],
    )


def _create_report_generation_task_submission_once(
    *,
    company_id: str,
    initiator_id: str,
    source_channel: SourceChannel,
    report_type: str,
    export_format: str,
    report_family: str,
    requested_template: str | None,
    strict_mode: bool,
    compare_previous: bool,
    period_from: str,
    period_to: str,
    accepted_message: str,
) -> ReportGenerationTaskSubmission:
    now = _utc_now()
    with get_engine().begin() as connection:
        source_version = compute_report_generation_source_version(
            connection,
            company_id=company_id,
            period_from=period_from,
            period_to=period_to,
        )
        dedupe_key = build_report_generation_dedupe_key(
            company_id=company_id,
            report_type=report_type,
            export_format=export_format,
            report_family=report_family,
            requested_template=requested_template,
            strict_mode=strict_mode,
            compare_previous=compare_previous,
            period_from=period_from,
            period_to=period_to,
            source_version=source_version,
        )
        existing = _load_job_by_dedupe(
            connection,
            company_id=company_id,
            dedupe_key=dedupe_key,
        )
        if existing is not None:
            return _submission_from_existing_report_generation_job(
                connection=connection,
                existing=existing,
                source_version=source_version,
                accepted_message=accepted_message,
                now=now,
            )

        job_id = str(uuid4())
        item_ids = {item_key: str(uuid4()) for item_key in REPORT_GENERATION_TASK_ITEM_KEYS}
        try:
            with connection.begin_nested():
                connection.execute(
                    jobs.insert().values(
                        id=job_id,
                        company_id=company_id,
                        job_type=REPORT_GENERATION_JOB_TYPE,
                        source_channel=source_channel.value,
                        initiator_id=initiator_id,
                        business_ref_type=REPORT_GENERATION_BUSINESS_REF_TYPE,
                        business_ref_id=_build_business_ref_id(
                            company_id=company_id,
                            period_from=period_from,
                            period_to=period_to,
                            report_type=report_type,
                            export_format=export_format,
                            report_family=report_family,
                            requested_template=requested_template,
                            strict_mode=strict_mode,
                            compare_previous=compare_previous,
                            source_version=source_version,
                        ),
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
                job_row = _load_report_generation_job(connection, job_id=job_id)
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
                    reason=dedupe_key,
                    created_at=now,
                )
        except IntegrityError:
            # 这里仍处于已知 source_version/dedupe_key 的同一事务中，
            # 因此并发唯一键冲突后直接按原 dedupe 重读 winner。不要重新计算
            # source_version；否则分类结果在冲突窗口变化时会误查新 key 并丢失幂等返回。
            existing_after_conflict = _load_job_by_dedupe(
                connection,
                company_id=company_id,
                dedupe_key=dedupe_key,
            )
            if existing_after_conflict is None:
                raise
            return _submission_from_existing_report_generation_job(
                connection=connection,
                existing=existing_after_conflict,
                source_version=source_version,
                accepted_message=accepted_message,
                now=now,
            )
        return ReportGenerationTaskSubmission(
            job_id=job_id,
            task_state=TaskState.QUEUED,
            is_new=True,
            source_version=source_version,
        )


def _submission_from_existing_report_generation_job(
    *,
    connection: Connection,
    existing: RowMapping,
    source_version: str,
    accepted_message: str,
    now: datetime,
) -> ReportGenerationTaskSubmission:
    """复用同 dedupe job，必要时把失败终态重置成新的显式提交。

    聊天窗口里的“再生成一次报表”是用户新的明确操作；如果旧 job 因运行时异常、
    超时或取消停在终态，继续返回旧失败会让用户无法在修复数据/代码后重试。
    因此这里保留同一个 job_id 和 dedupe 边界，只重置运行态字段与 item 状态。
    """

    task_state = TaskState(str(existing["task_state"]))
    if task_state in _RESUBMITTABLE_TASK_STATES:
        existing = _reset_report_generation_job_for_resubmit(
            connection=connection,
            existing=existing,
            accepted_message=accepted_message,
            now=now,
        )
        task_state = TaskState(str(existing["task_state"]))
    return ReportGenerationTaskSubmission(
        job_id=str(existing["id"]),
        task_state=task_state,
        is_new=False,
        source_version=source_version,
    )


def _reset_report_generation_job_for_resubmit(
    *,
    connection: Connection,
    existing: RowMapping,
    accepted_message: str,
    now: datetime,
) -> RowMapping:
    """把已终止但可重新提交的报表 job 重置为 queued。

    重置只发生在相同 dedupe key 的显式再次提交上，不新建第二个任务图；
    这样审计链仍能看出同一报表请求的失败和后续重跑历史。
    """

    job_id = str(existing["id"])
    item_map = _load_job_item_map(connection, job_id)
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.QUEUED.value,
            verification_status=VerificationStatus.PENDING.value,
            latest_message=accepted_message,
            failure_reason=None,
            timeout_reason=None,
            current_job_item_id=item_map["prepare_input"]["id"],
            deadline_at=None,
            started_at=None,
            finished_at=None,
            updated_at=now,
        )
    )
    for item_key, item in item_map.items():
        connection.execute(
            update(job_items)
            .where(job_items.c.id == item["id"])
            .values(
                task_state=(
                    TaskState.QUEUED.value
                    if item_key == "prepare_input"
                    else TaskState.PENDING.value
                ),
                lease_owner=None,
                heartbeat_at=None,
                last_error=None,
                started_at=None,
                finished_at=None,
                updated_at=now,
            )
        )
    refreshed = _load_report_generation_job(connection, job_id=job_id)
    _insert_notification(
        connection,
        job_row=refreshed,
        event_type="accepted",
        task_state=TaskState.QUEUED,
        summary=accepted_message,
    )
    _insert_audit_log(
        connection,
        job_row=refreshed,
        action="job.resubmitted",
        reason="report_generation_resubmitted_after_terminal_state",
        created_at=now,
    )
    return refreshed


def _finalize_failed_report_generation_task(
    *,
    job_id: str,
    summary_message: str,
    failure_reason: str,
    timeout_reason: str | None,
    now: datetime | None,
) -> ReportGenerationTaskJobRecord:
    observed_at = now or _utc_now()
    with get_engine().begin() as connection:
        current_job = _load_report_generation_job(connection, job_id=job_id)
        if TaskState(str(current_job["task_state"])) in _TERMINAL_TASK_STATES:
            return _row_to_job_record(current_job)
        try:
            item_map = _load_job_item_map(connection, job_id)
        except ValueError:
            return _row_to_job_record(
                _fail_job_without_complete_items(
                    connection,
                    job_id=job_id,
                    now=observed_at,
                    reason="report_job_items_incomplete",
                )
            )
        _mark_unfinished_items_failed(
            connection,
            item_map=item_map,
            failure_reason=failure_reason,
            now=observed_at,
        )
        # runtime exception/timeout 才进入 failed，并且不写 checker result。
        # 这条边界避免把没有执行完的报表链路伪装成确定性 checker FAIL。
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
        refreshed = _load_report_generation_job(connection, job_id=job_id)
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
            for index, item_key in enumerate(REPORT_GENERATION_TASK_ITEM_KEYS, start=1)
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
                jobs.c.job_type == REPORT_GENERATION_JOB_TYPE,
                jobs.c.dedupe_key == dedupe_key,
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_report_generation_job(connection: Connection, *, job_id: str) -> RowMapping:
    row = (
        connection.execute(
            select(jobs).where(
                jobs.c.id == job_id,
                jobs.c.job_type == REPORT_GENERATION_JOB_TYPE,
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ValueError(f"report_generation task not found for job_id={job_id}")
    return row


def _load_job_item_map(connection: Connection, job_id: str) -> dict[str, RowMapping]:
    rows = (
        connection.execute(select(job_items).where(job_items.c.job_id == job_id))
        .mappings()
        .all()
    )
    item_map = {str(row["item_key"]): row for row in rows}
    missing = [
        item_key for item_key in REPORT_GENERATION_TASK_ITEM_KEYS if item_key not in item_map
    ]
    if missing:
        raise ValueError(f"report_generation task items missing: {', '.join(missing)}")
    actual_order = [item_map[item_key]["seq_no"] for item_key in REPORT_GENERATION_TASK_ITEM_KEYS]
    if actual_order != list(range(1, len(REPORT_GENERATION_TASK_ITEM_KEYS) + 1)):
        raise ValueError("report_generation task items sequence invalid")
    return item_map


def _fail_job_without_complete_items(
    connection: Connection,
    *,
    job_id: str,
    now: datetime,
    reason: str,
) -> RowMapping:
    # job + job_items 正常创建应在一个事务内完成；如果恢复时发现
    # 任务图缺失或顺序损坏，不能由 worker 猜测补齐。这里直接把 job 收敛为
    # failed 并写 audit/notification，让半初始化事故可追踪，避免 stuck running。
    connection.execute(
        update(jobs)
        .where(jobs.c.id == job_id)
        .values(
            task_state=TaskState.FAILED.value,
            verification_status=VerificationStatus.FAIL.value,
            current_job_item_id=None,
            latest_message=reason,
            failure_reason=reason,
            timeout_reason=None,
            finished_at=now,
            updated_at=now,
        )
    )
    failed_row = _load_report_generation_job(connection, job_id=job_id)
    _insert_notification(
        connection,
        job_row=failed_row,
        event_type="failed",
        task_state=TaskState.FAILED,
        summary=reason,
    )
    _insert_audit_log(
        connection,
        job_row=failed_row,
        action="job.failed",
        reason=reason,
        created_at=now,
    )
    return failed_row


def _mark_remaining_items_succeeded(
    connection: Connection,
    *,
    item_map: dict[str, RowMapping],
    now: datetime,
) -> None:
    for item_key in REPORT_GENERATION_TASK_ITEM_KEYS:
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
    for item_key in REPORT_GENERATION_TASK_ITEM_KEYS:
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


def _row_to_job_record(row: RowMapping) -> ReportGenerationTaskJobRecord:
    return ReportGenerationTaskJobRecord(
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
        job_type=REPORT_GENERATION_JOB_TYPE,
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


def _build_business_ref_id(
    *,
    company_id: str,
    period_from: str,
    period_to: str,
    report_type: str,
    export_format: str,
    report_family: str,
    requested_template: str | None,
    strict_mode: bool,
    compare_previous: bool,
    source_version: str,
) -> str:
    # `jobs.business_ref_id` schema 只有 64 字符，不能存完整请求长串。
    # 这里写入稳定短引用，完整可重放请求语义放在 dedupe key；短引用只用于任务
    # 列表/通知的业务锚点，避免真实 company_id 较长时在生产 DB 被截断或写入失败。
    payload = {
        "company_id": company_id,
        "period_from": period_from,
        "period_to": period_to,
        "report_type": report_type,
        "export_format": export_format,
        "report_family": report_family,
        "requested_template": requested_template,
        "strict_mode": strict_mode,
        "compare_previous": compare_previous,
        "source_version": source_version,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    return f"report_generation:{digest}"


def _len_prefixed_value(value: str) -> str:
    return f"{len(value)}:{value}"


def _parse_len_prefixed_value(payload: str) -> tuple[str, str]:
    length_text, sep, remainder = payload.partition(":")
    if not sep or not length_text.isdigit():
        raise ValueError("invalid length-prefixed value")
    length = int(length_text)
    value = remainder[:length]
    tail = remainder[length:]
    return value, tail


def _utc_now() -> datetime:
    return datetime.now(UTC)
