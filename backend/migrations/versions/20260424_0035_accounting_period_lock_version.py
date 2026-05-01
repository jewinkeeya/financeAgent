"""Align accounting_periods lock_version with runtime PostgreSQL checks.

中文说明：
1. 真实初始化 SQL 已经要求 `accounting_periods.lock_version >= 1` 且默认值为 1；
2. 旧 Alembic revision 与运行时代码曾使用 0 作为初始版本，导致 posting 首次懒创建
   accounting period 时在 PostgreSQL check constraint 上失败；
3. 本 migration 只修复 period 版本基线，不改变审批、分类、对账、posting event 或 journal
   语义。已有小于 1 的历史数据统一提升到 1，后续 close/reopen 继续递增。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260424_0035"
down_revision = "20260424_0034"
branch_labels = None
depends_on = None

ACCOUNTING_PERIOD_TABLE = "accounting_periods"
CANONICAL_LOCK_VERSION_CHECK = "accounting_periods_lock_version_check"


def upgrade() -> None:
    """把 accounting_periods.lock_version 统一到 1 起步。

    AI 编辑注释：
    - PostgreSQL 生产/本地真实库需要替换 check constraint 和 default；
    - SQLite 测试库缺少可靠的 ALTER CHECK 支持，因此只修正已有数据，fresh DB
      由已修订的 0011 migration 直接创建正确约束。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if ACCOUNTING_PERIOD_TABLE not in inspector.get_table_names():
        return

    op.execute(
        sa.text(
            f"UPDATE {ACCOUNTING_PERIOD_TABLE} "
            "SET lock_version = 1 "
            "WHERE lock_version < 1"
        )
    )

    if bind.dialect.name == "postgresql":
        _upgrade_postgresql()


def downgrade() -> None:
    """回滚到旧的非负版本约束。

    AI 编辑注释：
    downgrade 仅恢复旧 schema 约束口径，不把已经提升到 1 的业务数据降回 0，
    避免期间版本号倒退影响审计语义。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if ACCOUNTING_PERIOD_TABLE not in inspector.get_table_names():
        return

    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                f"ALTER TABLE {ACCOUNTING_PERIOD_TABLE} "
                "ALTER COLUMN lock_version SET DEFAULT 0"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE {ACCOUNTING_PERIOD_TABLE} "
                f"DROP CONSTRAINT IF EXISTS {CANONICAL_LOCK_VERSION_CHECK}"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE {ACCOUNTING_PERIOD_TABLE} "
                "DROP CONSTRAINT IF EXISTS accounting_periods_lock_version_non_negative"
            )
        )
        op.execute(
            sa.text(
                f"ALTER TABLE {ACCOUNTING_PERIOD_TABLE} "
                "ADD CONSTRAINT accounting_periods_lock_version_non_negative "
                "CHECK (lock_version >= 0)"
            )
        )


def _upgrade_postgresql() -> None:
    """替换 PostgreSQL 上所有历史 lock_version check。"""

    # AI 编辑注释：历史库里可能存在 init SQL 的
    # `accounting_periods_lock_version_check`，也可能存在 Alembic 旧名
    # `accounting_periods_lock_version_non_negative`。这里按约束定义扫描所有
    # 包含 lock_version 的 CHECK，避免名称漂移导致修复遗漏。
    op.execute(
        sa.text(
            f"ALTER TABLE {ACCOUNTING_PERIOD_TABLE} "
            "ALTER COLUMN lock_version SET DEFAULT 1"
        )
    )
    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                constraint_record RECORD;
            BEGIN
                FOR constraint_record IN
                    SELECT conname
                    FROM pg_constraint
                    WHERE conrelid = 'public.accounting_periods'::regclass
                      AND contype = 'c'
                      AND pg_get_constraintdef(oid) ILIKE '%lock_version%'
                LOOP
                    EXECUTE format(
                        'ALTER TABLE public.accounting_periods DROP CONSTRAINT IF EXISTS %I',
                        constraint_record.conname
                    );
                END LOOP;
            END $$;
            """
        )
    )
    op.execute(
        sa.text(
            f"ALTER TABLE {ACCOUNTING_PERIOD_TABLE} "
            f"ADD CONSTRAINT {CANONICAL_LOCK_VERSION_CHECK} "
            "CHECK (lock_version >= 1)"
        )
    )
