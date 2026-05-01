"""Analysis query store for controlled read-only execution and audit logs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from keeya_api.infra.database import get_engine
from migrations.schema import analysis_query_logs


@dataclass(frozen=True, slots=True)
class AnalysisQueryLogPayload:
    company_id: str
    actor_id: str
    role: str
    channel: str
    question_raw: str
    question_normalized: str
    query_intent: str
    sql_generated: str | None
    sql_executed: str | None
    sql_hash: str
    guardrail_status: str
    guardrail_flags: tuple[str, ...]
    execution_status: str
    error_category: str | None
    error_message: str | None
    row_count: int
    latency_ms: int
    prompt_version: str
    semantic_version: str


class AnalysisQueryStore:
    """受控查询的数据库访问层。

    应用服务负责 SQL 护栏和审计决策，本层只执行已经改写后的只读 SQL
    与日志落库。查询和日志使用独立事务，避免查询失败导致审计记录跟着回滚；但
    调用方仍会把日志写入失败视为链路错误，满足“无审计不成功”的高风险门禁。
    """

    def __init__(self, engine: Engine | None = None) -> None:
        self._engine = engine

    @property
    def engine(self) -> Engine:
        if self._engine is not None:
            return self._engine
        return get_engine()

    def execute_readonly_query(
        self,
        *,
        sql: str,
        parameters: Mapping[str, object],
    ) -> list[dict[str, object]]:
        """执行已通过 guardrail 的只读 SQL 并返回 JSON 友好的行数据。"""

        with self.engine.begin() as connection:
            if connection.dialect.name != "sqlite":
                # PostgreSQL 运行时增加数据库侧兜底，SQLite 测试环境不支持
                # `SET LOCAL`。这些设置不能替代 AST guardrail，只是防止运行时权限或
                # 超时配置漂移时扩大损害面。
                connection.exec_driver_sql("SET LOCAL statement_timeout = '5s'")
                connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            rows = connection.execute(text(sql), dict(parameters)).mappings().all()
            return [
                {
                    str(key): _to_jsonable_value(value)
                    for key, value in row.items()
                }
                for row in rows
            ]

    def insert_log(self, payload: AnalysisQueryLogPayload) -> None:
        """写入一次 nl_query 审计日志。"""

        with self.engine.begin() as connection:
            connection.execute(
                analysis_query_logs.insert().values(
                    id=str(uuid4()),
                    company_id=payload.company_id,
                    actor_id=payload.actor_id,
                    role=payload.role,
                    channel=payload.channel,
                    question_raw=payload.question_raw,
                    question_normalized=payload.question_normalized,
                    query_intent=payload.query_intent,
                    sql_generated=payload.sql_generated,
                    sql_executed=payload.sql_executed,
                    sql_hash=payload.sql_hash,
                    guardrail_status=payload.guardrail_status,
                    guardrail_flags=list(payload.guardrail_flags),
                    execution_status=payload.execution_status,
                    error_category=payload.error_category,
                    error_message=payload.error_message,
                    row_count=payload.row_count,
                    latency_ms=payload.latency_ms,
                    prompt_version=payload.prompt_version,
                    semantic_version=payload.semantic_version,
                )
            )

    def get_log_detail(
        self,
        *,
        company_id: str,
        query_id: str,
    ) -> dict[str, object] | None:
        """按公司+日志ID读取单条审计详情。

        审计日志读取必须附带 `company_id` 过滤，防止“已知 query_id”跨租户
        直接撞库读取。路由层再叠加 auth guard 后，形成“鉴权 + 租户条件”的双重收敛。
        """

        with self.engine.begin() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT
                      id,
                      company_id,
                      actor_id,
                      role,
                      channel,
                      question_raw,
                      question_normalized,
                      query_intent,
                      sql_generated,
                      sql_executed,
                      sql_hash,
                      guardrail_status,
                      guardrail_flags,
                      execution_status,
                      error_category,
                      error_message,
                      row_count,
                      latency_ms,
                      prompt_version,
                      semantic_version,
                      created_at
                    FROM analysis_query_logs
                    WHERE company_id = :company_id AND id = :query_id
                    """
                ),
                {"company_id": company_id, "query_id": query_id},
            ).mappings().first()
        if row is None:
            return None
        guardrail_flags = row.get("guardrail_flags")
        normalized_flags = (
            list(guardrail_flags)
            if isinstance(guardrail_flags, list)
            else []
        )
        return {
            "id": str(row["id"]),
            "company_id": str(row["company_id"]),
            "actor_id": str(row["actor_id"]),
            "role": str(row["role"]),
            "channel": str(row["channel"]),
            "question_raw": str(row["question_raw"]),
            "question_normalized": str(row["question_normalized"]),
            "query_intent": str(row["query_intent"]),
            "sql_generated": row["sql_generated"],
            "sql_executed": row["sql_executed"],
            "sql_hash": str(row["sql_hash"]),
            "guardrail_status": str(row["guardrail_status"]),
            "guardrail_flags": normalized_flags,
            "execution_status": str(row["execution_status"]),
            "error_category": row["error_category"],
            "error_message": row["error_message"],
            "row_count": int(row["row_count"]),
            "latency_ms": int(row["latency_ms"]),
            "prompt_version": str(row["prompt_version"]),
            "semantic_version": str(row["semantic_version"]),
            "created_at": _to_jsonable_value(row["created_at"]),
        }


def _to_jsonable_value(value: Any) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value
