"""repair preset_keyword_rule_overrides primary key drift

Revision ID: 20260423_0031
Revises: 20260423_0030
Create Date: 2026-04-23 14:30:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20260423_0031"
down_revision = "20260423_0030"
branch_labels = None
depends_on = None

_LEGACY_TABLE_NAME = "preset_keyword_rule_overrides"
_LEGACY_BACKUP_TABLE_NAME = "preset_keyword_rule_overrides_legacy_id_bak"


def upgrade() -> None:
    """把历史 `id` 主键版本重建为正式 `override_id` 结构。

    根因：
    - docs/sql 与真实 PostgreSQL 初始化脚本已经收口到 `override_id BIGSERIAL`
    - 但 Wave B 早期 Alembic / runtime schema 仍把这张表定义成字符串 `id`
    - 结果 SQLAlchemy `select(table)` 会继续生成 `table.id`，在正式库上直接报
      `UndefinedColumn: column preset_keyword_rule_overrides.id does not exist`

    修复策略：
    1. 只在检测到 legacy `id` 且缺少 `override_id` 时触发；
    2. 先把业务语义列读到内存，避免跨数据库方言写复杂 DDL；
    3. 重建为正式结构后回灌数据，让旧环境和新环境统一到同一真相源。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    table_names = set(inspector.get_table_names())
    if _LEGACY_TABLE_NAME not in table_names:
        return

    columns = {
        column["name"] for column in inspector.get_columns(_LEGACY_TABLE_NAME)
    }
    if "override_id" in columns and "id" not in columns:
        return
    if "id" not in columns:
        return

    legacy_rows = list(
        bind.execute(
            sa.text(
                """
                SELECT rule_id,
                       industry_type,
                       override_pcg_code,
                       confidence_override,
                       priority_override,
                       override_reason,
                       created_at,
                       updated_at
                  FROM preset_keyword_rule_overrides
                 ORDER BY rule_id, industry_type
                """
            )
        ).mappings()
    )

    if _LEGACY_BACKUP_TABLE_NAME in table_names:
        op.drop_table(_LEGACY_BACKUP_TABLE_NAME)
    op.rename_table(_LEGACY_TABLE_NAME, _LEGACY_BACKUP_TABLE_NAME)

    op.create_table(
        _LEGACY_TABLE_NAME,
        sa.Column(
            "override_id",
            sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        sa.Column("rule_id", sa.String(length=64), nullable=False),
        sa.Column("industry_type", sa.String(length=64), nullable=False),
        sa.Column("override_pcg_code", sa.String(length=16), nullable=False),
        sa.Column("confidence_override", sa.Numeric(4, 3), nullable=True),
        sa.Column("priority_override", sa.Integer(), nullable=True),
        sa.Column("override_reason", sa.Text(), nullable=True),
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
        sa.CheckConstraint(
            "confidence_override >= 0 AND confidence_override <= 1",
            name="preset_keyword_rule_overrides_confidence_override_check",
        ),
        sa.ForeignKeyConstraint(
            ["override_pcg_code"],
            ["pcg_categories.pcg_code"],
            name=op.f("fk_preset_keyword_rule_overrides_override_pcg_code_pcg_categories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["preset_keyword_rules.rule_id"],
            name=op.f("fk_preset_keyword_rule_overrides_rule_id_preset_keyword_rules"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("override_id", name=op.f("pk_preset_keyword_rule_overrides")),
        sa.UniqueConstraint("rule_id", "industry_type", name="uq_rule_industry_override"),
    )
    op.create_index(
        "idx_preset_keyword_rule_overrides_industry",
        _LEGACY_TABLE_NAME,
        ["industry_type"],
        unique=False,
    )

    if legacy_rows:
        bind.execute(
            sa.text(
                """
                INSERT INTO preset_keyword_rule_overrides (
                    rule_id,
                    industry_type,
                    override_pcg_code,
                    confidence_override,
                    priority_override,
                    override_reason,
                    created_at,
                    updated_at
                ) VALUES (
                    :rule_id,
                    :industry_type,
                    :override_pcg_code,
                    :confidence_override,
                    :priority_override,
                    :override_reason,
                    :created_at,
                    :updated_at
                )
                """
            ),
            legacy_rows,
        )

    op.drop_table(_LEGACY_BACKUP_TABLE_NAME)


def downgrade() -> None:
    """为 Alembic 历史回滚链恢复 Wave B 早期 `id` 结构。

    中文说明：
    当前仓库的回滚测试会继续穿过 `20260414_0006`，而该旧迁移的 downgrade
    仍假设 `preset_keyword_rule_overrides` 带有 `id` 主键和 `rule_id` 索引。
    因此这里需要把当前正式结构临时还原成旧结构，保证后续老迁移能顺利把整张表删除。
    """

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    table_names = set(inspector.get_table_names())
    if _LEGACY_TABLE_NAME not in table_names:
        return

    columns = {
        column["name"] for column in inspector.get_columns(_LEGACY_TABLE_NAME)
    }
    if "id" in columns and "override_id" not in columns:
        return
    if "override_id" not in columns:
        return

    current_rows = list(
        bind.execute(
            sa.text(
                """
                SELECT rule_id,
                       industry_type,
                       override_pcg_code,
                       confidence_override,
                       priority_override,
                       override_reason,
                       created_at,
                       updated_at
                  FROM preset_keyword_rule_overrides
                 ORDER BY override_id
                """
            )
        ).mappings()
    )

    if _LEGACY_BACKUP_TABLE_NAME in table_names:
        op.drop_table(_LEGACY_BACKUP_TABLE_NAME)
    op.rename_table(_LEGACY_TABLE_NAME, _LEGACY_BACKUP_TABLE_NAME)

    op.create_table(
        _LEGACY_TABLE_NAME,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("rule_id", sa.String(length=64), nullable=False),
        sa.Column("industry_type", sa.String(length=64), nullable=False),
        sa.Column("override_pcg_code", sa.String(length=16), nullable=False),
        sa.Column("confidence_override", sa.Float(), nullable=True),
        sa.Column("priority_override", sa.Integer(), nullable=True),
        sa.Column("override_reason", sa.Text(), nullable=True),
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
            ["override_pcg_code"],
            ["pcg_categories.pcg_code"],
            name=op.f("fk_preset_keyword_rule_overrides_override_pcg_code_pcg_categories"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["preset_keyword_rules.rule_id"],
            name=op.f("fk_preset_keyword_rule_overrides_rule_id_preset_keyword_rules"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_preset_keyword_rule_overrides")),
        sa.UniqueConstraint(
            "rule_id",
            "industry_type",
            name="uq_preset_keyword_rule_overrides_rule_industry",
        ),
    )
    op.create_index(
        op.f("ix_preset_keyword_rule_overrides_rule_id"),
        _LEGACY_TABLE_NAME,
        ["rule_id"],
        unique=False,
    )

    if current_rows:
        legacy_rows = [
            {
                "id": f"legacy_override_{index}",
                "rule_id": row["rule_id"],
                "industry_type": row["industry_type"],
                "override_pcg_code": row["override_pcg_code"],
                "confidence_override": row["confidence_override"],
                "priority_override": row["priority_override"],
                "override_reason": row["override_reason"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for index, row in enumerate(current_rows, start=1)
        ]
        bind.execute(
            sa.text(
                """
                INSERT INTO preset_keyword_rule_overrides (
                    id,
                    rule_id,
                    industry_type,
                    override_pcg_code,
                    confidence_override,
                    priority_override,
                    override_reason,
                    created_at,
                    updated_at
                ) VALUES (
                    :id,
                    :rule_id,
                    :industry_type,
                    :override_pcg_code,
                    :confidence_override,
                    :priority_override,
                    :override_reason,
                    :created_at,
                    :updated_at
                )
                """
            ),
            legacy_rows,
        )

    op.drop_table(_LEGACY_BACKUP_TABLE_NAME)
