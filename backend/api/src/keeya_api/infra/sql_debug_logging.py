from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, TypeGuard

from sqlalchemy import event
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

_ENGINE_MARKER_ATTR = "_keeya_sql_debug_logging_attached"
_MAX_SQL_LOG_CHARS = 4000
_PYFORMAT_BIND_RE = re.compile(r"%\(([^)]+)\)s")
_REQUEST_CONTEXT: ContextVar[SqlDebugRequestContext | None] = ContextVar(
    "keeya_sql_debug_request_context",
    default=None,
)


@dataclass(frozen=True)
class SqlDebugRequestContext:
    """SQL debug 日志的 HTTP 请求归因上下文。"""

    request_id: str
    path: str


def set_sql_debug_request_context(
    *,
    request_id: str,
    path: str,
) -> Token[SqlDebugRequestContext | None]:
    """绑定当前异步上下文的 SQL 请求归因信息。"""

    return _REQUEST_CONTEXT.set(SqlDebugRequestContext(request_id=request_id, path=path))


def reset_sql_debug_request_context(token: Token[SqlDebugRequestContext | None]) -> None:
    """恢复 SQL 请求归因上下文，避免跨请求串日志。"""

    _REQUEST_CONTEXT.reset(token)


def attach_sql_debug_logging(engine: Engine) -> Engine:
    """给 SQLAlchemy engine 绑定只打印 SQL 本体的调试日志监听器。"""

    if getattr(engine, _ENGINE_MARKER_ATTR, False):
        return engine

    # AI 编辑注释：这里刻意只保留“一行 SQL”日志。上一版 SQL debug 会额外打印
    # event_type、参数 JSON、rowcount、duration 等字段，在排查慢 SQL 时噪音过大；
    # 当前版本只把 DB driver statement 与参数值合成为可读 SQL，不再输出额外结构化字段。
    event.listen(engine, "before_cursor_execute", _log_executed_sql)
    setattr(engine, _ENGINE_MARKER_ATTR, True)
    return engine


def _log_executed_sql(
    conn: Any,
    cursor: Any,
    statement: str,
    parameters: object,
    context: Any,
    executemany: bool,
) -> None:
    logger.debug("this is debug info %s", _render_sql_debug_message(statement, parameters))


def _render_sql_debug_message(statement: str, parameters: object) -> str:
    sql = _render_sql_with_parameters(statement, parameters)
    request_context = _REQUEST_CONTEXT.get()
    if request_context is None:
        return sql
    # AI 编辑注释：这里仍然保持“一行 SQL 日志”，只在 SQL 前补 request_id/path。
    # 这些字段来自 FastAPI request 生命周期内的 contextvars，SQLAlchemy event
    # listener 不需要各个 repository 手工传参，也不会污染非 HTTP/worker 场景。
    return f"request_id={request_context.request_id} path={request_context.path} {sql}"


def _render_sql_with_parameters(statement: str, parameters: object) -> str:
    sql = _inline_sql_parameters(statement, parameters)
    return _normalize_sql(sql)


def _inline_sql_parameters(statement: str, parameters: object) -> str:
    if isinstance(parameters, Mapping):
        return _inline_named_parameters(statement, parameters)
    if _is_parameter_sequence(parameters):
        return _inline_positional_parameters(statement, parameters)
    return statement


def _inline_named_parameters(statement: str, parameters: Mapping[object, object]) -> str:
    def replace(match: re.Match[str]) -> str:
        parameter_name = match.group(1)
        if parameter_name not in parameters:
            return match.group(0)
        return _sql_literal(parameters[parameter_name])

    return _PYFORMAT_BIND_RE.sub(replace, statement)


def _inline_positional_parameters(statement: str, parameters: Sequence[object]) -> str:
    values = iter(parameters)
    output: list[str] = []
    for character in statement:
        if character != "?":
            output.append(character)
            continue
        try:
            output.append(_sql_literal(next(values)))
        except StopIteration:
            output.append(character)
    return "".join(output)


def _sql_literal(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float | Decimal):
        return str(value)
    if isinstance(value, datetime | date | time):
        return f"'{value.isoformat()}'"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"'<{type(value).__name__} {len(value)} bytes>'"
    escaped = str(value).replace("'", "''")
    return f"'{escaped}'"


def _is_parameter_sequence(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    )


def _normalize_sql(statement: str) -> str:
    normalized = " ".join(str(statement).split())
    if len(normalized) <= _MAX_SQL_LOG_CHARS:
        return normalized
    return f"{normalized[:_MAX_SQL_LOG_CHARS]}... [TRUNCATED]"
