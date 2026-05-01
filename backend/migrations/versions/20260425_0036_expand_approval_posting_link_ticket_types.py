"""Expand approval_posting_links ticket_type checks to formal approval types.

中文说明：
1. `approval_posting_links.ticket_type` 是审批单到过账结果的桥接追溯字段，
   应直接保存 `approval_tickets.ticket_type` 的正式枚举；
2. 旧初始化 SQL 曾把该字段限制为 `payment / reimbursement / collection / revenue`，
   导致 `expense`、`external_service_purchase`、`vendor_payment`、`customer_collection`
   等正式类型在 posting prepare 阶段被数据库 check constraint 拦截；
3. 本 migration 将约束统一为当前 posting 支持的 6 个正式审批单类型。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260425_0036"
down_revision = "20260424_0035"
branch_labels = None
depends_on = None

TABLE_NAME = "approval_posting_links"
CONSTRAINT_NAME = "approval_posting_links_ticket_type_check"

FORMAL_TICKET_TYPE_RULE = (
    "ticket_type IN ("
    "'expense', "
    "'external_service_purchase', "
    "'vendor_payment', "
    "'reimbursement', "
    "'customer_collection', "
    "'revenue'"
    ")"
)

LEGACY_TICKET_TYPE_RULE = (
    "ticket_type IN ("
    "'reimbursement', "
    "'payment', "
    "'collection', "
    "'revenue'"
    ")"
)


def upgrade() -> None:
    """将 approval_posting_links.ticket_type 扩展为正式审批单类型集合。"""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return

    if bind.dialect.name == "postgresql":
        _upgrade_postgresql()
        return

    _replace_sqlite_check(FORMAL_TICKET_TYPE_RULE)


def downgrade() -> None:
    """回退到旧桥接大类约束。

    中文注释：
    downgrade 会把新正式类型压回旧大类，以便旧约束能够重新建立。该方向只用于
    schema 回滚，不代表当前业务语义仍推荐保存 payment / collection。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return

    if bind.dialect.name == "postgresql":
        _downgrade_postgresql()
        return

    op.execute(
        sa.text(
            f"UPDATE {TABLE_NAME} "
            "SET ticket_type = CASE "
            "WHEN ticket_type IN ('expense', 'external_service_purchase', 'vendor_payment') "
            "THEN 'payment' "
            "WHEN ticket_type = 'customer_collection' THEN 'collection' "
            "ELSE ticket_type END"
        )
    )
    _replace_sqlite_check(LEGACY_TICKET_TYPE_RULE)


def _upgrade_postgresql() -> None:
    """替换 PostgreSQL 上所有 ticket_type check 并兼容旧别名数据。"""

    # 中文注释：
    # 开发库可能已经用旧 seed 写入 payment / collection。先把旧别名迁移到
    # 当前正式 ticket_type，再重建 check constraint；新空库执行该 UPDATE 没有副作用。
    op.execute(
        sa.text(
            f"UPDATE {TABLE_NAME} "
            "SET ticket_type = CASE "
            "WHEN ticket_type = 'payment' THEN 'vendor_payment' "
            "WHEN ticket_type = 'collection' THEN 'customer_collection' "
            "ELSE ticket_type END "
            "WHERE ticket_type IN ('payment', 'collection')"
        )
    )
    _drop_postgresql_ticket_type_checks()
    op.execute(
        sa.text(
            f"ALTER TABLE public.{TABLE_NAME} "
            f"ADD CONSTRAINT {CONSTRAINT_NAME} CHECK ({FORMAL_TICKET_TYPE_RULE})"
        )
    )


def _downgrade_postgresql() -> None:
    """恢复 PostgreSQL 旧 check。"""

    op.execute(
        sa.text(
            f"UPDATE {TABLE_NAME} "
            "SET ticket_type = CASE "
            "WHEN ticket_type IN ('expense', 'external_service_purchase', 'vendor_payment') "
            "THEN 'payment' "
            "WHEN ticket_type = 'customer_collection' THEN 'collection' "
            "ELSE ticket_type END"
        )
    )
    _drop_postgresql_ticket_type_checks()
    op.execute(
        sa.text(
            f"ALTER TABLE public.{TABLE_NAME} "
            f"ADD CONSTRAINT {CONSTRAINT_NAME} CHECK ({LEGACY_TICKET_TYPE_RULE})"
        )
    )


def _drop_postgresql_ticket_type_checks() -> None:
    """删除当前表上所有约束定义包含 ticket_type 的 CHECK。"""

    op.execute(
        sa.text(
            f"""
            DO $$
            DECLARE
                constraint_record RECORD;
            BEGIN
                FOR constraint_record IN
                    SELECT conname
                    FROM pg_constraint
                    WHERE conrelid = 'public.{TABLE_NAME}'::regclass
                      AND contype = 'c'
                      AND pg_get_constraintdef(oid) ILIKE '%ticket_type%'
                LOOP
                    EXECUTE format(
                        'ALTER TABLE public.{TABLE_NAME} DROP CONSTRAINT IF EXISTS %I',
                        constraint_record.conname
                    );
                END LOOP;
            END $$;
            """
        )
    )


def _replace_sqlite_check(rule: str) -> None:
    """在 SQLite 测试库中通过 batch recreate 替换 ticket_type check。"""

    # 中文注释：
    # SQLite 不能原地 ALTER CHECK，Alembic batch 会重建表。fresh migration 库里
    # 可能还没有同名约束，因此先通过 inspector 判断，避免 batch drop 一个不存在的
    # check constraint 导致测试库迁移失败。
    existing_check_names = {
        str(check.get("name"))
        for check in sa.inspect(op.get_bind()).get_check_constraints(TABLE_NAME)
    }
    with op.batch_alter_table(TABLE_NAME) as batch_op:
        if CONSTRAINT_NAME in existing_check_names:
            batch_op.drop_constraint(CONSTRAINT_NAME, type_="check")
        batch_op.create_check_constraint(CONSTRAINT_NAME, rule)
