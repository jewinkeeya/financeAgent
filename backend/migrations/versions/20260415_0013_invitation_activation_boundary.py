"""Keep unpublished invitation history continuous after single-table cleanup.

迁移目标：
1. 保留既有 revision 编号，避免未发布开发链上的依赖断裂；
2. 不再执行任何旧 ``company_invitations`` 退役逻辑，因为系统已直接采用
   `company_activation_invitations` 单表模型。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260415_0013"
down_revision = "20260415_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Upgrade old live/dev databases from the legacy invitation table to the single-table model.

    当前代码线已经把 `company_activation_invitations` 作为唯一真相源，
    但某些已存在开发库仍停留在旧 revision，库里只存在 `company_invitations`。
    这里必须做“按现库形态纠偏”的条件迁移：如果新表缺失则创建，如果旧表仍在则删除，
    从而同时兼容 fresh DB 和已跑过旧 migration 的开发 DB。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    has_activation_table = inspector.has_table("company_activation_invitations")
    has_legacy_table = inspector.has_table("company_invitations")

    if not has_activation_table:
        op.create_table(
            "company_activation_invitations",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("target_email", sa.String(length=320), nullable=False),
            sa.Column("invite_code_digest", sa.String(length=128), nullable=False),
            sa.Column(
                "delivery_mode",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'magic_link'"),
            ),
            sa.Column(
                "status",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'pending'"),
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_delivery_error", sa.Text(), nullable=True),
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
            sa.PrimaryKeyConstraint("id", name=op.f("pk_company_activation_invitations")),
        )
        op.create_index(
            "ux_company_activation_invitations_active_target_email",
            "company_activation_invitations",
            ["target_email"],
            unique=True,
            sqlite_where=sa.text("status = 'pending'"),
            postgresql_where=sa.text("status = 'pending'"),
        )
        op.create_index(
            "ux_company_activation_invitations_pending_code_digest",
            "company_activation_invitations",
            ["invite_code_digest"],
            unique=True,
            sqlite_where=sa.text("status = 'pending'"),
            postgresql_where=sa.text("status = 'pending'"),
        )

    if has_legacy_table:
        op.drop_table("company_invitations")


def downgrade() -> None:
    """No-op because this unpublished revision only keeps history continuous."""
