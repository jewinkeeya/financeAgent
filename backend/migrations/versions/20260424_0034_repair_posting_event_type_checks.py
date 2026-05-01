"""Repair posting event_type checks to allow direct_bank_expense.

中文说明：
1. Wave D 代码、domain enum、posting template 常量和 API 测试都已经把
   `direct_bank_expense` 作为正式会计事件类型使用；
2. 但历史 PostgreSQL 初始化 SQL / 旧库 check constraint 仍停留在旧枚举集合，
   导致 debug transaction pipeline 和 direct bank expense prepare 在插入
   `accounting_events` 或 `posting_rule_templates` 时触发 IntegrityError；
3. 本 migration 负责把这两个表的 event_type check 统一扩展到最新集合。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260424_0034"
down_revision = "20260423_0033"
branch_labels = None
depends_on = None

_POSTING_EVENT_TYPE_RULE = (
    "event_type IN ("
    "'employee_reimbursement_recognition', "
    "'employee_reimbursement_settlement', "
    "'expense_recognition', "
    "'supplier_settlement', "
    "'revenue_recognition', "
    "'customer_collection', "
    "'direct_bank_expense', "
    "'reversal_or_adjustment', "
    "'period_close'"
    ")"
)

_LEGACY_POSTING_EVENT_TYPE_RULE = (
    "event_type IN ("
    "'employee_reimbursement_recognition', "
    "'employee_reimbursement_settlement', "
    "'expense_recognition', "
    "'supplier_settlement', "
    "'revenue_recognition', "
    "'customer_collection', "
    "'reversal_or_adjustment', "
    "'period_close'"
    ")"
)


def _needs_repair(table_name: str, constraint_name: str) -> bool:
    """判断当前 check 是否仍缺少 direct_bank_expense。"""

    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return False
    for check in inspector.get_check_constraints(table_name):
        if check.get("name") != constraint_name:
            continue
        sqltext = str(check.get("sqltext") or "")
        return "direct_bank_expense" not in sqltext
    return True


def _replace_check_constraint(
    *,
    table_name: str,
    constraint_name: str,
    rule: str,
) -> None:
    """按当前方言替换 event_type check。

    中文注释：
    - PostgreSQL 直接 drop/add，避免整表重建；
    - SQLite 测试库走 batch recreate，确保旧 check 真的被替换掉。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in inspector.get_table_names():
        return

    if bind.dialect.name == "sqlite":
        _rebuild_sqlite_table_with_new_check(
            table_name=table_name,
            constraint_name=constraint_name,
            rule=rule,
        )
        return

    op.execute(
        sa.text(
            f"ALTER TABLE {table_name} "
            f"DROP CONSTRAINT IF EXISTS {constraint_name}"
        )
    )
    op.execute(
        sa.text(
            f"ALTER TABLE {table_name} "
            f"ADD CONSTRAINT {constraint_name} CHECK ({rule})"
        )
    )


