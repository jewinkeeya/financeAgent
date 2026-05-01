"""Add auth real-flow tables and session support columns.

迁移目标：
1. 为 ``sessions`` 补充撤销时间，支持显式 logout / revoke；
2. 新增 ``auth_login_challenges`` 表，承载邮箱验证码 / magic link 登录挑战。

兼容性说明：
- 活跃 challenge 通过局部唯一索引约束，避免同一身份并发登录挑战；
- downgrade 会删除新增表与字段，因此仅适用于未依赖新链路数据的回退场景。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260414_0008"
down_revision = "20260414_0007"
branch_labels = None
depends_on = None

LOGIN_CHALLENGE_TABLE = "auth_login_challenges"
LOGIN_CHALLENGE_COMPANY_INDEX = "ix_auth_login_challenges_company_id"
LOGIN_CHALLENGE_ACTIVE_UNIQUE_INDEX = "ux_auth_login_challenges_active_email_type"


def _repair_legacy_users_primary_key_column() -> None:
    """把历史库里错误命名的 `users.user_id` 主键列修正回 `id`。

    这段兼容逻辑只服务于未发布开发库的历史脏 schema。
    正常 revision 链不会再次生成 `user_id` 主键，但迁移测试需要保留这个
    repair 钩子，确保 PostgreSQL/SQLite 上都能安全 no-op。
    """

    inspector = sa.inspect(op.get_bind())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "user_id" in user_columns and "id" not in user_columns:
        op.alter_column("users", "user_id", new_column_name="id")


def _ensure_sessions_revoked_at_column() -> None:
    """确保 ``sessions.revoked_at`` 在历史脏库和 fresh 库都能安全对齐。

    有些开发库可能通过旧脚本提前补过 `revoked_at`，但 Alembic 版本号
    仍停在 `20260414_0007`。如果这里不做列存在性检查，batch add_column 会在
    再次升级时抛出 DuplicateColumn，导致 dev-up 阶段无法启动。
    """

    inspector = sa.inspect(op.get_bind())
    session_columns = {column["name"] for column in inspector.get_columns("sessions")}
    if "revoked_at" in session_columns:
        return

    # Session 撤销时间用于 logout 和会话失效追踪。
    with op.batch_alter_table("sessions", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))


def _create_auth_login_challenges_table() -> None:
    """创建登录挑战表及其核心索引。"""

    # 登录挑战单独落表，便于支持挑战状态推进、次数限制和审计追踪。
    op.create_table(
        LOGIN_CHALLENGE_TABLE,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("challenge_type", sa.String(length=32), nullable=False),
        sa.Column("secret_hash", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("5"),
        ),
        sa.Column(
            "delivery_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by_challenge_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_auth_login_challenges_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_auth_login_challenges_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by_challenge_id"],
            [f"{LOGIN_CHALLENGE_TABLE}.id"],
            name=op.f(
                "fk_auth_login_challenges_superseded_by_challenge_id_auth_login_challenges"
            ),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_login_challenges")),
    )
    op.create_index(
        LOGIN_CHALLENGE_COMPANY_INDEX,
        LOGIN_CHALLENGE_TABLE,
        ["company_id"],
        unique=False,
    )
    op.create_index(
        LOGIN_CHALLENGE_ACTIVE_UNIQUE_INDEX,
        LOGIN_CHALLENGE_TABLE,
        ["company_id", "email", "challenge_type"],
        unique=True,
        sqlite_where=sa.text("status = 'issued'"),
    )


def _ensure_auth_login_challenges_schema() -> None:
    """确保登录挑战表在历史脏库/Fresh 库上都可升级到同一形态。

    当前启动故障是开发库中 `auth_login_challenges` 已存在，但
    Alembic 版本仍停在 `20260414_0007`，导致 upgrade 重复建表失败。
    这里按“表/索引逐项补齐”处理：已存在就跳过，不存在就创建，保证迁移幂等。
    """

    inspector = sa.inspect(op.get_bind())
    has_login_challenge_table = inspector.has_table(LOGIN_CHALLENGE_TABLE)

    if not has_login_challenge_table:
        _create_auth_login_challenges_table()
        return

    existing_indexes = {
        index["name"] for index in inspector.get_indexes(LOGIN_CHALLENGE_TABLE)
    }
    if LOGIN_CHALLENGE_COMPANY_INDEX not in existing_indexes:
        # 局部损坏库可能只有表结构没有索引，这里做最小补齐，
        # 避免 company 维度 challenge 查询退化成全表扫描。
        op.create_index(
            LOGIN_CHALLENGE_COMPANY_INDEX,
            LOGIN_CHALLENGE_TABLE,
            ["company_id"],
            unique=False,
        )
    if LOGIN_CHALLENGE_ACTIVE_UNIQUE_INDEX not in existing_indexes:
        # active challenge 唯一索引保证同公司同邮箱同类型只会有一个
        # `issued` 记录，防止并发登录请求产生重复挑战。
        op.create_index(
            LOGIN_CHALLENGE_ACTIVE_UNIQUE_INDEX,
            LOGIN_CHALLENGE_TABLE,
            ["company_id", "email", "challenge_type"],
            unique=True,
            sqlite_where=sa.text("status = 'issued'"),
        )


def upgrade() -> None:
    """Apply the schema required by the real auth invitation/login flow."""

    _repair_legacy_users_primary_key_column()
    _ensure_sessions_revoked_at_column()
    _ensure_auth_login_challenges_schema()


def downgrade() -> None:
    """Rollback the real auth flow schema additions."""

    # 按“索引 -> 表 -> 字段”的逆序清理，降低 SQLite batch rebuild 风险。
    op.drop_index(
        "ux_auth_login_challenges_active_email_type",
        table_name="auth_login_challenges",
    )
    op.drop_index(
        op.f("ix_auth_login_challenges_company_id"),
        table_name="auth_login_challenges",
    )
    op.drop_table("auth_login_challenges")

    # 最后移除 sessions.revoked_at，恢复旧 schema。
    with op.batch_alter_table("sessions", recreate="always") as batch_op:
        batch_op.drop_column("revoked_at")
