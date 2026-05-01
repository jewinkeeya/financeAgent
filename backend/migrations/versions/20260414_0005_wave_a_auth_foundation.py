"""freeze wave a auth foundation"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260414_0005"
down_revision = "20260411_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Sessions 增补 actor_type / share_scope，确保 AUTH_ENABLED 双模式
    # 都能恢复同一份 auth_context，而不是把分享链路塞进临时 header。
    with op.batch_alter_table("sessions", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column(
                "actor_type",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'user'"),
            )
        )
        batch_op.add_column(sa.Column("share_scope", sa.JSON(), nullable=True))

    # Teams 绑定表在 Wave A 一次性补齐稳定标识、会话引用和临时邮箱补绑状态，
    # 后续 Wave B/C/D 只能消费这些字段，不再重定义语义。
    with op.batch_alter_table("teams_user_bindings", recreate="always") as batch_op:
        batch_op.alter_column("teams_tenant_id", existing_type=sa.String(length=128), nullable=True)
        batch_op.add_column(sa.Column("teams_object_id", sa.String(length=128), nullable=True))
        batch_op.add_column(
            sa.Column("teams_conversation_id", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(sa.Column("teams_user_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("conversation_reference", sa.JSON(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "binding_status",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'active'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "matched_by",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'tid_oid'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("teams_user_bindings", recreate="always") as batch_op:
        batch_op.drop_column("updated_at")
        batch_op.drop_column("matched_by")
        batch_op.drop_column("binding_status")
        batch_op.drop_column("conversation_reference")
        batch_op.drop_column("teams_user_name")
        batch_op.drop_column("teams_conversation_id")
        batch_op.drop_column("teams_object_id")
        batch_op.alter_column(
            "teams_tenant_id",
            existing_type=sa.String(length=128),
            nullable=False,
        )

    with op.batch_alter_table("sessions", recreate="always") as batch_op:
        batch_op.drop_column("share_scope")
        batch_op.drop_column("actor_type")
