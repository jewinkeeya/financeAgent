"""repair legacy finance schema drift for classification and reconciliation tables

Revision ID: 20260418_0020
Revises: 20260418_0019
Create Date: 2026-04-18 18:40:00.000000
"""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20260418_0020"
down_revision = "20260418_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """修复 legacy finance 真相表的 bigint 漂移。

    这批表在某些环境里被旧版 docs/sql 初始化过：
    - `classifications` 仍是 `classification_id / transaction_id BIGINT`
    - `invoice_transaction_matches` 仍是 `match_id / transaction_id BIGINT`
    - `reconciliation_allocations` 仍是 `allocation_id / bank_transaction_id BIGINT`

    当前运行时代码已经统一收敛到字符串 ID。若继续保留旧结构，不仅会在
    `/api/transactions` 这类 join 场景里触发 `bigint = varchar`，后续人工分类、
    自动对账和详情回读也会持续在读写阶段失败。

    修复策略：
    1. 仅当检测到 legacy 列名/缺列时才触发；
    2. 若表内仍存在绑定现有 `companies` 的活数据，则 fail-closed，要求人工迁移；
    3. 若只有孤儿 legacy demo 数据，则直接重建为当前代码真相源定义。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    _rebuild_legacy_classifications(inspector)
    _rebuild_legacy_invoice_transaction_matches(inspector)
    _rebuild_legacy_reconciliation_allocations(inspector)


def downgrade() -> None:
    """数据修复迁移不支持自动回滚到 legacy bigint 结构。"""

    # 这里显式保持 no-op，而不是伪造一个“回到旧脏表结构”的 downgrade。
    # 一旦库已经对齐到当前字符串 ID 真相源，就不应再自动回退到会导致运行时
    # 持续 500 的旧结构。
    return None