def _rebuild_sqlite_table_with_new_check(
    *,
    table_name: str,
    constraint_name: str,
    rule: str,
) -> None:
    """在 SQLite 上显式重建表并替换 event_type check。

    中文注释：
    Alembic 在 SQLite 上处理命名 check constraint 时会叠加 naming convention，
    对“历史表名已存在但约束定义来自旧 raw SQL”的场景容易出现 drop_constraint
    找不到目标的问题。这里直接显式 rename/create/restore，可稳定覆盖这类漂移。
    """

    bind = op.get_bind()
    backup_table_name = f"{table_name}_event_type_check_bak"

    if table_name == "posting_rule_templates":
        bind.execute(sa.text(f"ALTER TABLE {table_name} RENAME TO {backup_table_name}"))
        _drop_sqlite_indexes(
            "ix_posting_rule_templates_company_id",
            "ix_posting_rule_templates_event_type",
        )
        bind.execute(
            sa.text(
                f"""
                CREATE TABLE {table_name} (
                    id VARCHAR(64) NOT NULL PRIMARY KEY,
                    company_id VARCHAR(64) NOT NULL,
                    template_code VARCHAR(64) NOT NULL,
                    event_type VARCHAR(64) NOT NULL,
                    scenario_code VARCHAR(64) NOT NULL,
                    entry_mode VARCHAR(16) NOT NULL,
                    line_matrix_json JSON NOT NULL,
                    dimension_policy_json JSON NOT NULL DEFAULT '{{}}',
                    active_version INTEGER NOT NULL DEFAULT 1,
                    is_active BOOLEAN NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT {constraint_name} CHECK ({rule}),
                    CONSTRAINT uq_posting_rule_templates_company_code_version
                        UNIQUE (company_id, template_code, active_version),
                    CONSTRAINT fk_posting_rule_templates_company_id_companies
                        FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE
                )
                """
            )
        )
        bind.execute(
            sa.text(
                f"""
                INSERT INTO {table_name} (
                    id,
                    company_id,
                    template_code,
                    event_type,
                    scenario_code,
                    entry_mode,
                    line_matrix_json,
                    dimension_policy_json,
                    active_version,
                    is_active,
                    created_at,
                    updated_at
                )
                SELECT
                    id,
                    company_id,
                    template_code,
                    event_type,
                    scenario_code,
                    entry_mode,
                    line_matrix_json,
                    dimension_policy_json,
                    active_version,
                    is_active,
                    created_at,
                    updated_at
                  FROM {backup_table_name}
                """
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX ix_posting_rule_templates_company_id "
                f"ON {table_name} (company_id)"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX ix_posting_rule_templates_event_type "
                f"ON {table_name} (event_type)"
            )
        )
        bind.execute(sa.text(f"DROP TABLE {backup_table_name}"))
        return

    if table_name == "accounting_events":
        bind.execute(sa.text(f"ALTER TABLE {table_name} RENAME TO {backup_table_name}"))
        _drop_sqlite_indexes(
            "ix_accounting_events_company_id",
            "ix_accounting_events_event_type",
            "ix_accounting_events_source_id",
            "ix_accounting_events_accounting_date",
        )
        bind.execute(
            sa.text(
                f"""
                CREATE TABLE {table_name} (
                    event_id VARCHAR(64) NOT NULL PRIMARY KEY,
                    company_id VARCHAR(64) NOT NULL,
                    event_type VARCHAR(64) NOT NULL,
                    source_type VARCHAR(32) NOT NULL,
                    source_id VARCHAR(64) NOT NULL,
                    source_version INTEGER NOT NULL DEFAULT 1,
                    scenario_code VARCHAR(64) NOT NULL,
                    accounting_date DATETIME NOT NULL,
                    amount_minor INTEGER NOT NULL,
                    currency VARCHAR(3) NOT NULL DEFAULT 'EUR',
                    idempotency_key VARCHAR(255) NOT NULL,
                    status VARCHAR(32) NOT NULL DEFAULT 'pending',
                    payload_json JSON NOT NULL DEFAULT '{{}}',
                    created_by VARCHAR(64) NOT NULL DEFAULT 'system',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT {constraint_name} CHECK ({rule}),
                    CONSTRAINT uq_accounting_events_idempotency_key
                        UNIQUE (idempotency_key),
                    CONSTRAINT fk_accounting_events_company_id_companies
                        FOREIGN KEY (company_id) REFERENCES companies (id) ON DELETE CASCADE
                )
                """
            )
        )
        bind.execute(
            sa.text(
                f"""
                INSERT INTO {table_name} (
                    event_id,
                    company_id,
                    event_type,
                    source_type,
                    source_id,
                    source_version,
                    scenario_code,
                    accounting_date,
                    amount_minor,
                    currency,
                    idempotency_key,
                    status,
                    payload_json,
                    created_by,
                    created_at,
                    updated_at
                )
                SELECT
                    event_id,
                    company_id,
                    event_type,
                    source_type,
                    source_id,
                    source_version,
                    scenario_code,
                    accounting_date,
                    amount_minor,
                    currency,
                    idempotency_key,
                    status,
                    payload_json,
                    created_by,
                    created_at,
                    updated_at
                  FROM {backup_table_name}
                """
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX ix_accounting_events_company_id "
                f"ON {table_name} (company_id)"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX ix_accounting_events_event_type "
                f"ON {table_name} (event_type)"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX ix_accounting_events_source_id "
                f"ON {table_name} (source_id)"
            )
        )
        bind.execute(
            sa.text(
                "CREATE INDEX ix_accounting_events_accounting_date "
                f"ON {table_name} (accounting_date)"
            )
        )
        bind.execute(sa.text(f"DROP TABLE {backup_table_name}"))
        return

    raise RuntimeError(f"unsupported sqlite check repair table: {table_name}")


