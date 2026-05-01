"""Normalize legacy sme_* role aliases and keep department-head data path ready.

迁移边界：
1. 把历史 `sme_owner / sme_finance / sme_employee` 持久化值统一收敛为
   `owner / finance / employee`；
2. 不新增角色列，继续复用现有 varchar role 字段；
3. 为 `department_head` 留出现有 role 列承载空间，后续业务只写 canonical 值。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260421_0025"
down_revision = "20260421_0024"
branch_labels = None
depends_on = None


def _has_table(table_name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return table_name in set(inspector.get_table_names())


def _has_column(table_name: str, column_name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if table_name not in set(inspector.get_table_names()):
        return False
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def _normalize_column(*, table_name: str, column_name: str) -> None:
    if not _has_column(table_name, column_name):
        return
    bind = op.get_bind()
    table = sa.table(table_name, sa.column(column_name, sa.String(length=64)))
    bind.execute(
        sa.update(table)
        .where(table.c[column_name] == "sme_owner")
        .values({column_name: "owner"})
    )
    bind.execute(
        sa.update(table)
        .where(table.c[column_name] == "sme_finance")
        .values({column_name: "finance"})
    )
    bind.execute(
        sa.update(table)
        .where(table.c[column_name] == "sme_employee")
        .values({column_name: "employee"})
    )


def upgrade() -> None:
    """Normalize legacy role aliases in persisted operational tables."""

    # 中文注释：不同环境的表集可能因 demo 裁剪、SQLite 测试基线或历史迁移停留
    # 在不同版本。这里逐表逐列探测，保证迁移在缺表环境里保持幂等和可重复执行。
    for table_name, column_name in (
        ("memberships", "role"),
        ("jobs", "required_actor_role"),
        ("notifications", "required_actor_role"),
        ("work_items", "assignee_role"),
        ("audit_logs", "actor_role"),
        ("analysis_query_logs", "role"),
    ):
        _normalize_column(table_name=table_name, column_name=column_name)


def downgrade() -> None:
    """Restore the legacy sme_* aliases for historical environments if needed."""

    # 中文注释：降级时只恢复历史别名，不触碰新的 `department_head` 记录；
    # 否则会把已上线的新审批链路错误回写成旧模型无法识别的状态。
    bind = op.get_bind()
    for table_name, column_name, canonical, legacy in (
        ("memberships", "role", "owner", "sme_owner"),
        ("memberships", "role", "finance", "sme_finance"),
        ("memberships", "role", "employee", "sme_employee"),
        ("jobs", "required_actor_role", "owner", "sme_owner"),
        ("jobs", "required_actor_role", "finance", "sme_finance"),
        ("jobs", "required_actor_role", "employee", "sme_employee"),
        ("notifications", "required_actor_role", "owner", "sme_owner"),
        ("notifications", "required_actor_role", "finance", "sme_finance"),
        ("notifications", "required_actor_role", "employee", "sme_employee"),
        ("work_items", "assignee_role", "owner", "sme_owner"),
        ("work_items", "assignee_role", "finance", "sme_finance"),
        ("work_items", "assignee_role", "employee", "sme_employee"),
        ("audit_logs", "actor_role", "owner", "sme_owner"),
        ("audit_logs", "actor_role", "finance", "sme_finance"),
        ("audit_logs", "actor_role", "employee", "sme_employee"),
        ("analysis_query_logs", "role", "owner", "sme_owner"),
        ("analysis_query_logs", "role", "finance", "sme_finance"),
        ("analysis_query_logs", "role", "employee", "sme_employee"),
    ):
        if not _has_column(table_name, column_name):
            continue
        table = sa.table(table_name, sa.column(column_name, sa.String(length=64)))
        bind.execute(
            sa.update(table)
            .where(table.c[column_name] == canonical)
            .values({column_name: legacy})
        )
