"""Add payment_export_batch_no to approval_posting_links.

PRD16 要求 approval_posting_links 保存付款导出批次号，以便把付款清单与
posting bridge 做一跳追溯。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260420_0022"
down_revision = "20260418_0021"
branch_labels = None
depends_on = None

TABLE_NAME = "approval_posting_links"
COLUMN_NAME = "payment_export_batch_no"


def _has_column(*, table_name: str, column_name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return False
    return column_name in {column["name"] for column in inspector.get_columns(table_name)}


def upgrade() -> None:
    if _has_column(table_name=TABLE_NAME, column_name=COLUMN_NAME):
        return
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # 中文注释：SQLite 通过 batch_alter_table 保持和现有 migration 套件
        # 的 upgrade/downgrade 验证口径一致，避免 ALTER TABLE 差异造成假阳性。
        with op.batch_alter_table(TABLE_NAME, recreate="always") as batch_op:
            batch_op.add_column(sa.Column(COLUMN_NAME, sa.String(length=128), nullable=True))
        return
    op.add_column(TABLE_NAME, sa.Column(COLUMN_NAME, sa.String(length=128), nullable=True))


def downgrade() -> None:
    if not _has_column(table_name=TABLE_NAME, column_name=COLUMN_NAME):
        return
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table(TABLE_NAME, recreate="always") as batch_op:
            batch_op.drop_column(COLUMN_NAME)
        return
    op.drop_column(TABLE_NAME, COLUMN_NAME)
