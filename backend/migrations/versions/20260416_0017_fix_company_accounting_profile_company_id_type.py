"""Repair related company_id type drift back to VARCHAR(64).

问题背景：
1. 当前运行时代码、`migrations.schema` 与认证激活链路都把 `companies.id`
   定义为字符串业务主键；
2. 部分历史 PostgreSQL 初始化脚本却把 Wave B / Wave D 相关表的
   `company_id` 建成了 `BIGINT`；
3. 这些旧表一旦与当前字符串主键主链混用，就会在查询比较、join、upsert、
   新租户初始化等环节触发类型错误，`company_accounting_profiles`
   就是已经暴露出来的首个直接故障点。

本 revision 统一把已知漂移表的 `company_id` 修回 `VARCHAR(64)`，让它们重新
对齐 `companies.id` 的字符串主键语义。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260416_0017"
down_revision = "20260416_0016"
branch_labels = None
depends_on = None

DRIFTED_COMPANY_ID_TABLES: tuple[str, ...] = (
    "company_accounting_profiles",
    "invoice_transaction_matches",
    "classifications",
    "collection_revenue_links",
    "reconciliation_allocations",
    "approval_posting_links",
    "accounting_periods",
    "posting_rule_templates",
    "posting_batches",
    "accounting_events",
    "journal_entries",
    "ledger_account_balances",
    "trial_balance_snapshots",
    "fiscal_close_runs",
    "manual_adjustment_requests",
)


def _company_id_is_string_like(*, bind: sa.engine.Connection, table_name: str) -> bool:
    """判断指定表的 company_id 列是否已经是字符串类型。

    这里不用直接依赖具体方言类型类名，而是统一把 inspector 返回的
    类型渲染成大写文本再判断。这样可以兼容 PostgreSQL inspector 返回的
    `VARCHAR(64)`、`CHARACTER VARYING` 等不同展示形式，也避免测试里为了
    伪造方言类型对象写过多样板代码。
    """

    inspector = sa.inspect(bind)
    if not inspector.has_table(table_name):
        return True

    for column in inspector.get_columns(table_name):
        if column["name"] != "company_id":
            continue
        rendered_type = str(column["type"]).upper()
        return "CHAR" in rendered_type or "TEXT" in rendered_type
    return True


def _repair_company_id_column_for_table(*, bind: sa.engine.Connection, table_name: str) -> None:
    """按表逐个修复漂移成数值型的 company_id。

    这里按表循环而不是拼一段长 SQL，是为了让热修行为保持最小颗粒度。
    某张表不存在或已经正确时直接跳过，不会因为一张表的状态不同把整批修复中断。
    """

    if _company_id_is_string_like(bind=bind, table_name=table_name):
        return

    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                f"""
                ALTER TABLE {table_name}
                    ALTER COLUMN company_id TYPE VARCHAR(64)
                    USING company_id::text
                """
            )
        )
        return

    with op.batch_alter_table(table_name) as batch_op:
        batch_op.alter_column(
            "company_id",
            existing_type=sa.BigInteger(),
            type_=sa.String(length=64),
            existing_nullable=False,
        )


def upgrade() -> None:
    """把漂移成 BIGINT 的相关 company_id 列修正为 VARCHAR(64)。"""

    bind = op.get_bind()
    for table_name in DRIFTED_COMPANY_ID_TABLES:
        _repair_company_id_column_for_table(bind=bind, table_name=table_name)


def downgrade() -> None:
    """保持 no-op，避免把已修复的字符串主键再降回错误类型。

    这条修复 migration 的目标是把“错误初始化结构”矫正回当前真相源。
    downgrade 如果再把列改回 BIGINT，会重新引入生产级 500 风险，因此这里
    显式保持 no-op，并把“错误结构不可恢复”作为回滚边界。
    """

    return
