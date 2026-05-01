"""Repair approval_posting_links identity columns.

中文说明：
1. 当前代码与 `migrations.schema` 已经把 `approval_posting_links.id` 和
   `approval_posting_links.ticket_id` 收敛为字符串业务 ID；
2. 部分本地 PostgreSQL 库仍来自旧 SQL 初始化脚本，物理表里主键叫 `link_id`，
   `ticket_id` 是 BIGINT，并且缺少 Posting Flow 只读页需要的展示字段；
3. Posting Flow 会把该表与 `approval_tickets.id` 做 company-scoped join。若物理列
   仍是 BIGINT，PostgreSQL 会在 join 阶段报 `bigint = varchar`。

本 migration 只修正表结构和可恢复的旧 hash ticket id，不创建或修改任何记账结果。
"""

from __future__ import annotations

from hashlib import sha1

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20260501_0042"
down_revision = "20260430_0041"
branch_labels = None
depends_on = None

TABLE_NAME = "approval_posting_links"
APPROVAL_TABLE_NAME = "approval_tickets"
TEMP_TICKET_ID_COLUMN = "_keeya_ticket_id_text"
SUPPORTED_TICKET_TYPES = (
    "expense",
    "external_service_purchase",
    "vendor_payment",
    "reimbursement",
    "customer_collection",
    "revenue",
)
SUPPORTED_POSTING_STATUSES = (
    "not_started",
    "draft",
    "pending_posting",
    "partially_posted",
    "posted",
    "reversed",
)


def upgrade() -> None:
    """把旧 SQL 初始化形态修回当前审批单字符串主键模型。"""

    bind = op.get_bind()
    if not _table_exists(bind, TABLE_NAME):
        return

    _repair_ticket_id_column(bind)
    _repair_link_id_column(bind)
    _ensure_optional_read_model_columns(bind)
    _ensure_canonical_indexes_and_constraints(bind)


def downgrade() -> None:
    """保持 no-op，避免把已修复的字符串业务 ID 再降回错误 BIGINT。"""

    return


def _table_exists(bind: sa.engine.Connection, table_name: str) -> bool:
    return sa.inspect(bind).has_table(table_name)


def _columns(
    bind: sa.engine.Connection,
    table_name: str,
) -> dict[str, sa.engine.interfaces.ReflectedColumn]:
    return {str(column["name"]): column for column in sa.inspect(bind).get_columns(table_name)}


def _column_exists(bind: sa.engine.Connection, table_name: str, column_name: str) -> bool:
    return column_name in _columns(bind, table_name)


def _column_type_text(
    bind: sa.engine.Connection,
    table_name: str,
    column_name: str,
) -> str | None:
    column = _columns(bind, table_name).get(column_name)
    if column is None:
        return None
    return str(column["type"]).upper()


def _is_string_like_type(type_text: str | None) -> bool:
    if type_text is None:
        return True
    return "CHAR" in type_text or "TEXT" in type_text


def _quote(bind: sa.engine.Connection, identifier: str) -> str:
    return bind.dialect.identifier_preparer.quote(identifier)


def _stable_bigint(value: object) -> int:
    """复用 runtime 对旧 BIGINT posting 表的稳定映射算法。"""

    normalized = str(value)
    if normalized.isdigit():
        return int(normalized)
    digest = sha1(normalized.encode("utf-8"), usedforsecurity=False).digest()
    candidate = int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)
    return candidate or 1


def _repair_ticket_id_column(bind: sa.engine.Connection) -> None:
    """把 `ticket_id` 从旧 BIGINT 修回 `VARCHAR(64)` 并尽量恢复真实审批单 ID。"""

    if _is_string_like_type(_column_type_text(bind, TABLE_NAME, "ticket_id")):
        return

    if bind.dialect.name == "postgresql":
        _repair_postgresql_ticket_id_column(bind)
        return

    # AI 编辑注释：SQLite 测试库不严格区分 BIGINT/VARCHAR，但 migration smoke 会
    # 走完整 heads。这里用 batch alter 表达同一结构意图，避免非 PG 环境被旧类型挡住。
    with op.batch_alter_table(TABLE_NAME) as batch_op:
        batch_op.alter_column(
            "ticket_id",
            existing_type=sa.BigInteger(),
            type_=sa.String(length=64),
            existing_nullable=False,
        )


