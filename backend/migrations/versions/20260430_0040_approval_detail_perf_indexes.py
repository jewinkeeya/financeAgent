"""Add approval detail read-path composite indexes.

中文说明：
审批详情页按 `company_id + ticket_id` 读取动作日志和规则命中，并按时间与主键排序。
单列索引会让 PostgreSQL 再做 BitmapAnd 和 Sort；这里补齐复合索引，稳定详情首屏读路径。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260430_0040"
down_revision = "20260430_0039"
branch_labels = None
depends_on = None

_INDEX_DEFINITIONS: tuple[tuple[str, str, list[str]], ...] = (
    (
        "ix_approval_action_logs_company_ticket_acted_id",
        "approval_action_logs",
        ["company_id", "ticket_id", "acted_at", "id"],
    ),
    (
        "ix_approval_rule_hits_company_ticket_created_id",
        "approval_rule_hits",
        ["company_id", "ticket_id", "created_at", "id"],
    ),
)


def _has_index(table_name: str, index_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(index["name"] == index_name for index in inspector.get_indexes(table_name))


def upgrade() -> None:
    """为审批详情读路径补齐复合索引。"""

    for index_name, table_name, columns in _INDEX_DEFINITIONS:
        if _has_index(table_name, index_name):
            continue
        op.create_index(index_name, table_name, columns, unique=False)


def downgrade() -> None:
    """移除审批详情读路径复合索引。"""

    for index_name, table_name, _columns in reversed(_INDEX_DEFINITIONS):
        if not _has_index(table_name, index_name):
            continue
        op.drop_index(index_name, table_name=table_name)
