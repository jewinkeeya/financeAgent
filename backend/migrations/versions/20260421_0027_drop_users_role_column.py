"""Drop stray users.role column so role truth only lives in user_company_access.

中文说明：
1. 当前仓库的 `20260421_0026` 真相模型已经不再要求 `users.role`；
2. 但在本地调试或早期工作树里，部分数据库可能已经跑过旧版 `0026` 并留下该列；
3. 本 revision 专门把这类“漂移列”清理掉，确保所有库最终都收敛到同一 schema。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260421_0027"
down_revision = "20260421_0026"
branch_labels = None
depends_on = None


def _users_has_role_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(column["name"] == "role" for column in inspector.get_columns("users"))


def upgrade() -> None:
    """Repair databases that still carry the removed users.role column."""

    if not _users_has_role_column():
        return

    # 中文注释：这里使用 batch alter，是为了兼容 SQLite 与 PostgreSQL 两种执行环境。
    # 当前 revision 的目标不是重建用户表，而是只删除已经被废弃的漂移列。
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("role")


def downgrade() -> None:
    """No-op.

    中文注释：
    当前仓库中的 `20260421_0026` 目标 schema 本身就不再包含 `users.role`。
    因此从 `0027` 回退到 `0026` 时，不应该重新制造一列已经废弃的角色快照字段。
    """

    return
