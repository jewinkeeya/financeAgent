#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

DEFAULT_SCHEMA: Final[str] = "public"
DEFAULT_OUTPUT: Final[str] = "output/all-tables-inline-comment-onlyRead.sql"


def _resolve_database_url() -> str:
    explicit_url = os.getenv("KEEYA_DATABASE_URL", "").strip()
    if explicit_url:
        return explicit_url
    host = os.getenv("KEEYA_DB_HOST", "").strip()
    port = os.getenv("KEEYA_DB_PORT", "5432").strip()
    db_name = os.getenv("KEEYA_DB_NAME", "").strip()
    user = os.getenv("KEEYA_DB_USER", "").strip()
    password = os.getenv("KEEYA_DB_PASSWORD", "").strip()
    missing = [
        key
        for key, value in (
            ("KEEYA_DB_HOST", host),
            ("KEEYA_DB_NAME", db_name),
            ("KEEYA_DB_USER", user),
            ("KEEYA_DB_PASSWORD", password),
        )
        if not value
    ]
    if missing:
        missing_text = ", ".join(missing)
        raise SystemExit(f"missing database env vars: {missing_text}")
    return f"postgresql+psycopg://{user}:{password}@{host}:{port}/{db_name}"


def _escape_sql_comment(comment: str) -> str:
    return comment.replace("'", "\\'")


def _load_table_names(connection: Connection, *, schema: str) -> tuple[str, ...]:
    """读取 schema 下所有普通表名（含分区根表），用于“全量导出”入口。"""

    statement = text(
        """
        SELECT c.relname AS table_name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema_name
          AND c.relkind IN ('r', 'p')
        ORDER BY c.relname
        """
    )
    rows = connection.execute(statement, {"schema_name": schema}).scalars()
    return tuple(str(table_name) for table_name in rows)


def _load_table_comment(connection: Connection, *, schema: str, table: str) -> str | None:
    statement = text(
        """
        SELECT obj_description(c.oid, 'pg_class') AS table_comment
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema_name
          AND c.relname = :table_name
          AND c.relkind IN ('r', 'p')
        """
    )
    return connection.execute(
        statement,
        {"schema_name": schema, "table_name": table},
    ).scalar_one_or_none()


def _load_columns(
    connection: Connection,
    *,
    schema: str,
    table: str,
) -> list[dict[str, object]]:
    statement = text(
        """
        SELECT
            a.attname AS column_name,
            format_type(a.atttypid, a.atttypmod) AS data_type,
            a.attnotnull AS is_not_null,
            pg_get_expr(ad.adbin, ad.adrelid) AS default_expr,
            col_description(c.oid, a.attnum) AS column_comment,
            EXISTS (
                SELECT 1
                FROM pg_index i
                WHERE i.indrelid = c.oid
                  AND i.indisprimary
                  AND a.attnum = ANY (i.indkey)
            ) AS is_primary_key
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_attribute a ON a.attrelid = c.oid
        LEFT JOIN pg_attrdef ad ON ad.adrelid = c.oid AND ad.adnum = a.attnum
        WHERE n.nspname = :schema_name
          AND c.relname = :table_name
          AND c.relkind IN ('r', 'p')
          AND a.attnum > 0
          AND NOT a.attisdropped
        ORDER BY a.attnum
        """
    )
    rows = connection.execute(
        statement,
        {"schema_name": schema, "table_name": table},
    ).mappings()
    return [dict(row) for row in rows]


