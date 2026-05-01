"""Expand teams_user_bindings with Teams profile snapshot fields.

Revision ID: 20260418_0021
Revises: 20260418_0020
Create Date: 2026-04-18 23:10:00.000000
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "20260418_0021"
down_revision = "20260418_0020"
branch_labels = None
depends_on = None

TEAMS_USER_BINDINGS_TABLE = "teams_user_bindings"
TEAMS_USER_BINDINGS_BINDING_INDEX = (
    "ux_teams_user_bindings_company_binding_id_not_null"
)


def upgrade() -> None:
    """为 Teams 绑定表补齐目录画像与审批链所需字段。"""

    _ensure_teams_user_bindings_profile_columns()
    _ensure_teams_user_bindings_binding_index()


def downgrade() -> None:
    """回滚本次新增的 Teams 画像字段与唯一索引。"""

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TEAMS_USER_BINDINGS_TABLE):
        return

    current_indexes = {
        index["name"] for index in inspector.get_indexes(TEAMS_USER_BINDINGS_TABLE)
    }
    if TEAMS_USER_BINDINGS_BINDING_INDEX in current_indexes:
        op.drop_index(
            TEAMS_USER_BINDINGS_BINDING_INDEX,
            table_name=TEAMS_USER_BINDINGS_TABLE,
        )

    removable_columns = [
        column_name
        for column_name in (
            "teams_employee_id",
            "teams_office_location",
            "teams_account_enabled",
            "teams_profile_synced_at",
            "teams_photo_storage_key",
            "manager_email",
            "manager_name",
            "manager_teams_user_id",
            "manager_binding_id",
            "teams_job_title",
            "teams_department",
            "teams_user_principal_name",
            "teams_email",
            "binding_id",
        )
        if column_name
        in {column["name"] for column in inspector.get_columns(TEAMS_USER_BINDINGS_TABLE)}
    ]
    if not removable_columns:
        return

    with op.batch_alter_table(TEAMS_USER_BINDINGS_TABLE, recreate="always") as batch_op:
        for column_name in removable_columns:
            batch_op.drop_column(column_name)


def _ensure_teams_user_bindings_profile_columns() -> None:
    """按缺列补齐 Teams 绑定画像字段，并兼容 SQLite/PostgreSQL。"""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(TEAMS_USER_BINDINGS_TABLE):
        return

    current_columns = {
        column["name"] for column in inspector.get_columns(TEAMS_USER_BINDINGS_TABLE)
    }
    missing_columns: list[sa.Column[Any]] = []

    if "binding_id" not in current_columns:
        missing_columns.append(sa.Column("binding_id", sa.String(length=320), nullable=True))
    if "teams_email" not in current_columns:
        missing_columns.append(sa.Column("teams_email", sa.String(length=320), nullable=True))
    if "teams_user_principal_name" not in current_columns:
        missing_columns.append(
            sa.Column("teams_user_principal_name", sa.String(length=320), nullable=True)
        )
    if "teams_department" not in current_columns:
        missing_columns.append(
            sa.Column("teams_department", sa.String(length=255), nullable=True)
        )
    if "teams_job_title" not in current_columns:
        missing_columns.append(sa.Column("teams_job_title", sa.String(length=255), nullable=True))
    if "manager_binding_id" not in current_columns:
        missing_columns.append(
            sa.Column("manager_binding_id", sa.String(length=320), nullable=True)
        )
    if "manager_teams_user_id" not in current_columns:
        missing_columns.append(
            sa.Column("manager_teams_user_id", sa.String(length=128), nullable=True)
        )
    if "manager_name" not in current_columns:
        missing_columns.append(sa.Column("manager_name", sa.String(length=255), nullable=True))
    if "manager_email" not in current_columns:
        missing_columns.append(sa.Column("manager_email", sa.String(length=320), nullable=True))
    if "teams_photo_storage_key" not in current_columns:
        missing_columns.append(
            sa.Column("teams_photo_storage_key", sa.String(length=512), nullable=True)
        )
    if "teams_profile_synced_at" not in current_columns:
        missing_columns.append(
            sa.Column("teams_profile_synced_at", sa.DateTime(timezone=True), nullable=True)
        )
    if "teams_account_enabled" not in current_columns:
        missing_columns.append(sa.Column("teams_account_enabled", sa.Boolean(), nullable=True))
    if "teams_office_location" not in current_columns:
        missing_columns.append(
            sa.Column("teams_office_location", sa.String(length=255), nullable=True)
        )
    if "teams_employee_id" not in current_columns:
        missing_columns.append(
            sa.Column("teams_employee_id", sa.String(length=128), nullable=True)
        )
    if not missing_columns:
        return

    # 中文注释：
    # SQLite 历史版本对 `ALTER TABLE ADD COLUMN` 与约束/外键组合支持较弱，
    # 而 PostgreSQL 直接加列成本更低。这里沿用仓库既有策略：PostgreSQL 直加，
    # SQLite 走 batch recreate，保证老开发库也能稳定升级。
    if bind.dialect.name == "postgresql":
        for column in missing_columns:
            op.add_column(TEAMS_USER_BINDINGS_TABLE, column)
        return

    with op.batch_alter_table(TEAMS_USER_BINDINGS_TABLE, recreate="always") as batch_op:
        for column in missing_columns:
            batch_op.add_column(column)


def _ensure_teams_user_bindings_binding_index() -> None:
    """确保 `(company_id, binding_id)` 的非空唯一索引存在。"""

    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TEAMS_USER_BINDINGS_TABLE):
        return

    current_indexes = {
        index["name"] for index in inspector.get_indexes(TEAMS_USER_BINDINGS_TABLE)
    }
    if TEAMS_USER_BINDINGS_BINDING_INDEX in current_indexes:
        return

    # 中文注释：
    # `binding_id` 在“仅邮箱兜底、尚无 tid/oid”阶段允许为空。
    # 因此不能做普通 unique constraint，只能做“非空时唯一”的部分索引，
    # 既允许历史临时绑定存在，也能约束真正稳定的 Teams 外部身份键不重复。
    op.create_index(
        TEAMS_USER_BINDINGS_BINDING_INDEX,
        TEAMS_USER_BINDINGS_TABLE,
        ["company_id", "binding_id"],
        unique=True,
        sqlite_where=sa.text("binding_id IS NOT NULL"),
        postgresql_where=sa.text("binding_id IS NOT NULL"),
    )
