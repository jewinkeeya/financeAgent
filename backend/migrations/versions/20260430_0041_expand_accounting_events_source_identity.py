"""Expand accounting_events source identity for voucher and clearing events.

中文说明：
1. 09.05 状态机要求 recognition 可以追溯到审批单或审批单下的凭证行，
   settlement 必须追溯到 confirmed allocation group；
2. 历史 SQL/init 库把 `source_type` 限制为四值，并把 `source_id` 当数字 ID，
   会把 `approval_voucher`、`allocation_group` 这类正式业务源挡在数据库外；
3. 本 migration 统一 `source_id` 为字符串，并把 `source_type` check 扩展到
   当前 posting 语义需要的六值集合。
"""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from alembic import op

revision = "20260430_0041"
down_revision = "20260430_0040"
branch_labels = None
depends_on = None

_TABLE_NAME = "accounting_events"
_SOURCE_FILES_TABLE_NAME = "source_files"
_SOURCE_FILES_ORIGINAL_FILENAME_COLUMN = "original_filename"
_SOURCE_TYPE_CONSTRAINT = "accounting_events_source_type_check"
_CURRENT_SOURCE_TYPES = (
    "approval_ticket",
    "approval_voucher",
    "bank_transaction",
    "allocation_group",
    "manual_adjustment",
    "close_run",
)
_LEGACY_SOURCE_TYPES = (
    "approval_ticket",
    "bank_transaction",
    "manual_adjustment",
    "close_run",
)
_CURRENT_SOURCE_TYPE_RULE = (
    "source_type IN ("
    "'approval_ticket', "
    "'approval_voucher', "
    "'bank_transaction', "
    "'allocation_group', "
    "'manual_adjustment', "
    "'close_run'"
    ")"
)
_LEGACY_SOURCE_TYPE_RULE = (
    "source_type IN ("
    "'approval_ticket', "
    "'bank_transaction', "
    "'manual_adjustment', "
    "'close_run'"
    ")"
)


def upgrade() -> None:
    """升级 source identity，允许凭证级 recognition 与 allocation group settlement。"""

    bind = op.get_bind()
    _repair_source_files_original_filename_drift(bind)
    if not _table_exists(bind, _TABLE_NAME):
        return
    _ensure_source_id_is_string(bind)
    _drop_source_type_check_if_present()
    _normalize_folded_source_types(bind)
    _assert_source_types_allowed(bind, allowed=_CURRENT_SOURCE_TYPES)
    _replace_source_type_check(rule=_CURRENT_SOURCE_TYPE_RULE)


def downgrade() -> None:
    """保守折回旧四值 source_type；无法无损恢复时 fail-fast。"""

    bind = op.get_bind()
    if not _table_exists(bind, _TABLE_NAME):
        return
    _drop_source_type_check_if_present()
    _fold_source_types_for_downgrade(bind)
    _assert_source_types_allowed(bind, allowed=_LEGACY_SOURCE_TYPES)
    _replace_source_type_check(rule=_LEGACY_SOURCE_TYPE_RULE)
    _downgrade_source_id_to_numeric_when_safe(bind)


def _table_exists(bind: sa.engine.Connection, table_name: str) -> bool:
    inspector = sa.inspect(bind)
    return table_name in inspector.get_table_names()


def _source_id_type_name(bind: sa.engine.Connection) -> str | None:
    inspector = sa.inspect(bind)
    for column in inspector.get_columns(_TABLE_NAME):
        if column.get("name") == "source_id":
            return str(column.get("type") or "").lower()
    return None


def _column_exists(
    bind: sa.engine.Connection,
    *,
    table_name: str,
    column_name: str,
) -> bool:
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return False
    return any(column.get("name") == column_name for column in inspector.get_columns(table_name))


def _repair_source_files_original_filename_drift(bind: sa.engine.Connection) -> None:
    """补齐已 stamp 但物理列缺失的 `source_files.original_filename`。

    AI 编辑注释：
    历史库可能已经把 Alembic revision 标记推进到 `20260423_0029/0030/0031`，
    但实际表结构没有 `source_files.original_filename`。由于这些历史 revision
    不会再次执行，新的 head migration 需要继续承担一次前向修复，保证
    `upgrade heads` 后 `source_files` 与 `schema.py`、初始化 SQL 的正式模型一致。
    """

    if _column_exists(
        bind,
        table_name=_SOURCE_FILES_TABLE_NAME,
        column_name=_SOURCE_FILES_ORIGINAL_FILENAME_COLUMN,
    ):
        return
    op.add_column(
        _SOURCE_FILES_TABLE_NAME,
        sa.Column(
            _SOURCE_FILES_ORIGINAL_FILENAME_COLUMN,
            sa.String(length=255),
            nullable=True,
        ),
    )


