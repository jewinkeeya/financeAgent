"""Expand chat session_ref for Teams Bot conversation references.

迁移边界：
1. 只把 `chat_sessions.session_ref` 从 128 扩到 136；
2. 不改变聊天归档表主键、唯一约束或消息表结构；
3. Teams Bot 运行时会把已校验 conversationId 写入该列，thread 仍由应用层固定。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# 中文注释：原先该脚本误与 `normalize_role_aliases` 共用同一个 revision id，
# 会触发 Alembic “Revision ... is present more than once” 并导致 head 解析失败。
# 这里改为独立 revision，后续通过 merge revision 合流两条分支。
revision = "20260421_0025a"
down_revision = "20260421_0024"
branch_labels = None
depends_on = None

TABLE_NAME = "chat_sessions"
COLUMN_NAME = "session_ref"


def _has_column(table_name: str, column_name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def upgrade() -> None:
    """Expand Teams Bot session reference storage."""

    if not _has_column(TABLE_NAME, COLUMN_NAME):
        return

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(TABLE_NAME, recreate="always") as batch_op:
            batch_op.alter_column(
                COLUMN_NAME,
                existing_type=sa.String(length=128),
                type_=sa.String(length=136),
                existing_nullable=True,
            )
        return

    op.alter_column(
        TABLE_NAME,
        COLUMN_NAME,
        existing_type=sa.String(length=128),
        type_=sa.String(length=136),
        existing_nullable=True,
    )


def downgrade() -> None:
    """Restore the previous session_ref length."""

    if not _has_column(TABLE_NAME, COLUMN_NAME):
        return

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(TABLE_NAME, recreate="always") as batch_op:
            batch_op.alter_column(
                COLUMN_NAME,
                existing_type=sa.String(length=136),
                type_=sa.String(length=128),
                existing_nullable=True,
            )
        return

    op.alter_column(
        TABLE_NAME,
        COLUMN_NAME,
        existing_type=sa.String(length=136),
        type_=sa.String(length=128),
        existing_nullable=True,
    )