def _rebuild_legacy_classifications(inspector: sa.Inspector) -> None:
    """检测并重建 legacy `classifications` 表。"""

    if not _is_legacy_table(
        inspector,
        table_name="classifications",
        legacy_columns=("classification_id",),
        expected_columns=(
            "id",
            "company_id",
            "transaction_id",
            "invoice_id",
            "classification_status",
            "status",
        ),
    ):
        return
    _assert_no_live_company_rows(
        table_name="classifications",
        live_row_reason=(
            "legacy classifications still contain rows bound to existing companies; "
            "manual export is required before rebuild"
        ),
    )
    op.drop_table("classifications")
    op.create_table(
        "classifications",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("transaction_id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=True),
        sa.Column("pcg_code", sa.String(length=16), nullable=True),
        sa.Column("pcg_name_fr", sa.Text(), nullable=True),
        sa.Column("pcg_name_en", sa.Text(), nullable=True),
        sa.Column(
            "classification_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=True),
        sa.Column("reasoning", sa.Text(), nullable=True),
        sa.Column("matched_rule_id", sa.String(length=64), nullable=True),
        sa.Column("industry_type", sa.String(length=64), nullable=True),
        sa.Column(
            "created_by",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'system'"),
        ),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_classifications_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_classifications_invoice_id_invoices"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["matched_rule_id"],
            ["preset_keyword_rules.rule_id"],
            name=op.f("fk_classifications_matched_rule_id_preset_keyword_rules"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name=op.f("fk_classifications_transaction_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_classifications")),
        sa.UniqueConstraint("transaction_id", name="uq_classifications_transaction_id"),
    )
    op.create_index(op.f("ix_classifications_company_id"), "classifications", ["company_id"], unique=False)
    op.create_index(op.f("ix_classifications_invoice_id"), "classifications", ["invoice_id"], unique=False)
    op.create_index(op.f("ix_classifications_transaction_id"), "classifications", ["transaction_id"], unique=False)


def _rebuild_legacy_invoice_transaction_matches(inspector: sa.Inspector) -> None:
    """检测并重建 legacy `invoice_transaction_matches` 表。"""

    if not _is_legacy_table(
        inspector,
        table_name="invoice_transaction_matches",
        legacy_columns=("match_id",),
        expected_columns=(
            "id",
            "company_id",
            "approval_ticket_id",
            "invoice_id",
            "transaction_id",
        ),
    ):
        return
    _assert_no_live_company_rows(
        table_name="invoice_transaction_matches",
        live_row_reason=(
            "legacy invoice_transaction_matches still contain rows bound to existing companies; "
            "manual export is required before rebuild"
        ),
    )
    op.drop_table("invoice_transaction_matches")
    op.create_table(
        "invoice_transaction_matches",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("approval_ticket_id", sa.String(length=64), nullable=True),
        sa.Column("invoice_id", sa.String(length=64), nullable=True),
        sa.Column("transaction_id", sa.String(length=64), nullable=True),
        sa.Column("batch_id", sa.String(length=64), nullable=True),
        sa.Column("match_status", sa.String(length=32), nullable=False),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("match_confidence", sa.String(length=16), nullable=True),
        sa.Column("match_source", sa.String(length=32), nullable=True),
        sa.Column("candidate_rank", sa.Integer(), nullable=True),
        sa.Column("collision_group_key", sa.String(length=128), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["approval_ticket_id"],
            ["approval_tickets.id"],
            name=op.f("fk_invoice_transaction_matches_approval_ticket_id_approval_tickets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_invoice_transaction_matches_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name=op.f("fk_invoice_transaction_matches_invoice_id_invoices"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["transaction_id"],
            ["transactions.id"],
            name=op.f("fk_invoice_transaction_matches_transaction_id_transactions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_transaction_matches")),
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_approval_ticket_id"),
        "invoice_transaction_matches",
        ["approval_ticket_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_batch_id"),
        "invoice_transaction_matches",
        ["batch_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_company_id"),
        "invoice_transaction_matches",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_invoice_id"),
        "invoice_transaction_matches",
        ["invoice_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_invoice_transaction_matches_transaction_id"),
        "invoice_transaction_matches",
        ["transaction_id"],
        unique=False,
    )


def _rebuild_legacy_reconciliation_allocations(inspector: sa.Inspector) -> None:
    """检测并重建 legacy `reconciliation_allocations` 表。"""

    if not _is_legacy_table(
        inspector,
        table_name="reconciliation_allocations",
        legacy_columns=("allocation_id", "allocated_amount_eur", "ticket_id"),
        expected_columns=(
            "id",
            "allocation_group_id",
            "company_id",
            "source_object_id",
            "bank_transaction_id",
            "allocated_amount_minor",
            "currency",
            "match_evidence_json",
        ),
    ):
        return
    _assert_no_live_company_rows(
        table_name="reconciliation_allocations",
        live_row_reason=(
            "legacy reconciliation_allocations still contain rows bound to existing companies; "
            "manual export is required before rebuild"
        ),
    )
    op.drop_table("reconciliation_allocations")
    op.create_table(
        "reconciliation_allocations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("allocation_group_id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("source_object_type", sa.String(length=64), nullable=False),
        sa.Column("source_object_id", sa.String(length=64), nullable=False),
        sa.Column("bank_transaction_id", sa.String(length=64), nullable=False),
        sa.Column("allocated_amount_minor", sa.Integer(), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=3),
            nullable=False,
            server_default=sa.text("'EUR'"),
        ),
        sa.Column("allocation_direction", sa.String(length=16), nullable=False),
        sa.Column("match_mode", sa.String(length=16), nullable=False),
        sa.Column("match_evidence_json", sa.JSON(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("confirmed_by", sa.String(length=64), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["bank_transaction_id"],
            ["transactions.id"],
            name=op.f("fk_reconciliation_allocations_bank_transaction_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_reconciliation_allocations_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by"],
            ["users.id"],
            name=op.f("fk_reconciliation_allocations_confirmed_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reconciliation_allocations")),
        sa.UniqueConstraint(
            "company_id",
            "allocation_group_id",
            "source_object_type",
            "source_object_id",
            "bank_transaction_id",
            name="uq_reconciliation_allocations_group_source_bank_txn",
        ),
    )
    op.create_index(
        op.f("ix_reconciliation_allocations_allocation_group_id"),
        "reconciliation_allocations",
        ["allocation_group_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_reconciliation_allocations_bank_transaction_id"),
        "reconciliation_allocations",
        ["bank_transaction_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_reconciliation_allocations_company_id"),
        "reconciliation_allocations",
        ["company_id"],
        unique=False,
    )


def _is_legacy_table(
    inspector: sa.Inspector,
    *,
    table_name: str,
    legacy_columns: Iterable[str],
    expected_columns: Iterable[str],
) -> bool:
    """判断表是否仍处于 legacy 结构。"""

    if table_name not in inspector.get_table_names():
        return False
    column_names = {
        column["name"]
        for column in inspector.get_columns(table_name)
    }
    return bool(set(legacy_columns) & column_names) or not set(expected_columns).issubset(
        column_names
    )


def _assert_no_live_company_rows(*, table_name: str, live_row_reason: str) -> None:
    """若 legacy 表仍绑定现有 companies，则拒绝自动重建。"""

    bind = op.get_bind()
    live_row_count = int(
        bind.execute(
            sa.text(
                f"""
                SELECT COUNT(*)
                FROM {table_name} AS legacy_rows
                JOIN companies AS companies_ref
                  ON companies_ref.id = legacy_rows.company_id
                """
            )
        ).scalar_one()
    )
    if live_row_count > 0:
        raise RuntimeError(live_row_reason)
