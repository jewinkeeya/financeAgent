"""Drop persisted membership permission_packages and derive them from role at runtime.

迁移边界：
1. `memberships` 仅保留正式角色，去掉历史上的 `permission_packages` 持久化列；
2. 本 revision 创建时，运行时 `AuthContext.permission_packages` 仍由 `role -> policy`
   派生；当前主干已经继续收敛到 `role + allowed_actions + data_scope`，这里保留的是
   历史迁移说明；
3. Settings / diagnostics 展示改为按 role 同源派生，避免 membership 与会话权限双真相。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260421_0024"
down_revision = "20260420_0023"
branch_labels = None
depends_on = None


def _has_column(table_name: str, column_name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def upgrade() -> None:
    """Drop the redundant memberships.permission_packages column when present."""

    if not _has_column("memberships", "permission_packages"):
        return
    op.drop_column("memberships", "permission_packages")


def downgrade() -> None:
    """Recreate memberships.permission_packages and backfill it from role."""

    if _has_column("memberships", "permission_packages"):
        return

    op.add_column(
        "memberships",
        sa.Column("permission_packages", sa.JSON(), nullable=True),
    )

    membership_table = sa.table(
        "memberships",
        sa.column("role", sa.String(length=64)),
        sa.column("permission_packages", sa.JSON()),
    )
    bind = op.get_bind()

    # 中文注释：降级时必须把旧列补回可用值，否则老版本代码恢复后会在 membership
    # 读取阶段拿到空数组或 NULL。这里按当下运行时 role policy 做最小回填。
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.role == "owner")
        .values(permission_packages=["base_access", "finance_access", "manage_access"])
    )
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.role == "finance")
        .values(permission_packages=["base_access", "finance_access"])
    )
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.role == "department_head")
        .values(permission_packages=["base_access"])
    )
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.role == "employee")
        .values(permission_packages=["base_access"])
    )
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.role == "external_reviewer")
        .values(permission_packages=["share_access"])
    )
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.role == "system")
        .values(permission_packages=["manage_access"])
    )
    bind.execute(
        sa.update(membership_table)
        .where(membership_table.c.permission_packages.is_(None))
        .values(permission_packages=["base_access"])
    )
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # 中文注释：SQLite 不支持 `ALTER COLUMN ... SET NOT NULL`，而旧版本代码又依赖
        # `permission_packages` 为非空列。这里统一走 batch recreate，把表重建成目标结构，
        # 既保证 sqlite migration test 可执行，也让 PostgreSQL 与 SQLite 的降级语义保持一致。
        with op.batch_alter_table("memberships", recreate="always") as batch_op:
            batch_op.alter_column(
                "permission_packages",
                existing_type=sa.JSON(),
                nullable=False,
            )
        return
    op.alter_column(
        "memberships",
        "permission_packages",
        existing_type=sa.JSON(),
        nullable=False,
    )