def _ensure_source_id_is_string(bind: sa.engine.Connection) -> None:
    """把旧 bigint/numeric source_id 升级成字符串业务 ID。

    AI 编辑注释：
    `source_id` 现在表达的是 source_type 对应对象的稳定业务 ID，不再是单一
    数字外键。这里先完成类型升级，再更新 `allocation_group_id/source_line_id`，
    避免 PostgreSQL 在写入字符串 source_id 时被旧 bigint 类型挡住。
    """

    type_name = _source_id_type_name(bind)
    if type_name is None:
        raise RuntimeError("accounting_events.source_id column not found")
    if any(marker in type_name for marker in ("char", "text", "string")):
        return
    if any(marker in type_name for marker in ("int", "numeric", "decimal")):
        if bind.dialect.name == "postgresql":
            op.execute(
                sa.text(
                    "ALTER TABLE accounting_events "
                    "ALTER COLUMN source_id TYPE VARCHAR(64) "
                    "USING source_id::text"
                )
            )
        elif bind.dialect.name == "sqlite":
            _rebuild_sqlite_accounting_events_with_source_id_string()
        else:
            raise RuntimeError(
                "cannot auto-convert accounting_events.source_id type "
                f"for dialect {bind.dialect.name}: {type_name}"
            )
        return
    raise RuntimeError(f"unsupported accounting_events.source_id type: {type_name}")


def _normalize_folded_source_types(bind: sa.engine.Connection) -> None:
    """把历史折叠到 bank_transaction 的事件恢复为真实 source_type。"""

    allocation_group_expr = _json_text_expr(bind, "allocation_group_id")
    source_line_expr = _json_text_expr(bind, "source_line_id")
    ticket_expr = _json_text_expr(bind, "ticket_id")
    # AI 编辑注释：settlement/customer_collection 的 source 应该是 allocation group。
    # 历史库为了绕旧 check 把它们写成 bank_transaction；这里按 frozen payload
    # 恢复 source_type/source_id，确保清账事件可从总账追溯回金额分摊真相源。
    bind.execute(
        sa.text(
            f"""
            UPDATE accounting_events
               SET source_type = 'allocation_group',
                   source_id = CAST({allocation_group_expr} AS VARCHAR(64))
             WHERE source_type = 'bank_transaction'
               AND event_type IN (
                    'employee_reimbursement_settlement',
                    'supplier_settlement',
                    'customer_collection'
               )
               AND {allocation_group_expr} IS NOT NULL
               AND CAST({allocation_group_expr} AS VARCHAR(64)) <> ''
            """
        )
    )
    # AI 编辑注释：凭证级 recognition 的 source 是审批单下的 source_line。
    # 如果 source_line 与整张审批单不同，就必须恢复为 approval_voucher，
    # 防止后续 open item 只能看到审批单整单、看不到凭证级科目和金额。
    bind.execute(
        sa.text(
            f"""
            UPDATE accounting_events
               SET source_type = 'approval_voucher',
                   source_id = CAST({source_line_expr} AS VARCHAR(64))
             WHERE event_type IN (
                    'employee_reimbursement_recognition',
                    'expense_recognition',
                    'revenue_recognition'
               )
               AND {source_line_expr} IS NOT NULL
               AND CAST({source_line_expr} AS VARCHAR(64)) <> ''
               AND (
                    {ticket_expr} IS NULL
                    OR CAST({source_line_expr} AS VARCHAR(64)) <> CAST({ticket_expr} AS VARCHAR(64))
               )
            """
        )
    )


def _fold_source_types_for_downgrade(bind: sa.engine.Connection) -> None:
    """把新 source_type 折回旧四值集合；缺少恢复锚点时阻断。"""

    bank_transaction_expr = _bank_transaction_id_expr(bind)
    ticket_expr = _json_text_expr(bind, "ticket_id")
    missing_bank_rows = bind.execute(
        sa.text(
            f"""
            SELECT event_id, event_type, source_type, source_id
              FROM accounting_events
             WHERE source_type = 'allocation_group'
               AND (
                    {bank_transaction_expr} IS NULL
                    OR CAST({bank_transaction_expr} AS VARCHAR(64)) = ''
               )
             LIMIT 10
            """
        )
    ).mappings().all()
    if missing_bank_rows:
        raise RuntimeError(
            "cannot downgrade allocation_group source_type without bank transaction refs: "
            f"{[dict(row) for row in missing_bank_rows]}"
        )
    missing_ticket_rows = bind.execute(
        sa.text(
            f"""
            SELECT event_id, event_type, source_type, source_id
              FROM accounting_events
             WHERE source_type = 'approval_voucher'
               AND ({ticket_expr} IS NULL OR CAST({ticket_expr} AS VARCHAR(64)) = '')
             LIMIT 10
            """
        )
    ).mappings().all()
    if missing_ticket_rows:
        raise RuntimeError(
            "cannot downgrade approval_voucher source_type without ticket refs: "
            f"{[dict(row) for row in missing_ticket_rows]}"
        )
    bind.execute(
        sa.text(
            f"""
            UPDATE accounting_events
               SET source_type = 'bank_transaction',
                   source_id = CAST({bank_transaction_expr} AS VARCHAR(64))
             WHERE source_type = 'allocation_group'
            """
        )
    )
    bind.execute(
        sa.text(
            f"""
            UPDATE accounting_events
               SET source_type = 'approval_ticket',
                   source_id = CAST({ticket_expr} AS VARCHAR(64))
             WHERE source_type = 'approval_voucher'
            """
        )
    )


