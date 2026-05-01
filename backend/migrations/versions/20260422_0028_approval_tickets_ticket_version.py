"""Add ticket_version to approval_tickets.

中文说明：
审批并发版本号统一收口到 approval_tickets 主表，替代 workflow 快照里的版本真相。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260422_0028"
down_revision = "20260421_0027"
branch_labels = None
depends_on = None

_TICKET_TABLE = "approval_tickets"
_VERSION_COLUMN = "ticket_version"


def upgrade() -> None:
    # 中文注释：审批提交前并发校验依赖主表版本号；默认值设为 1。
    op.add_column(
        _TICKET_TABLE,
        sa.Column(
            _VERSION_COLUMN,
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )


def downgrade() -> None:
    op.drop_column(_TICKET_TABLE, _VERSION_COLUMN)