def _drop_sqlite_indexes(*index_names: str) -> None:
    """删除随备份表一起保留下来的 SQLite 旧索引名。

    AI 编辑注释：
    SQLite `ALTER TABLE ... RENAME TO ...` 会把原表索引继续保留在备份表上，
    但索引名仍占用全库命名空间；如果不先删除这些旧索引，新表重建后再创建同名
    索引会报 `index already exists`，导致 Alembic upgrade heads 在 SQLite 测试库失败。
    """

    bind = op.get_bind()
    for index_name in index_names:
        bind.execute(sa.text(f"DROP INDEX IF EXISTS {index_name}"))


def upgrade() -> None:
    """把 posting 相关 event_type check 扩展到 direct_bank_expense。"""

    if _needs_repair("posting_rule_templates", "posting_rule_templates_event_type_check"):
        _replace_check_constraint(
            table_name="posting_rule_templates",
            constraint_name="posting_rule_templates_event_type_check",
            rule=_POSTING_EVENT_TYPE_RULE,
        )
    if _needs_repair("accounting_events", "accounting_events_event_type_check"):
        _replace_check_constraint(
            table_name="accounting_events",
            constraint_name="accounting_events_event_type_check",
            rule=_POSTING_EVENT_TYPE_RULE,
        )


def downgrade() -> None:
    """保守回退到 direct_bank_expense 出现前的旧集合。"""

    if _needs_repair("posting_rule_templates", "posting_rule_templates_event_type_check"):
        return

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # 中文注释：如果库里已经存在 direct_bank_expense 真数据，强行回滚旧 check
        # 只会立刻失败；这里显式拦住，避免 downgrade 把生产库打进半失败状态。
        direct_event_exists = bind.execute(
            sa.text(
                """
                SELECT 1
                  FROM posting_rule_templates
                 WHERE event_type = 'direct_bank_expense'
                 LIMIT 1
                """
            )
        ).scalar_one_or_none()
        if direct_event_exists is not None:
            raise RuntimeError(
                "cannot downgrade posting_rule_templates_event_type_check while "
                "direct_bank_expense rows still exist"
            )
        direct_event_exists = bind.execute(
            sa.text(
                """
                SELECT 1
                  FROM accounting_events
                 WHERE event_type = 'direct_bank_expense'
                 LIMIT 1
                """
            )
        ).scalar_one_or_none()
        if direct_event_exists is not None:
            raise RuntimeError(
                "cannot downgrade accounting_events_event_type_check while "
                "direct_bank_expense rows still exist"
            )

    _replace_check_constraint(
        table_name="posting_rule_templates",
        constraint_name="posting_rule_templates_event_type_check",
        rule=_LEGACY_POSTING_EVENT_TYPE_RULE,
    )
    _replace_check_constraint(
        table_name="accounting_events",
        constraint_name="accounting_events_event_type_check",
        rule=_LEGACY_POSTING_EVENT_TYPE_RULE,
    )
