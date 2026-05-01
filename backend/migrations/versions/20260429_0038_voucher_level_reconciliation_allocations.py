"""Add voucher-level reconciliation allocation fields.

中文说明：
1. `reconciliation_allocations` 从审批单级分摊升级为凭证级分摊；
2. `source_line_id` 表达审批单下的具体凭证行，旧数据一次性回填为审批单 ID；
3. `allocated_pcg_code` 冻结该凭证行最终用于过账的科目，避免同一审批单多凭证被压成单一科目。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260429_0038"
down_revision = "20260427_0037"
branch_labels = None
depends_on = None


def _has_column(table_name: str, column_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def _has_unique(table_name: str, constraint_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(
        constraint["name"] == constraint_name
        for constraint in inspector.get_unique_constraints(table_name)
    )


def _has_index(table_name: str, index_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(index["name"] == index_name for index in inspector.get_indexes(table_name))


def _has_foreign_key(table_name: str, constraint_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    return any(
        constraint["name"] == constraint_name
        for constraint in inspector.get_foreign_keys(table_name)
    )


def upgrade() -> None:
    if not _has_column("reconciliation_allocations", "source_line_id"):
        with op.batch_alter_table("reconciliation_allocations", schema=None) as batch_op:
            batch_op.add_column(
                sa.Column(
                    "source_line_id",
                    sa.String(length=64),
                    nullable=False,
                    server_default="",
                )
            )
            batch_op.add_column(
                sa.Column("approval_ticket_id", sa.String(length=64), nullable=True)
            )
            batch_op.add_column(sa.Column("invoice_id", sa.String(length=64), nullable=True))
            batch_op.add_column(sa.Column("source_file_id", sa.String(length=64), nullable=True))
            batch_op.add_column(
                sa.Column("allocated_pcg_code", sa.String(length=16), nullable=True)
            )
            batch_op.add_column(sa.Column("allocation_basis", sa.String(length=32), nullable=True))

    op.execute(
        """
        UPDATE reconciliation_allocations
        SET source_line_id = CASE
                WHEN source_line_id IS NULL OR source_line_id = '' THEN source_object_id
                ELSE source_line_id
            END
        """
    )
    # 中文注释：部分开发库存在审批单已删除但 allocation 仍残留的调试数据。
    # 新增的 `approval_ticket_id` 是可空外键，只给父审批单仍存在的行回填；
    # 孤儿旧行继续保留 source_object_id 作为历史引用，但不写入新的外键真相。
    op.execute(
        """
        UPDATE reconciliation_allocations AS ra
        SET approval_ticket_id = ra.source_object_id
        FROM approval_tickets AS at
        WHERE ra.source_object_type = 'approval_ticket'
          AND ra.approval_ticket_id IS NULL
          AND at.id = ra.source_object_id
        """
    )
    op.execute(
        """
        UPDATE reconciliation_allocations AS ra
        SET approval_ticket_id = NULL
        WHERE ra.approval_ticket_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1
              FROM approval_tickets AS at
              WHERE at.id = ra.approval_ticket_id
          )
        """
    )

    with op.batch_alter_table("reconciliation_allocations", schema=None) as batch_op:
        if _has_unique(
            "reconciliation_allocations",
            "uq_reconciliation_allocations_group_source_bank_txn",
        ):
            batch_op.drop_constraint(
                "uq_reconciliation_allocations_group_source_bank_txn",
                type_="unique",
            )
        if not _has_unique(
            "reconciliation_allocations",
            "uq_reconciliation_allocations_group_source_line_bank_txn",
        ):
            batch_op.create_unique_constraint(
                "uq_reconciliation_allocations_group_source_line_bank_txn",
                [
                    "company_id",
                    "allocation_group_id",
                    "source_object_type",
                    "source_object_id",
                    "source_line_id",
                    "bank_transaction_id",
                ],
            )

    # 中文注释：schema.py 已声明这些字段的引用关系；migration 也必须同步创建
    # PostgreSQL 外键，否则人工 SQL、metadata.create_all 与线上升级后的约束口径会分叉。
    foreign_keys = (
        (
            "fk_reconciliation_allocations_approval_ticket_id",
            "approval_tickets",
            ["approval_ticket_id"],
            ["id"],
            "CASCADE",
        ),
        (
            "fk_reconciliation_allocations_invoice_id",
            "invoices",
            ["invoice_id"],
            ["id"],
            "SET NULL",
        ),
        (
            "fk_reconciliation_allocations_source_file_id",
            "source_files",
            ["source_file_id"],
            ["id"],
            "SET NULL",
        ),
    )
    with op.batch_alter_table("reconciliation_allocations", schema=None) as batch_op:
        for constraint_name, referent_table, local_cols, remote_cols, ondelete in foreign_keys:
            if _has_foreign_key("reconciliation_allocations", constraint_name):
                continue
            batch_op.create_foreign_key(
                constraint_name,
                referent_table,
                local_cols,
                remote_cols,
                ondelete=ondelete,
            )

    for column_name in ("approval_ticket_id", "invoice_id", "source_file_id"):
        index_name = f"ix_reconciliation_allocations_{column_name}"
        if not _has_index("reconciliation_allocations", index_name):
            op.create_index(index_name, "reconciliation_allocations", [column_name])


def downgrade() -> None:
    for column_name in ("approval_ticket_id", "invoice_id", "source_file_id"):
        index_name = f"ix_reconciliation_allocations_{column_name}"
        if _has_index("reconciliation_allocations", index_name):
            op.drop_index(index_name, table_name="reconciliation_allocations")

    with op.batch_alter_table("reconciliation_allocations", schema=None) as batch_op:
        for constraint_name in (
            "fk_reconciliation_allocations_source_file_id",
            "fk_reconciliation_allocations_invoice_id",
            "fk_reconciliation_allocations_approval_ticket_id",
        ):
            if _has_foreign_key("reconciliation_allocations", constraint_name):
                batch_op.drop_constraint(constraint_name, type_="foreignkey")
        if _has_unique(
            "reconciliation_allocations",
            "uq_reconciliation_allocations_group_source_line_bank_txn",
        ):
            batch_op.drop_constraint(
                "uq_reconciliation_allocations_group_source_line_bank_txn",
                type_="unique",
            )
        if not _has_unique(
            "reconciliation_allocations",
            "uq_reconciliation_allocations_group_source_bank_txn",
        ):
            batch_op.create_unique_constraint(
                "uq_reconciliation_allocations_group_source_bank_txn",
                [
                    "company_id",
                    "allocation_group_id",
                    "source_object_type",
                    "source_object_id",
                    "bank_transaction_id",
                ],
            )
        for column_name in (
            "allocation_basis",
            "allocated_pcg_code",
            "source_file_id",
            "invoice_id",
            "approval_ticket_id",
            "source_line_id",
        ):
            if _has_column("reconciliation_allocations", column_name):
                batch_op.drop_column(column_name)
