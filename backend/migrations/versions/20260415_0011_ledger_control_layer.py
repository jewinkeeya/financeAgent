"""Add minimal ledger control layer foundation.

迁移边界：
1. 本 revision 只落地 `accounting_periods`、`posting_batches` 和
   `journal_entries.posting_batch_id`，不提前引入 `trial_balance_snapshots` /
   `fiscal_close_runs`；
2. 该层的目标是给 posting 写路径提供最小 period gate 与 batch 审计锚点，
   不是一次性完成严格法定关账系统；
3. `posting_batch_id` 与 reconciliation 链路里的 `batch_id` 必须保持完全解耦，
   因此这里新增的是 posting 专属字段与表，而不是复用旧语义。

回滚说明：
- downgrade 仅删除本 revision 新增的两张表和 `journal_entries.posting_batch_id`；
- 若生产环境已经有代码依赖 period gate，请先停用新写路径，再执行 downgrade，
  避免旧代码继续向已删除表写入。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260415_0011"
down_revision = "20260415_0010"
branch_labels = None
depends_on = None

ACCOUNTING_PERIOD_TABLE = "accounting_periods"
POSTING_BATCH_TABLE = "posting_batches"
JOURNAL_ENTRY_TABLE = "journal_entries"
JOURNAL_ENTRY_POSTING_BATCH_COLUMN = "posting_batch_id"
JOURNAL_ENTRY_POSTING_BATCH_FK = "fk_journal_entries_posting_batch_id_posting_batches"
JOURNAL_ENTRY_POSTING_BATCH_INDEX = "ix_journal_entries_posting_batch_id"


def _create_accounting_periods_table() -> None:
    """创建 accounting_periods 及其索引。"""

    op.create_table(
        ACCOUNTING_PERIOD_TABLE,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("period_key", sa.String(length=16), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'open'"),
        ),
        sa.Column(
            "lock_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("closed_by", sa.String(length=64), nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reopened_by", sa.String(length=64), nullable=True),
        sa.Column("reopen_reason", sa.Text(), nullable=True),
        sa.Column("reopened_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('open', 'soft_closed', 'hard_closed', 'reopened')",
            name="accounting_periods_status",
        ),
        sa.CheckConstraint(
            "lock_version >= 1",
            name="accounting_periods_lock_version_check",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_accounting_periods_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounting_periods")),
        sa.UniqueConstraint(
            "company_id",
            "fiscal_year",
            "period_key",
            name="uq_accounting_periods_company_year_period",
        ),
    )


def _ensure_accounting_periods_schema() -> None:
    """确保 accounting_periods 在历史脏库与 fresh 库上都可升级对齐。"""

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(ACCOUNTING_PERIOD_TABLE):
        # 历史环境可能已提前手工建好 period 表，也可能完全没有；
        # 这里统一走“缺表就建、已有就补索引”的幂等策略，避免 DuplicateTable。
        _create_accounting_periods_table()

    accounting_period_indexes = {
        index["name"] for index in inspector.get_indexes(ACCOUNTING_PERIOD_TABLE)
    }
    for index_name, columns in (
        (op.f("ix_accounting_periods_company_id"), ["company_id"]),
        (op.f("ix_accounting_periods_fiscal_year"), ["fiscal_year"]),
        (op.f("ix_accounting_periods_period_key"), ["period_key"]),
    ):
        if index_name not in accounting_period_indexes:
            op.create_index(
                index_name,
                ACCOUNTING_PERIOD_TABLE,
                columns,
                unique=False,
            )


def _create_posting_batches_table() -> None:
    """创建 posting_batches 及其索引。"""

    op.create_table(
        POSTING_BATCH_TABLE,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("period_id", sa.String(length=64), nullable=False),
        sa.Column("batch_code", sa.String(length=128), nullable=False),
        sa.Column("trigger_mode", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'posted'"),
        ),
        sa.Column(
            "source_event_ids_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "template_codes_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("created_by", sa.String(length=64), nullable=True),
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
        sa.CheckConstraint(
            "trigger_mode IN ('system', 'manual', 'retry', 'period_close')",
            name="posting_batches_trigger_mode",
        ),
        sa.CheckConstraint(
            "status IN ('posted', 'failed')",
            name="posting_batches_status",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_posting_batches_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["period_id"],
            [f"{ACCOUNTING_PERIOD_TABLE}.id"],
            name=op.f("fk_posting_batches_period_id_accounting_periods"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_posting_batches")),
        sa.UniqueConstraint(
            "company_id",
            "batch_code",
            name="uq_posting_batches_company_batch_code",
        ),
    )


def _ensure_posting_batches_schema() -> None:
    """确保 posting_batches 在历史脏库与 fresh 库上都可升级对齐。"""

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(POSTING_BATCH_TABLE):
        _create_posting_batches_table()

    posting_batch_indexes = {
        index["name"] for index in inspector.get_indexes(POSTING_BATCH_TABLE)
    }
    for index_name, columns in (
        (op.f("ix_posting_batches_company_id"), ["company_id"]),
        (op.f("ix_posting_batches_period_id"), ["period_id"]),
    ):
        if index_name not in posting_batch_indexes:
            op.create_index(
                index_name,
                POSTING_BATCH_TABLE,
                columns,
                unique=False,
            )


def _ensure_journal_entries_posting_batch_link() -> None:
    """确保 journal_entries.posting_batch_id 及其外键/索引存在。"""

    inspector = sa.inspect(op.get_bind())
    posting_batch_columns = {
        column["name"] for column in inspector.get_columns(POSTING_BATCH_TABLE)
    }
    journal_entry_columns = {
        column["name"] for column in inspector.get_columns(JOURNAL_ENTRY_TABLE)
    }
    journal_entry_foreign_keys = inspector.get_foreign_keys(JOURNAL_ENTRY_TABLE)
    journal_entry_indexes = inspector.get_indexes(JOURNAL_ENTRY_TABLE)

    if "id" not in posting_batch_columns:
        # 某些历史 PostgreSQL 库仍停留在 `posting_batches.batch_id` 旧命名，
        # 且 `journal_entries.batch_id` 已有外键关系。若此时继续强制创建
        # `posting_batch_id -> posting_batches.id` 外键，会因目标列不存在而中断迁移。
        # 这里先保守 no-op，保证升级链路可继续执行。
        return

    has_posting_batch_column = JOURNAL_ENTRY_POSTING_BATCH_COLUMN in journal_entry_columns
    has_posting_batch_fk = any(
        foreign_key.get("constrained_columns") == [JOURNAL_ENTRY_POSTING_BATCH_COLUMN]
        and foreign_key.get("referred_table") == POSTING_BATCH_TABLE
        for foreign_key in journal_entry_foreign_keys
    )
    has_posting_batch_index = any(
        index.get("name") == JOURNAL_ENTRY_POSTING_BATCH_INDEX
        or index.get("column_names") == [JOURNAL_ENTRY_POSTING_BATCH_COLUMN]
        for index in journal_entry_indexes
    )

    if has_posting_batch_column and has_posting_batch_fk and has_posting_batch_index:
        return

    # 这里按现库状态补齐 posting_batch 字段/外键/索引，解决“列已在脏库中，
    # 但版本号未前进”时重复 add_column / create_fk 的中断问题。
    with op.batch_alter_table(JOURNAL_ENTRY_TABLE) as batch_op:
        if not has_posting_batch_column:
            batch_op.add_column(
                sa.Column(JOURNAL_ENTRY_POSTING_BATCH_COLUMN, sa.String(length=64), nullable=True)
            )
        if not has_posting_batch_fk:
            batch_op.create_foreign_key(
                JOURNAL_ENTRY_POSTING_BATCH_FK,
                POSTING_BATCH_TABLE,
                [JOURNAL_ENTRY_POSTING_BATCH_COLUMN],
                ["id"],
                ondelete="SET NULL",
            )
        if not has_posting_batch_index:
            batch_op.create_index(
                JOURNAL_ENTRY_POSTING_BATCH_INDEX,
                [JOURNAL_ENTRY_POSTING_BATCH_COLUMN],
                unique=False,
            )


def upgrade() -> None:
    """Create minimal ledger control tables and journal batch linkage."""

    _ensure_accounting_periods_schema()
    _ensure_posting_batches_schema()
    _ensure_journal_entries_posting_batch_link()


def downgrade() -> None:
    """Drop minimal ledger control tables and journal batch linkage."""

    inspector = sa.inspect(op.get_bind())

    if inspector.has_table(JOURNAL_ENTRY_TABLE):
        journal_entry_columns = {
            column["name"] for column in inspector.get_columns(JOURNAL_ENTRY_TABLE)
        }
        journal_entry_foreign_keys = {
            foreign_key["name"] for foreign_key in inspector.get_foreign_keys(JOURNAL_ENTRY_TABLE)
        }
        journal_entry_indexes = {
            index["name"] for index in inspector.get_indexes(JOURNAL_ENTRY_TABLE)
        }
        if (
            JOURNAL_ENTRY_POSTING_BATCH_COLUMN in journal_entry_columns
            or JOURNAL_ENTRY_POSTING_BATCH_FK in journal_entry_foreign_keys
            or JOURNAL_ENTRY_POSTING_BATCH_INDEX in journal_entry_indexes
        ):
            with op.batch_alter_table(JOURNAL_ENTRY_TABLE) as batch_op:
                if JOURNAL_ENTRY_POSTING_BATCH_INDEX in journal_entry_indexes:
                    batch_op.drop_index(JOURNAL_ENTRY_POSTING_BATCH_INDEX)
                if JOURNAL_ENTRY_POSTING_BATCH_FK in journal_entry_foreign_keys:
                    batch_op.drop_constraint(
                        JOURNAL_ENTRY_POSTING_BATCH_FK,
                        type_="foreignkey",
                    )
                if JOURNAL_ENTRY_POSTING_BATCH_COLUMN in journal_entry_columns:
                    batch_op.drop_column(JOURNAL_ENTRY_POSTING_BATCH_COLUMN)

    if inspector.has_table(POSTING_BATCH_TABLE):
        posting_batch_indexes = {
            index["name"] for index in inspector.get_indexes(POSTING_BATCH_TABLE)
        }
        if op.f("ix_posting_batches_period_id") in posting_batch_indexes:
            op.drop_index(op.f("ix_posting_batches_period_id"), table_name=POSTING_BATCH_TABLE)
        if op.f("ix_posting_batches_company_id") in posting_batch_indexes:
            op.drop_index(op.f("ix_posting_batches_company_id"), table_name=POSTING_BATCH_TABLE)
        op.drop_table(POSTING_BATCH_TABLE)

    if inspector.has_table(ACCOUNTING_PERIOD_TABLE):
        accounting_period_indexes = {
            index["name"] for index in inspector.get_indexes(ACCOUNTING_PERIOD_TABLE)
        }
        if op.f("ix_accounting_periods_period_key") in accounting_period_indexes:
            op.drop_index(
                op.f("ix_accounting_periods_period_key"),
                table_name=ACCOUNTING_PERIOD_TABLE,
            )
        if op.f("ix_accounting_periods_fiscal_year") in accounting_period_indexes:
            op.drop_index(
                op.f("ix_accounting_periods_fiscal_year"),
                table_name=ACCOUNTING_PERIOD_TABLE,
            )
        if op.f("ix_accounting_periods_company_id") in accounting_period_indexes:
            op.drop_index(
                op.f("ix_accounting_periods_company_id"),
                table_name=ACCOUNTING_PERIOD_TABLE,
            )
        op.drop_table(ACCOUNTING_PERIOD_TABLE)