def _repair_postgresql_ticket_id_column(bind: sa.engine.Connection) -> None:
    """PostgreSQL 下恢复 BIGINT hash ticket id 后再修改列类型。"""

    quoted_table = _quote(bind, TABLE_NAME)
    quoted_temp_column = _quote(bind, TEMP_TICKET_ID_COLUMN)
    if not _column_exists(bind, TABLE_NAME, TEMP_TICKET_ID_COLUMN):
        op.execute(
            sa.text(
                f"ALTER TABLE {quoted_table} ADD COLUMN {quoted_temp_column} VARCHAR(64)"
            )
        )

    if _table_exists(bind, APPROVAL_TABLE_NAME):
        approval_rows = bind.execute(
            sa.text(
                f"""
                SELECT company_id, id
                FROM {_quote(bind, APPROVAL_TABLE_NAME)}
                """
            )
        ).mappings()
        legacy_map = {
            (str(row["company_id"]), _stable_bigint(row["id"])): str(row["id"])
            for row in approval_rows
        }
        link_id_column = "link_id" if _column_exists(bind, TABLE_NAME, "link_id") else "id"
        link_rows = bind.execute(
            sa.text(
                f"""
                SELECT {_quote(bind, link_id_column)} AS row_id, company_id, ticket_id
                FROM {quoted_table}
                """
            )
        ).mappings()
        # AI 编辑注释：旧 posting_store 曾把字符串审批单 ID hash 成 BIGINT 写入。
        # 这里只有在能通过同 company 的 approval_tickets 反查到原始 ID 时才恢复；
        # 未命中的行保留原始数字文本，避免迁移臆造不存在的审批单关系。
        for row in link_rows:
            restored_ticket_id = legacy_map.get((str(row["company_id"]), int(row["ticket_id"])))
            if restored_ticket_id is None:
                continue
            bind.execute(
                sa.text(
                    f"""
                    UPDATE {quoted_table}
                    SET {quoted_temp_column} = :restored_ticket_id
                    WHERE {_quote(bind, link_id_column)} = :row_id
                    """
                ),
                {
                    "restored_ticket_id": restored_ticket_id,
                    "row_id": row["row_id"],
                },
            )

    op.execute(
        sa.text(
            f"""
            ALTER TABLE {quoted_table}
                ALTER COLUMN ticket_id TYPE VARCHAR(64)
                USING COALESCE({quoted_temp_column}, ticket_id::text)
            """
        )
    )
    op.execute(sa.text(f"ALTER TABLE {quoted_table} DROP COLUMN {quoted_temp_column}"))


def _repair_link_id_column(bind: sa.engine.Connection) -> None:
    """把旧 `link_id BIGSERIAL` 主键列修正为当前 `id VARCHAR(64)`。"""

    has_link_id = _column_exists(bind, TABLE_NAME, "link_id")
    has_id = _column_exists(bind, TABLE_NAME, "id")
    if not has_link_id and has_id:
        _ensure_id_is_string(bind)
        return
    if not has_link_id or has_id:
        return

    if bind.dialect.name == "postgresql":
        quoted_table = _quote(bind, TABLE_NAME)
        op.execute(sa.text(f"ALTER TABLE {quoted_table} ALTER COLUMN link_id DROP DEFAULT"))
        op.execute(sa.text(f"ALTER TABLE {quoted_table} RENAME COLUMN link_id TO id"))
        op.execute(
            sa.text(
                f"""
                ALTER TABLE {quoted_table}
                    ALTER COLUMN id TYPE VARCHAR(64)
                    USING id::text
                """
            )
        )
        return

    with op.batch_alter_table(TABLE_NAME) as batch_op:
        batch_op.alter_column(
            "link_id",
            existing_type=sa.BigInteger(),
            new_column_name="id",
            type_=sa.String(length=64),
            existing_nullable=False,
        )


