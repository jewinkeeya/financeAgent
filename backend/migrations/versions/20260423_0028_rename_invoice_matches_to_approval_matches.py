"""Rename invoice-centric reconciliation match schema to approval-centric naming.

中文说明：
1. 当前正式对账主链路已经收敛为 `approval_tickets <-> transactions`；
2. 审批单关联了哪些票据证据，应继续回到 `approval_tickets.evidence_source_file_ids`
   与 OCR evidence resolver 读取；
3. 因此本 revision 只保留 `approval_transaction_matches` 里的审批单-流水真相，
   把旧 `invoice_id / evidence_invoice_id` 列彻底移除。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260423_0028"
down_revision = ("20260421_0025a", "20260421_0027")
branch_labels = None
depends_on = None


def _table_exists(table_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return table_name in inspector.get_table_names()


def _column_exists(*, table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def _drop_indexes_referencing_columns(*, table_name: str, column_names: tuple[str, ...]) -> None:
    """删除仍引用旧 invoice 列的索引，避免 batch recreate 时复用脏索引定义。"""

    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return
    for index in inspector.get_indexes(table_name):
        indexed_columns = tuple(index.get("column_names") or ())
        if any(column_name in indexed_columns for column_name in column_names):
            op.drop_index(index["name"], table_name=table_name)


def upgrade() -> None:
    """收敛匹配表到 approval-centric 命名。"""

    if _table_exists("invoice_transaction_matches") and not _table_exists(
        "approval_transaction_matches"
    ):
        # 中文注释：这里优先保留原表数据，只做 rename，不做 drop/create，
        # 避免把已有匹配留痕、审计引用和历史调试数据打散。
        op.rename_table("invoice_transaction_matches", "approval_transaction_matches")

    if not _table_exists("approval_transaction_matches"):
        return

    if _column_exists(
        table_name="approval_transaction_matches",
        column_name="invoice_id",
    ):
        # 中文注释：旧 `invoice_id` 会把“一张审批单可能对应多张票据”的事实压扁成
        # 单值外键，因此升级时直接删除，不再让匹配表承载证据归属语义。
        _drop_indexes_referencing_columns(
            table_name="approval_transaction_matches",
            column_names=("invoice_id",),
        )
        with op.batch_alter_table("approval_transaction_matches") as batch_op:
            batch_op.drop_column("invoice_id")

    if _column_exists(
        table_name="approval_transaction_matches",
        column_name="evidence_invoice_id",
    ):
        # 中文注释：上一轮本地设计曾短暂把票据证据落到单值 `evidence_invoice_id`，
        # 这里统一清理，保证最终 schema 回到“审批单-流水匹配真相”。
        _drop_indexes_referencing_columns(
            table_name="approval_transaction_matches",
            column_names=("evidence_invoice_id",),
        )
        with op.batch_alter_table("approval_transaction_matches") as batch_op:
            batch_op.drop_column("evidence_invoice_id")


def downgrade() -> None:
    """回退到旧 invoice-centric 命名。"""

    if not _table_exists("approval_transaction_matches"):
        return

    if _column_exists(
        table_name="approval_transaction_matches",
        column_name="invoice_id",
    ):
        return

    if not _column_exists(
        table_name="approval_transaction_matches",
        column_name="invoice_id",
    ):
        # 中文注释：升级后 invoice 维度已经被移出匹配表，降级时只能补回一个空列，
        # 供旧 schema 继续运行；审批证据归属真相仍留在 approval_tickets。
        with op.batch_alter_table("approval_transaction_matches") as batch_op:
            batch_op.add_column(
                sa.Column("invoice_id", sa.String(length=64), nullable=True),
            )

    if _table_exists("approval_transaction_matches") and not _table_exists(
        "invoice_transaction_matches"
    ):
        op.rename_table("approval_transaction_matches", "invoice_transaction_matches")
