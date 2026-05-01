"""Persist original uploaded source file names.

中文说明：
source_files.storage_key 继续由服务端 source_file_id 构造；本字段只保存用户上传
时的展示文件名，供下载、凭证列表和审批证据行使用。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260423_0029"
down_revision = ("20260422_0028", "20260423_0028")
branch_labels = None
depends_on = None

_TABLE_NAME = "source_files"
_COLUMN_NAME = "original_filename"


def _has_column(table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def upgrade() -> None:
    """Add nullable original filename display metadata."""

    if _has_column(_TABLE_NAME, _COLUMN_NAME):
        return
    op.add_column(
        _TABLE_NAME,
        sa.Column(_COLUMN_NAME, sa.String(length=255), nullable=True),
    )


def downgrade() -> None:
    """Remove original filename display metadata."""

    if not _has_column(_TABLE_NAME, _COLUMN_NAME):
        return
    op.drop_column(_TABLE_NAME, _COLUMN_NAME)
