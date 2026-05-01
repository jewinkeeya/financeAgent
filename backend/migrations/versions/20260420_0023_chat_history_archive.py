"""Create chat history archive tables for Main Chat and Teams Bot.

迁移边界：
1. 新增 `chat_sessions` / `chat_messages` 两张归档表，不改动既有 auth/session 真相；
2. `channel` 继续沿用正式权限语义，`client_platform` 单独表达 web/desktop/team_bot 入口；
3. Main Chat 与 Teams Bot 都写入统一模型，但回放查询按入口端物理隔离。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260420_0023"
down_revision = "20260420_0022"
branch_labels = None
depends_on = None


def _has_table(table_name: str) -> bool:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return table_name in inspector.get_table_names()


def upgrade() -> None:
    """Create unified chat archive tables."""

    if not _has_table("chat_sessions"):
        op.create_table(
            "chat_sessions",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("company_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("agent_id", sa.String(length=64), nullable=False),
            sa.Column("thread_id", sa.String(length=128), nullable=False),
            sa.Column("channel", sa.String(length=32), nullable=False),
            sa.Column("client_platform", sa.String(length=32), nullable=False),
            sa.Column("entry_point", sa.String(length=32), nullable=False),
            sa.Column("session_ref", sa.String(length=128), nullable=True),
            sa.Column(
                "last_message_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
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
            sa.ForeignKeyConstraint(
                ["company_id"],
                ["companies.id"],
                name=op.f("fk_chat_sessions_company_id_companies"),
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
                name=op.f("fk_chat_sessions_user_id_users"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_sessions")),
            sa.UniqueConstraint(
                "company_id",
                "user_id",
                "agent_id",
                "thread_id",
                "client_platform",
                "entry_point",
                name="uq_chat_sessions_scope",
            ),
        )
        op.create_index(
            "ix_chat_sessions_user_recent",
            "chat_sessions",
            ["company_id", "user_id", "client_platform", "entry_point", "last_message_at"],
            unique=False,
        )

    if _has_table("chat_messages"):
        return

    op.create_table(
        "chat_messages",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("chat_session_id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("client_platform", sa.String(length=32), nullable=False),
        sa.Column("entry_point", sa.String(length=32), nullable=False),
        sa.Column("message_role", sa.String(length=32), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("source_message_id", sa.String(length=128), nullable=True),
        sa.Column("content_json", sa.JSON(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column(
            "text_preview",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["chat_session_id"],
            ["chat_sessions.id"],
            name=op.f("fk_chat_messages_chat_session_id_chat_sessions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_chat_messages_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_chat_messages_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_chat_messages")),
        sa.UniqueConstraint(
            "chat_session_id",
            "sequence_no",
            name="uq_chat_messages_session_sequence",
        ),
    )
    op.create_index(
        "ix_chat_messages_session_sequence",
        "chat_messages",
        ["chat_session_id", "sequence_no"],
        unique=False,
    )
    op.create_index(
        "ix_chat_messages_platform_entry",
        "chat_messages",
        ["client_platform", "entry_point"],
        unique=False,
    )


def downgrade() -> None:
    """Drop unified chat archive tables."""

    if _has_table("chat_messages"):
        op.drop_index("ix_chat_messages_platform_entry", table_name="chat_messages")
        op.drop_index("ix_chat_messages_session_sequence", table_name="chat_messages")
        op.drop_table("chat_messages")

    if _has_table("chat_sessions"):
        op.drop_index("ix_chat_sessions_user_recent", table_name="chat_sessions")
        op.drop_table("chat_sessions")
