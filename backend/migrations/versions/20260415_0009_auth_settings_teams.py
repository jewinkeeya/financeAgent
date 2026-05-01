"""Add company profile settings and Teams integration storage.

迁移目标：
1. 将激活页提交的公司资料落到 ``settings``，避免只更新公司名称；
2. 为用户补 ``display_name``，支撑 Teams 同步和设置页成员展示；
3. 新增 Teams 集成密钥表与同步运行记录，保证密钥不进入通用 settings。

兼容性说明：
- 新增 ``settings`` 字段都有保守默认值，历史 company shell 可直接读取；
- ``company_teams_integrations`` 使用 company_id 单行主键，当前阶段每家公司只保存
  一套 Teams 应用凭据，后续多租户/多应用可再迁移扩展；
- downgrade 会删除 Teams 集成和同步记录，仅适用于尚未依赖 Teams 同步数据的回退。
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "20260415_0009"
down_revision = "20260414_0008"
branch_labels = None
depends_on = None

TEAMS_INTEGRATION_TABLE = "company_teams_integrations"
TEAM_SYNC_RUN_TABLE = "team_sync_runs"
TEAM_SYNC_RUN_COMPANY_INDEX = "ix_team_sync_runs_company_id"


def _ensure_users_display_name_column() -> None:
    """确保 users.display_name 存在，并兼容 PostgreSQL 直接加列路径。

    SQLite 仍然使用 batch recreate，避免旧版本 SQLite 对
    ALTER TABLE 能力不足；PostgreSQL 则走直接 `ADD COLUMN`，减少在
    外键密集表上整表重建带来的约束扰动。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "display_name" in user_columns:
        # 历史脏库可能已经提前补过 display_name；这里必须幂等跳过，
        # 否则会在 upgrade 时触发 DuplicateColumn。
        return

    if bind.dialect.name == "postgresql":
        op.add_column(
            "users",
            sa.Column("display_name", sa.String(length=255), nullable=True),
        )
        return

    with op.batch_alter_table("users", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("display_name", sa.String(length=255), nullable=True))


def _ensure_settings_profile_columns() -> None:
    """确保 settings 上 profile 字段齐全。

    某些开发库可能只补了部分列（例如只补了 `updated_at`），
    这里按“缺哪个补哪个”执行，避免一次性 batch add 导致重复列异常。
    """

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("settings"):
        # 部分历史开发库可能已经提前执行过“settings 合并到 companies”
        # 的线下修复，导致表已被移除但 Alembic 版本仍落后。此处必须允许 no-op，
        # 否则会在补齐阶段因 NoSuchTableError 中断整条升级链路。
        return

    settings_columns = {column["name"] for column in inspector.get_columns("settings")}
    missing_columns: list[sa.Column[Any]] = []

    if "main_business_code" not in settings_columns:
        missing_columns.append(
            sa.Column(
                "main_business_code",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'unknown'"),
            )
        )
    if "company_scale_code" not in settings_columns:
        missing_columns.append(
            sa.Column(
                "company_scale_code",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'1_10'"),
            )
        )
    if "default_locale" not in settings_columns:
        missing_columns.append(
            sa.Column(
                "default_locale",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'en-US'"),
            )
        )
    if "updated_at" not in settings_columns:
        missing_columns.append(
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )
    if not missing_columns:
        return

    with op.batch_alter_table("settings", recreate="always") as batch_op:
        for column in missing_columns:
            batch_op.add_column(column)


def _ensure_company_teams_integrations_table() -> None:
    """确保 Teams 集成密钥表存在。"""

    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(TEAMS_INTEGRATION_TABLE):
        return

    # Teams 凭据独立成表，避免把 secret 材料混到前端可读的公司 settings payload。
    op.create_table(
        TEAMS_INTEGRATION_TABLE,
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("teams_tenant_id", sa.String(length=128), nullable=False),
        sa.Column("client_id", sa.String(length=128), nullable=False),
        sa.Column("secret_ciphertext", sa.Text(), nullable=False),
        sa.Column("secret_last_four", sa.String(length=8), nullable=False),
        sa.Column(
            "connection_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'configured'"),
        ),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_error", sa.Text(), nullable=True),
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
            name=op.f("fk_company_teams_integrations_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("company_id", name=op.f("pk_company_teams_integrations")),
    )


def _ensure_team_sync_runs_schema() -> None:
    """确保 Teams 同步运行表和 company_id 索引存在。"""

    inspector = sa.inspect(op.get_bind())
    has_team_sync_run_table = inspector.has_table(TEAM_SYNC_RUN_TABLE)
    if not has_team_sync_run_table:
        # 同步运行记录只保存汇总状态，不保存外部目录响应原文，降低敏感数据扩散面。
        op.create_table(
            TEAM_SYNC_RUN_TABLE,
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("company_id", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "imported_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column(
                "updated_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column(
                "failed_count",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.ForeignKeyConstraint(
                ["company_id"],
                ["companies.id"],
                name=op.f("fk_team_sync_runs_company_id_companies"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id", name=op.f("pk_team_sync_runs")),
        )

    current_indexes = {index["name"] for index in inspector.get_indexes(TEAM_SYNC_RUN_TABLE)}
    if TEAM_SYNC_RUN_COMPANY_INDEX not in current_indexes:
        # company_id 索引用于按公司查询最新 sync run，缺失会导致列表页
        # 查询性能显著退化，这里在“表已存在但索引缺失”场景补齐索引。
        op.create_index(
            TEAM_SYNC_RUN_COMPANY_INDEX,
            TEAM_SYNC_RUN_TABLE,
            ["company_id"],
            unique=False,
        )


def upgrade() -> None:
    """Apply company profile and Teams integration schema additions."""

    # 用户显示名是 Teams 同步导入后的首选展示字段；允许为空以兼容历史账号。
    _ensure_users_display_name_column()
    _ensure_settings_profile_columns()
    _ensure_company_teams_integrations_table()
    _ensure_team_sync_runs_schema()


def downgrade() -> None:
    """Rollback company profile and Teams integration schema additions."""

    inspector = sa.inspect(op.get_bind())

    if inspector.has_table(TEAM_SYNC_RUN_TABLE):
        team_sync_run_indexes = {
            index["name"] for index in inspector.get_indexes(TEAM_SYNC_RUN_TABLE)
        }
        if TEAM_SYNC_RUN_COMPANY_INDEX in team_sync_run_indexes:
            op.drop_index(TEAM_SYNC_RUN_COMPANY_INDEX, table_name=TEAM_SYNC_RUN_TABLE)
        op.drop_table(TEAM_SYNC_RUN_TABLE)

    if inspector.has_table(TEAMS_INTEGRATION_TABLE):
        op.drop_table(TEAMS_INTEGRATION_TABLE)

    if inspector.has_table("settings"):
        settings_columns = {column["name"] for column in inspector.get_columns("settings")}
        removable_settings_columns = [
            column_name
            for column_name in (
                "updated_at",
                "default_locale",
                "company_scale_code",
                "main_business_code",
            )
            if column_name in settings_columns
        ]
        if removable_settings_columns:
            with op.batch_alter_table("settings", recreate="always") as batch_op:
                for column_name in removable_settings_columns:
                    batch_op.drop_column(column_name)

    users_columns = {column["name"] for column in inspector.get_columns("users")}
    if "display_name" in users_columns:
        with op.batch_alter_table("users", recreate="always") as batch_op:
            batch_op.drop_column("display_name")