def _ensure_id_is_string(bind: sa.engine.Connection) -> None:
    """已有 `id` 但类型漂移时，也拉回字符串主键。"""

    if _is_string_like_type(_column_type_text(bind, TABLE_NAME, "id")):
        return
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                f"""
                ALTER TABLE {_quote(bind, TABLE_NAME)}
                    ALTER COLUMN id DROP DEFAULT,
                    ALTER COLUMN id TYPE VARCHAR(64) USING id::text
                """
            )
        )
        return
    with op.batch_alter_table(TABLE_NAME) as batch_op:
        batch_op.alter_column(
            "id",
            existing_type=sa.BigInteger(),
            type_=sa.String(length=64),
            existing_nullable=False,
        )


def _ensure_optional_read_model_columns(bind: sa.engine.Connection) -> None:
    """补齐 Posting Flow read model 会读取的桥接展示字段。"""

    if not _column_exists(bind, TABLE_NAME, "payment_execution_ref"):
        op.add_column(
            TABLE_NAME,
            sa.Column("payment_execution_ref", sa.String(length=128), nullable=True),
        )
    if not _column_exists(bind, TABLE_NAME, "payment_export_batch_no"):
        op.add_column(
            TABLE_NAME,
            sa.Column("payment_export_batch_no", sa.String(length=128), nullable=True),
        )
    if not _column_exists(bind, TABLE_NAME, "approval_display_ref"):
        op.add_column(
            TABLE_NAME,
            sa.Column("approval_display_ref", sa.String(length=255), nullable=True),
        )
    if not _column_exists(bind, TABLE_NAME, "bank_reference_json"):
        json_type = postgresql.JSONB() if bind.dialect.name == "postgresql" else sa.JSON()
        op.add_column(TABLE_NAME, sa.Column("bank_reference_json", json_type, nullable=True))


def _ensure_canonical_indexes_and_constraints(bind: sa.engine.Connection) -> None:
    """补齐当前 schema 需要的唯一约束、check 与常用索引。"""

    if bind.dialect.name == "postgresql":
        _ensure_postgresql_check(
            bind,
            name="approval_posting_links_ticket_type_check",
            rule=(
                "ticket_type IN ("
                + ", ".join(f"'{value}'" for value in SUPPORTED_TICKET_TYPES)
                + ")"
            ),
        )
        _ensure_postgresql_check(
            bind,
            name="approval_posting_links_posting_status_check",
            rule=(
                "posting_status IN ("
                + ", ".join(f"'{value}'" for value in SUPPORTED_POSTING_STATUSES)
                + ")"
            ),
        )
        op.execute(
            sa.text(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS uq_approval_posting_links_ticket
                    ON approval_posting_links (company_id, ticket_id, ticket_type)
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE INDEX IF NOT EXISTS ix_approval_posting_links_ticket_id
                    ON approval_posting_links (ticket_id)
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE INDEX IF NOT EXISTS idx_approval_posting_links_company_ticket
                    ON approval_posting_links (company_id, ticket_type, ticket_id)
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE INDEX IF NOT EXISTS idx_approval_posting_links_company_status
                    ON approval_posting_links (company_id, posting_status, updated_at DESC)
                """
            )
        )


def _ensure_postgresql_check(
    bind: sa.engine.Connection,
    *,
    name: str,
    rule: str,
) -> None:
    existing = bind.execute(
        sa.text(
            """
            SELECT 1
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = current_schema()
              AND t.relname = :table_name
              AND c.conname = :constraint_name
            """
        ),
        {"table_name": TABLE_NAME, "constraint_name": name},
    ).scalar_one_or_none()
    if existing is not None:
        return
    op.create_check_constraint(name, TABLE_NAME, rule)
