"""Rename accounting_events primary key from id to event_id.

中文说明：
1. 真实初始化 SQL 与对外账务语义已经收敛到 `event_id`；
2. 但 Alembic/schema/runtime 里仍残留历史主键名 `id`，导致 fresh migration、
   metadata create_all 和正式 PostgreSQL 初始化脚本口径不一致；
3. 本 migration 同时承担 `20260423_0031 / 0032` 两条分支的合流职责，
   确保后续 heads 恢复为单头。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260423_0033"
down_revision = ("20260423_0031", "20260423_0032")
branch_labels = None
depends_on = None

_TABLE_NAME = "accounting_events"
_LEGACY_COLUMN_NAME = "id"
_TARGET_COLUMN_NAME = "event_id"


def _get_column_names() -> set[str]:
    """读取当前 accounting_events 列集合。

    中文注释：
    migration 需要兼容三类环境：
    1. 旧库：只有 `id`；
    2. 新库：已经是 `event_id`；
    3. 裁剪/半初始化测试库：表还不存在。
    因此这里先做显式探测，再决定是否执行 rename。
    """

    inspector = sa.inspect(op.get_bind())
    if _TABLE_NAME not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(_TABLE_NAME)}


def upgrade() -> None:
    """把 accounting_events 主键列统一重命名为 event_id。"""

    column_names = _get_column_names()
    if _TARGET_COLUMN_NAME in column_names or _LEGACY_COLUMN_NAME not in column_names:
        return

    bind = op.get_bind()
    if bind.dialect.name in {"postgresql", "sqlite"}:
        # 中文注释：
        # PostgreSQL / SQLite 都支持原生 `RENAME COLUMN`，直接改名可以最大化保留
        # 主键、索引和历史数据，不需要为了单列改名去整表重建。
        op.execute(
            sa.text(
                f"ALTER TABLE {_TABLE_NAME} "
                f"RENAME COLUMN {_LEGACY_COLUMN_NAME} TO {_TARGET_COLUMN_NAME}"
            )
        )
    else:
        with op.batch_alter_table(_TABLE_NAME) as batch_op:
            batch_op.alter_column(
                _LEGACY_COLUMN_NAME,
                new_column_name=_TARGET_COLUMN_NAME,
                existing_type=sa.String(length=64),
            )

    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                f"COMMENT ON COLUMN {_TABLE_NAME}.{_TARGET_COLUMN_NAME} IS '主键ID。'"
            )
        )


def downgrade() -> None:
    """把 event_id 回滚为历史列名 id。"""

    column_names = _get_column_names()
    if _LEGACY_COLUMN_NAME in column_names or _TARGET_COLUMN_NAME not in column_names:
        return

    bind = op.get_bind()
    if bind.dialect.name in {"postgresql", "sqlite"}:
        op.execute(
            sa.text(
                f"ALTER TABLE {_TABLE_NAME} "
                f"RENAME COLUMN {_TARGET_COLUMN_NAME} TO {_LEGACY_COLUMN_NAME}"
            )
        )
    else:
        with op.batch_alter_table(_TABLE_NAME) as batch_op:
            batch_op.alter_column(
                _TARGET_COLUMN_NAME,
                new_column_name=_LEGACY_COLUMN_NAME,
                existing_type=sa.String(length=64),
            )

    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(f"COMMENT ON COLUMN {_TABLE_NAME}.{_LEGACY_COLUMN_NAME} IS '主键ID。'")
        )
