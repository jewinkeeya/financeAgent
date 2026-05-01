"""Telemetry and audit helpers for controlled analysis query service."""

from __future__ import annotations

from keeya_api.infra.analysis_query_store import AnalysisQueryLogPayload, AnalysisQueryStore
from keeya_api.infra.telemetry import record_intent_classification
from keeya_contracts.auth import AuthContext


def record_analysis_query_intent(
    *,
    auth_context: AuthContext,
    raw_query: str,
    intent_label: str,
    gold_label: str | None,
) -> None:
    # 中文注释：当前语义层是 deterministic 规则映射，不产出概率；
    # telemetry 只记录可观测事实，失败时由底层 helper 降级，不改变查询结果。
    record_intent_classification(
        company_id=auth_context.company_id,
        raw_query=raw_query,
        intent_label=intent_label,
        confidence=1.0,
        gold_label=gold_label,
        role=auth_context.role.value,
        channel=auth_context.channel.value,
    )


def insert_analysis_query_log(
    *,
    store: AnalysisQueryStore,
    auth_context: AuthContext,
    question_raw: str,
    question_normalized: str,
    query_intent: str,
    sql_generated: str | None,
    sql_executed: str | None,
    sql_hash: str,
    guardrail_status: str,
    guardrail_flags: tuple[str, ...],
    execution_status: str,
    error_category: str | None,
    error_message: str | None,
    row_count: int,
    latency_ms: int,
    prompt_version: str,
    semantic_version: str,
) -> None:
    # 中文注释：审计日志是 NL2SQL 的高风险发布门禁。调用方会把写日志失败
    # 转成 error 响应，防止“SQL 已执行但不可追溯”的结果交付给用户。
    store.insert_log(
        AnalysisQueryLogPayload(
            company_id=auth_context.company_id,
            actor_id=auth_context.actor_id,
            role=auth_context.role.value,
            channel=auth_context.channel.value,
            question_raw=question_raw,
            question_normalized=question_normalized,
            query_intent=query_intent,
            sql_generated=sql_generated,
            sql_executed=sql_executed,
            sql_hash=sql_hash,
            guardrail_status=guardrail_status,
            guardrail_flags=guardrail_flags,
            execution_status=execution_status,
            error_category=error_category,
            error_message=error_message,
            row_count=row_count,
            latency_ms=latency_ms,
            prompt_version=prompt_version,
            semantic_version=semantic_version,
        )
    )
