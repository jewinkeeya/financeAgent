"""Add Posting Flow read indexes.

中文说明：
1. Posting Flow 列表页按公司、状态和业务对象批量读取 accounting_events、
   reconciliation_allocations 与 journal_entries；
2. 这些查询是只读 read model，不改变审批、对账或记账状态机语义；
3. 本 migration 只补复合索引，避免列表页在正式结果表上做宽范围扫描。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260501_0043"
down_revision = "20260501_0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为 Posting Flow 首屏批量读取补齐复合索引。"""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    _create_index_if_missing(
        inspector,
        "ix_accounting_events_company_status_event_type",
        "accounting_events",
        ["company_id", "status", "event_type"],
    )
    _create_index_if_missing(
        inspector,
        "ix_reconciliation_allocations_company_status_approval_ticket",
        "reconciliation_allocations",
        ["company_id", "status", "approval_ticket_id"],
    )
    _create_index_if_missing(
        inspector,
        "ix_reconciliation_allocations_company_status_source_object",
        "reconciliation_allocations",
        ["company_id", "status", "source_object_id"],
    )
    if _has_column(inspector, "journal_entries", "source_event_id"):
        _create_index_if_missing(
            inspector,
            "ix_journal_entries_company_status_source_event",
            "journal_entries",
            ["company_id", "status", "source_event_id"],
        )


def downgrade() -> None:
    """回滚本次只读性能索引。"""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name, index_name in (
        ("journal_entries", "ix_journal_entries_company_status_source_event"),
        (
            "reconciliation_allocations",
            "ix_reconciliation_allocations_company_status_source_object",
        ),
        (
            "reconciliation_allocations",
            "ix_reconciliation_allocations_company_status_approval_ticket",
        ),
        ("accounting_events", "ix_accounting_events_company_status_event_type"),
    ):
        if _has_index(inspector, table_name, index_name):
            op.drop_index(index_name, table_name=table_name)


def _create_index_if_missing(
    inspector: sa.Inspector,
    index_name: str,
    table_name: str,
    columns: list[str],
) -> None:
    if _has_index(inspector, table_name, index_name):
        return
    # AI 编辑注释：索引列顺序跟 Posting Flow read model 的 where 条件一致。
    # company_id 永远先收敛租户，其后才是状态和对象 ID，避免跨公司扫描正式结果表。
    op.create_index(index_name, table_name, columns)


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(index["name"] == index_name for index in inspector.get_indexes(table_name))


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))
