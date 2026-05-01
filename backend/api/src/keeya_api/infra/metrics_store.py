"""核心 AI 效能指标只读数据访问层。

本模块只消费正式业务表，不写入任何指标快照，也不读取 telemetry 日志文本。
这样 Dashboard API 的“执行成功”不会被误解为采集层或业务事实已经被重写。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import func, select

from keeya_api.infra.database import get_engine
from migrations.schema import (
    analysis_query_logs,
    audit_logs,
    classifications,
    job_check_results,
    jobs,
)


@dataclass(frozen=True, slots=True)
class JobCheckMetricRow:
    status: str
    reason_code: str | None
    details: object
    job_id: str
    job_type: str
    task_state: str
    source_channel: str
    required_actor_role: str | None


@dataclass(frozen=True, slots=True)
class JobMetricRow:
    job_id: str
    job_type: str
    task_state: str
    verification_status: str
    source_channel: str
    required_actor_role: str | None


@dataclass(frozen=True, slots=True)
class AuditRoleChannelCount:
    actor_role: str | None
    request_source: str
    count: int


@dataclass(frozen=True, slots=True)
class AnalysisQueryMetricRow:
    question_normalized: str
    sql_generated: str | None
    sql_hash: str
    guardrail_status: str
    guardrail_flags: object
    execution_status: str
    latency_ms: int
    created_at: object


def count_classifications_by_status(company_id: str) -> dict[str, int]:
    """按企业读取分类状态分布，供 FCA/HCR 使用。"""

    # FCA/HCR 的分母必须在 classifications 公司域内完成，
    # 不能通过交易列表、页面缓存或 telemetry 重建分类状态，避免跨真相源漂移。
    with get_engine().begin() as connection:
        rows = connection.execute(
            select(classifications.c.status, func.count())
            .where(classifications.c.company_id == company_id)
            .group_by(classifications.c.status)
        ).all()
    return {str(status): int(count) for status, count in rows}


def list_job_check_rows(
    company_id: str,
    *,
    checker_name: str | None = None,
) -> list[JobCheckMetricRow]:
    """读取当前企业 checker 结果，并通过 jobs join 恢复 company scope。"""

    # `job_check_results` 自身没有 company_id，因此这里强制 join
    # jobs 后再过滤公司；这是 OCR-CR 和 risk panel 的租户隔离底线。
    statement = (
        select(
            job_check_results.c.status,
            job_check_results.c.reason_code,
            job_check_results.c.details_json,
            jobs.c.id,
            jobs.c.job_type,
            jobs.c.task_state,
            jobs.c.source_channel,
            jobs.c.required_actor_role,
        )
        .select_from(job_check_results.join(jobs, job_check_results.c.job_id == jobs.c.id))
        .where(jobs.c.company_id == company_id)
    )
    if checker_name is not None:
        statement = statement.where(job_check_results.c.checker_name == checker_name)

    with get_engine().begin() as connection:
        rows = connection.execute(statement).all()

    return [
        JobCheckMetricRow(
            status=str(status),
            reason_code=str(reason_code) if reason_code is not None else None,
            details=details,
            job_id=str(job_id),
            job_type=str(job_type),
            task_state=str(task_state),
            source_channel=str(source_channel),
            required_actor_role=(
                str(required_actor_role) if required_actor_role is not None else None
            ),
        )
        for (
            status,
            reason_code,
            details,
            job_id,
            job_type,
            task_state,
            source_channel,
            required_actor_role,
        ) in rows
    ]


def list_job_rows(company_id: str) -> list[JobMetricRow]:
    """读取当前企业任务行，供 RGR 与 Dashboard 运行/协同分桶使用。"""

    with get_engine().begin() as connection:
        rows = connection.execute(
            select(
                jobs.c.id,
                jobs.c.job_type,
                jobs.c.task_state,
                jobs.c.verification_status,
                jobs.c.source_channel,
                jobs.c.required_actor_role,
            ).where(jobs.c.company_id == company_id)
        ).all()

    return [
        JobMetricRow(
            job_id=str(job_id),
            job_type=str(job_type),
            task_state=str(task_state),
            verification_status=str(verification_status),
            source_channel=str(source_channel),
            required_actor_role=(
                str(required_actor_role) if required_actor_role is not None else None
            ),
        )
        for (
            job_id,
            job_type,
            task_state,
            verification_status,
            source_channel,
            required_actor_role,
        ) in rows
    ]


def count_audit_role_channel_events(company_id: str) -> list[AuditRoleChannelCount]:
    """读取 audit_logs 中的角色/来源事件数，供 quality 维度拆分。"""

    # quality 的 role/channel breakdown 只用 audit_logs 事件计数，
    # 不与 jobs 表合并，避免同一 job 同时有任务行和审计行时在同一指标中双计。
    with get_engine().begin() as connection:
        rows = connection.execute(
            select(
                audit_logs.c.actor_role,
                audit_logs.c.request_source,
                func.count(),
            )
            .where(audit_logs.c.company_id == company_id)
            .group_by(audit_logs.c.actor_role, audit_logs.c.request_source)
        ).all()

    return [
        AuditRoleChannelCount(
            actor_role=str(actor_role) if actor_role is not None else None,
            request_source=str(request_source),
            count=int(count),
        )
        for actor_role, request_source, count in rows
    ]


def list_analysis_query_metric_rows(company_id: str) -> list[AnalysisQueryMetricRow]:
    """读取当前企业 NL2SQL 审计日志，供 FSR/GIR/RR/T6-Lat 聚合使用。"""

    # NL2SQL 指标只能从当前企业的 analysis_query_logs 读取；
    # store 层保持只读，不回写指标快照，也不改变 analysis_query_store 的审计写入语义。
    with get_engine().begin() as connection:
        rows = connection.execute(
            select(
                analysis_query_logs.c.question_normalized,
                analysis_query_logs.c.sql_generated,
                analysis_query_logs.c.sql_hash,
                analysis_query_logs.c.guardrail_status,
                analysis_query_logs.c.guardrail_flags,
                analysis_query_logs.c.execution_status,
                analysis_query_logs.c.latency_ms,
                analysis_query_logs.c.created_at,
            )
            .where(analysis_query_logs.c.company_id == company_id)
            .order_by(
                analysis_query_logs.c.created_at.asc(),
                analysis_query_logs.c.id.asc(),
                analysis_query_logs.c.sql_hash.asc(),
                analysis_query_logs.c.question_normalized.asc(),
                analysis_query_logs.c.sql_generated.asc(),
            )
        ).all()

    return [
        AnalysisQueryMetricRow(
            question_normalized=str(question_normalized),
            sql_generated=str(sql_generated) if sql_generated is not None else None,
            sql_hash=str(sql_hash),
            guardrail_status=str(guardrail_status),
            guardrail_flags=guardrail_flags,
            execution_status=str(execution_status),
            latency_ms=int(latency_ms),
            created_at=created_at,
        )
        for (
            question_normalized,
            sql_generated,
            sql_hash,
            guardrail_status,
            guardrail_flags,
            execution_status,
            latency_ms,
            created_at,
        ) in rows
    ]


def json_mapping(raw_value: object) -> Mapping[str, object]:
    """把 JSON 列保守收敛为 mapping，无法解析时返回空 mapping。"""

    # SQLite/PostgreSQL JSON 驱动可能返回 dict、None 或历史字符串。
    # 指标聚合只消费结构化 dict；其他形态按“未知”处理，避免把脏数据误判成功。
    if isinstance(raw_value, Mapping):
        return raw_value
    return {}
