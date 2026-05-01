"""Merge the two 0025 branches to restore a single migration head chain.

迁移边界：
1. 这个 revision 只做分支合流，不做任何 DDL / DML 变更；
2. 目的是把 `normalize_role_aliases` 与 `expand_chat_session_ref` 两条分支统一到一条主链；
3. 修复后 `alembic upgrade head` 不再因为重复 revision 或多头冲突失败。
"""

from __future__ import annotations

revision = "20260421_0025b"
down_revision = ("20260421_0025", "20260421_0025a")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 中文注释：merge revision 只维护拓扑关系，执行阶段不应包含副作用逻辑。
    pass


def downgrade() -> None:
    # 中文注释：降级到该点时会自动回到两个父分支，本函数无需额外动作。
    pass