def _render_table_preview(
    *,
    schema: str,
    table: str,
    table_comment: str | None,
    columns: list[dict[str, object]],
) -> str:
    lines: list[str] = []
    # 这里输出的是“便于人工对照的展示版 DDL”，目的是把字段类型与注释合并在一行。
    # 注意：其中 `comment '...'` 是展示语法，不是 PostgreSQL 可执行语法。
    if table_comment:
        lines.append(f"-- 表注释: {table_comment}")
    lines.append(f'CREATE TABLE "{schema}"."{table}" (')
    for index, column in enumerate(columns):
        column_name = str(column["column_name"])
        data_type = str(column["data_type"])
        not_null = bool(column["is_not_null"])
        default_expr = column["default_expr"]
        is_primary_key = bool(column["is_primary_key"])
        column_comment = (column["column_comment"] or "").strip()

        definition = f'  "{column_name}" {data_type}'
        if not_null:
            definition += " NOT NULL"
        if default_expr:
            definition += f" DEFAULT {default_expr}"
        if is_primary_key:
            definition += " PRIMARY KEY"
        if column_comment:
            definition += f" comment '{_escape_sql_comment(column_comment)}'"
        if index != len(columns) - 1:
            definition += ","
        lines.append(definition)
    lines.append(");")
    return "\n".join(lines)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "导出 PostgreSQL 表结构的行内注释预览版 DDL（仅用于人工对照，非可执行 SQL）。"
        )
    )
    parser.add_argument(
        "--schema",
        default=DEFAULT_SCHEMA,
        help="目标 schema，默认 public。",
    )
    parser.add_argument(
        "--tables",
        default="",
        help="逗号分隔的表名列表；留空时导出 schema 下全部表。",
    )
    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT,
        help="输出文件路径（相对 backend 目录）。",
    )
    return parser.parse_args()


def _normalize_tables(tables: Sequence[str] | None) -> tuple[str, ...] | None:
    """清洗手动传入的表名列表，并去掉重复项。"""

    if tables is None:
        return None
    normalized = tuple(
        dict.fromkeys(table_name.strip() for table_name in tables if table_name.strip())
    )
    return normalized or None


def export_inline_comment_preview(
    connection: Connection,
    *,
    schema: str = DEFAULT_SCHEMA,
    output: str | Path = DEFAULT_OUTPUT,
    tables: Sequence[str] | None = None,
) -> Path:
    """导出行内注释展示版 DDL。

    中文注释：
    - 这里是“展示版”导出，不是 PostgreSQL 可直接执行的建表 SQL；
    - 默认导出指定 schema 下全部表，避免每次迁移后手工维护表名单；
    - 也支持通过 `tables` 显式指定局部表，便于开发阶段快速对照。
    """

    if connection.dialect.name != "postgresql":
        raise ValueError("inline comment preview export only supports postgresql")

    normalized_tables = _normalize_tables(tables)
    selected_tables = normalized_tables or _load_table_names(connection, schema=schema)
    if not selected_tables:
        raise ValueError(f"no tables found in schema: {schema}")

    rendered_blocks: list[str] = [
        "-- Auto generated by scripts/export_inline_comment_ddl.py",
        "-- 说明：本文件用于“字段名/类型/注释”同屏对照，不作为 PostgreSQL 可执行 DDL。",
        "",
    ]

    for table_index, table in enumerate(selected_tables, start=1):
        # 中文注释：为每个表增加顺序编号，便于评审时按“表N”快速定位和对照。
        rendered_blocks.append(f"# 表{table_index}: {schema}.{table}")
        table_comment = _load_table_comment(connection, schema=schema, table=table)
        columns = _load_columns(connection, schema=schema, table=table)
        if not columns:
            rendered_blocks.append(f"-- skip: {schema}.{table} not found")
            rendered_blocks.append("")
            continue
        rendered_blocks.append(
            _render_table_preview(
                schema=schema,
                table=table,
                table_comment=table_comment,
                columns=columns,
            )
        )
        rendered_blocks.append("")

    backend_dir = Path(__file__).resolve().parents[1]
    output_path = Path(output)
    if not output_path.is_absolute():
        output_path = (backend_dir / output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(rendered_blocks), encoding="utf-8")
    return output_path


def main() -> None:
    args = _parse_args()
    tables = _normalize_tables(str(args.tables).split(","))

    database_url = _resolve_database_url()
    engine = create_engine(database_url)
    with engine.connect() as connection:
        output_path = export_inline_comment_preview(
            connection,
            schema=str(args.schema),
            output=str(args.output),
            tables=tables,
        )
    print(output_path)


if __name__ == "__main__":
    main()
