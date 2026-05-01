"""Read-only telemetry cost aggregation store."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    cast,
    func,
    select,
)
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.engine import Connection

from keeya_api.infra.database import get_engine

TELEMETRY_TABLE_CANDIDATES: Final[tuple[str, ...]] = ("telemetry", "telemetry_events")
TELEMETRY_COST_QUANT: Final[Decimal] = Decimal("0.0000000001")


class TelemetryCostSourceUnavailableError(RuntimeError):
    """Raised when the runtime database has no readable telemetry cost source."""


@dataclass(frozen=True, slots=True)
class CompanyCostAggregationRow:
    company_id: str
    model: str
    total_token_in: int
    total_token_out: int
    total_cost_usd: Decimal


def list_company_cost_rows(
    *,
    company_id: str,
    days: int,
    now: datetime | None = None,
) -> list[CompanyCostAggregationRow]:
    """Aggregate telemetry rows with existing cost metadata for one company."""

    window_end = now or datetime.now(UTC)
    window_start = window_end - timedelta(days=days)
    with get_engine().begin() as connection:
        return list_company_cost_rows_in_connection(
            connection=connection,
            company_id=company_id,
            window_start=window_start,
            window_end=window_end,
        )


def list_company_cost_rows_in_connection(
    *,
    connection: Connection,
    company_id: str,
    window_start: datetime,
    window_end: datetime,
) -> list[CompanyCostAggregationRow]:
    """Run the read-only company/model cost aggregation query."""

    table, company_column_name = _resolve_telemetry_table(connection)
    metadata_column = table.c["metadata"]
    model_expression = func.coalesce(
        metadata_column["model_version"].as_string(),
        metadata_column["model"].as_string(),
    )
    token_in_expression = cast(metadata_column["token_in"].as_integer(), Integer)
    token_out_expression = cast(metadata_column["token_out"].as_integer(), Integer)
    cost_expression = cast(metadata_column["cost_usd"].as_string(), Numeric(20, 10))

    # 本查询只聚合已经写入 cost_usd 的新 telemetry，不对历史缺失
    # 成本字段的事件现算或补 0。这样遵守“不做历史回填”的边界，也避免
    # endpoint 把新旧成本口径混成一个看似完整的业务成本事实。
    statement = (
        select(
            table.c[company_column_name].label("company_id"),
            model_expression.label("model"),
            func.sum(token_in_expression).label("total_token_in"),
            func.sum(token_out_expression).label("total_token_out"),
            func.sum(cost_expression).label("total_cost_usd"),
        )
        .where(table.c[company_column_name] == company_id)
        .where(table.c["occurred_at"] >= window_start)
        .where(table.c["occurred_at"] <= window_end)
        .where(model_expression.is_not(None))
        .where(metadata_column["cost_usd"].as_string().is_not(None))
        .where(metadata_column["compat_alias_of"].as_string().is_(None))
        .group_by(table.c[company_column_name], model_expression)
        .order_by(model_expression.asc())
    )
    rows = connection.execute(statement).all()
    return [
        CompanyCostAggregationRow(
            company_id=str(row.company_id),
            model=str(row.model),
            total_token_in=int(row.total_token_in or 0),
            total_token_out=int(row.total_token_out or 0),
            total_cost_usd=_cost_decimal(row.total_cost_usd),
        )
        for row in rows
    ]


def _resolve_telemetry_table(connection: Connection) -> tuple[Table, str]:
    inspector = sqlalchemy_inspect(connection)
    table_names = set(inspector.get_table_names())
    for table_name in TELEMETRY_TABLE_CANDIDATES:
        if table_name not in table_names:
            continue
        column_names = {str(column["name"]) for column in inspector.get_columns(table_name)}
        company_column_name = _company_column_name(column_names)
        if (
            company_column_name is None
            or "occurred_at" not in column_names
            or "metadata" not in column_names
        ):
            continue
        # 这里只定义只读 descriptor，不绑定仓库 metadata，也不调用
        # create_all；生产 telemetry 表必须已由外部/既有链路提供，避免本任务
        # 越界新增 schema 或 migration。
        table = Table(
            table_name,
            MetaData(),
            Column(company_column_name, String(64)),
            Column("occurred_at", DateTime(timezone=True)),
            Column("metadata", JSON()),
        )
        return table, company_column_name
    raise TelemetryCostSourceUnavailableError("telemetry cost source is unavailable")


def _company_column_name(column_names: set[str]) -> str | None:
    if "company_id" in column_names:
        return "company_id"
    if "company_ref" in column_names:
        return "company_ref"
    return None


def _cost_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value.quantize(TELEMETRY_COST_QUANT)
    if value is None:
        return Decimal("0").quantize(TELEMETRY_COST_QUANT)
    return Decimal(str(value)).quantize(TELEMETRY_COST_QUANT)