def _assert_source_types_allowed(
    bind: sa.engine.Connection,
    *,
    allowed: Iterable[str],
) -> None:
    allowed_values = ", ".join(f"'{item}'" for item in allowed)
    rows = bind.execute(
        sa.text(
            f"""
            SELECT event_id, event_type, source_type, source_id
              FROM accounting_events
             WHERE source_type NOT IN ({allowed_values})
             LIMIT 10
            """
        )
    ).mappings().all()
    if rows:
        raise RuntimeError(
            "accounting_events.source_type has unsupported values: "
            f"{[dict(row) for row in rows]}"
        )


def _replace_source_type_check(*, rule: str) -> None:
    """替换 source_type check，SQLite 通过 batch rebuild 保留既有数据。"""

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(_TABLE_NAME, recreate="always") as batch_op:
            if _check_exists(bind, _SOURCE_TYPE_CONSTRAINT):
                batch_op.drop_constraint(_SOURCE_TYPE_CONSTRAINT, type_="check")
            batch_op.create_check_constraint(_SOURCE_TYPE_CONSTRAINT, rule)
        return
    _drop_source_type_check_if_present()
    op.execute(
        sa.text(
            f"ALTER TABLE {_TABLE_NAME} "
            f"ADD CONSTRAINT {_SOURCE_TYPE_CONSTRAINT} CHECK ({rule})"
        )
    )


def _drop_source_type_check_if_present() -> None:
    bind = op.get_bind()
    if not _check_exists(bind, _SOURCE_TYPE_CONSTRAINT):
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(_TABLE_NAME, recreate="always") as batch_op:
            batch_op.drop_constraint(_SOURCE_TYPE_CONSTRAINT, type_="check")
        return
    op.execute(
        sa.text(
            f"ALTER TABLE {_TABLE_NAME} "
            f"DROP CONSTRAINT IF EXISTS {_SOURCE_TYPE_CONSTRAINT}"
        )
    )


def _check_exists(bind: sa.engine.Connection, constraint_name: str) -> bool:
    inspector = sa.inspect(bind)
    for check in inspector.get_check_constraints(_TABLE_NAME):
        if check.get("name") == constraint_name:
            return True
    return False


def _json_text_expr(bind: sa.engine.Connection, field_name: str) -> str:
    if bind.dialect.name == "postgresql":
        return f"payload_json ->> '{field_name}'"
    return f"json_extract(payload_json, '$.{field_name}')"


def _bank_transaction_id_expr(bind: sa.engine.Connection) -> str:
    if bind.dialect.name == "postgresql":
        return (
            "COALESCE("
            "payload_json ->> 'transaction_id', "
            "payload_json -> 'bank_transaction_ids' ->> 0"
            ")"
        )
    return (
        "COALESCE("
        "json_extract(payload_json, '$.transaction_id'), "
        "json_extract(payload_json, '$.bank_transaction_ids[0]')"
        ")"
    )


def _rebuild_sqlite_accounting_events_with_source_id_string() -> None:
    """SQLite 无法原地 ALTER 列类型，使用 batch rebuild 改成 VARCHAR(64)。"""

    with op.batch_alter_table(_TABLE_NAME, recreate="always") as batch_op:
        batch_op.alter_column(
            "source_id",
            existing_type=sa.BigInteger(),
            type_=sa.String(length=64),
            existing_nullable=False,
        )


def _downgrade_source_id_to_numeric_when_safe(bind: sa.engine.Connection) -> None:
    """仅在所有 source_id 都可无损转数字时，才允许 PostgreSQL 回退旧 bigint。"""

    if bind.dialect.name != "postgresql":
        return
    type_name = _source_id_type_name(bind) or ""
    if not any(marker in type_name for marker in ("char", "text", "string")):
        return
    non_numeric_row = bind.execute(
        sa.text(
            """
            SELECT event_id, source_type, source_id
              FROM accounting_events
             WHERE source_id !~ '^[0-9]+$'
             LIMIT 1
            """
        )
    ).mappings().first()
    if non_numeric_row is not None:
        raise RuntimeError(
            "cannot downgrade accounting_events.source_id to BIGINT while "
            f"non-numeric ids exist: {dict(non_numeric_row)}"
        )
    op.execute(
        sa.text(
            "ALTER TABLE accounting_events "
            "ALTER COLUMN source_id TYPE BIGINT "
            "USING source_id::bigint"
        )
    )
