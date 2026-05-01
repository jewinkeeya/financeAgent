"""Merge company workspace settings into companies and drop settings.

迁移目标：
1. 让 `companies` 成为企业主数据与 workspace 级设置的唯一真相源；
2. 把 `settings` 中仍被运行时代码消费的字段回填到 `companies`；
3. 为 downgrade 保留可重建信息：缺失的会计画像行会补写到
   `company_accounting_profiles`，这样回退时仍能恢复 `settings.accounting_standard /
   industry_type`。

兼容性说明：
- 新代码升级后不再读取 `settings`，因此 upgrade 结束时会直接删除该表；
- downgrade 会基于 `companies + company_accounting_profiles` 重新构建 `settings`；
- 这条 migration 只搬迁当前真实链路仍消费的字段，不引入新的邀请或设置语义。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260416_0016"
down_revision = "20260416_0015"
branch_labels = None
depends_on = None


def _add_companies_updated_at_column(*, dialect_name: str) -> None:
    """为 companies 增加 updated_at，并兼容 SQLite 的 ALTER TABLE 限制。

    SQLite 不允许通过 `ADD COLUMN` 增加带 `CURRENT_TIMESTAMP`
    这类非常量默认值的非空列；因此这里在 SQLite 上退化为“先加可空列，
    再由后续数据回填”，保证历史升级路径可走通。fresh DB 的严格默认值由
    head schema 和全量建库路径保证。
    """

    if dialect_name == "sqlite":
        op.add_column(
            "companies",
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
        return

    op.add_column(
        "companies",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )


def upgrade() -> None:
    """把 workspace 级设置字段并入 companies，并删除旧 settings 表。"""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    dialect_name = bind.dialect.name
    company_columns = {column["name"] for column in inspector.get_columns("companies")}

    # 这里显式按列补齐而不是整表 recreate，
    # 是为了避免 `companies` 作为被大量外键引用的核心租户表时，
    # 在 PostgreSQL/SQLite 上触发整表重建带来的约束级联风险。
    if "main_business_code" not in company_columns:
        op.add_column(
            "companies",
            sa.Column(
                "main_business_code",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'unknown'"),
            ),
        )
    if "company_scale_code" not in company_columns:
        op.add_column(
            "companies",
            sa.Column(
                "company_scale_code",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'1_10'"),
            ),
        )
    if "default_locale" not in company_columns:
        op.add_column(
            "companies",
            sa.Column(
                "default_locale",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'en-US'"),
            ),
        )
    if "consent_agreed_at" not in company_columns:
        op.add_column(
            "companies",
            sa.Column("consent_agreed_at", sa.DateTime(timezone=True), nullable=True),
        )
    if "updated_at" not in company_columns:
        _add_companies_updated_at_column(dialect_name=dialect_name)

    if not inspector.has_table("settings"):
        return

    companies = sa.table(
        "companies",
        sa.column("id", sa.String(length=64)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("main_business_code", sa.String(length=64)),
        sa.column("company_scale_code", sa.String(length=32)),
        sa.column("default_locale", sa.String(length=16)),
        sa.column("consent_agreed_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    settings = sa.table(
        "settings",
        sa.column("company_id", sa.String(length=64)),
        sa.column("accounting_standard", sa.String(length=64)),
        sa.column("industry_type", sa.String(length=64)),
        sa.column("main_business_code", sa.String(length=64)),
        sa.column("company_scale_code", sa.String(length=32)),
        sa.column("default_locale", sa.String(length=16)),
        sa.column("consent_agreed_at", sa.DateTime(timezone=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    company_accounting_profiles = sa.table(
        "company_accounting_profiles",
        sa.column("company_id", sa.String(length=64)),
        sa.column("accounting_standard", sa.String(length=32)),
        sa.column("industry_type", sa.String(length=64)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )

    settings_rows = bind.execute(sa.select(settings)).mappings().all()
    profile_company_ids = set()
    if inspector.has_table("company_accounting_profiles"):
        profile_company_ids = {
            str(row["company_id"])
            for row in bind.execute(
                sa.select(company_accounting_profiles.c.company_id)
            ).mappings().all()
        }

    for row in settings_rows:
        company_id = str(row["company_id"])
        merged_main_business_code = str(
            row["main_business_code"] or row["industry_type"] or "unknown"
        )
        merged_company_scale_code = str(row["company_scale_code"] or "1_10")
        merged_default_locale = str(row["default_locale"] or "en-US")
        merged_updated_at = row["updated_at"] or row["created_at"] or bind.execute(
            sa.select(companies.c.created_at).where(companies.c.id == company_id)
        ).scalar_one_or_none()

        bind.execute(
            companies.update()
            .where(companies.c.id == company_id)
            .values(
                main_business_code=merged_main_business_code,
                company_scale_code=merged_company_scale_code,
                default_locale=merged_default_locale,
                consent_agreed_at=row["consent_agreed_at"],
                updated_at=merged_updated_at,
            )
        )

        # 老库如果只存在 `settings` 但还没有 `company_accounting_profiles`，
        # upgrade 后运行时代码就会缺失会计画像。这里补一个最小 profile，
        # 把 downgrade 所需的 accounting/industry 信息也一起保留下来。
        if (
            inspector.has_table("company_accounting_profiles")
            and company_id not in profile_company_ids
        ):
            bind.execute(
                company_accounting_profiles.insert().values(
                    company_id=company_id,
                    accounting_standard=row["accounting_standard"] or "PCG_2026",
                    industry_type=row["industry_type"] or "unknown",
                    created_at=row["created_at"],
                    updated_at=merged_updated_at,
                )
            )

    # 不是所有历史 company 都一定有 settings 行；例如某些测试夹具会
    # 只插入 companies。对这些行也要补齐 `updated_at`，否则后续 settings
    # 读取与公司资料 patch 会遇到不可预期的空时间戳。
    bind.execute(
        companies.update()
        .where(companies.c.updated_at.is_(None))
        .values(updated_at=companies.c.created_at)
    )

    op.drop_table("settings")


def downgrade() -> None:
    """恢复旧 settings 表，并把合并字段从 companies 回填回去。"""

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("settings"):
        op.create_table(
            "settings",
            sa.Column("company_id", sa.String(length=64), nullable=False),
            sa.Column(
                "accounting_standard",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'PCG_2026'"),
            ),
            sa.Column(
                "industry_type",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'unknown'"),
            ),
            sa.Column(
                "main_business_code",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("'unknown'"),
            ),
            sa.Column(
                "company_scale_code",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'1_10'"),
            ),
            sa.Column(
                "default_locale",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'en-US'"),
            ),
            sa.Column("consent_agreed_at", sa.DateTime(timezone=True), nullable=True),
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
                name=op.f("fk_settings_company_id_companies"),
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("company_id", name=op.f("pk_settings")),
        )

    companies = sa.table(
        "companies",
        sa.column("id", sa.String(length=64)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("main_business_code", sa.String(length=64)),
        sa.column("company_scale_code", sa.String(length=32)),
        sa.column("default_locale", sa.String(length=16)),
        sa.column("consent_agreed_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    settings = sa.table(
        "settings",
        sa.column("company_id", sa.String(length=64)),
        sa.column("accounting_standard", sa.String(length=64)),
        sa.column("industry_type", sa.String(length=64)),
        sa.column("main_business_code", sa.String(length=64)),
        sa.column("company_scale_code", sa.String(length=32)),
        sa.column("default_locale", sa.String(length=16)),
        sa.column("consent_agreed_at", sa.DateTime(timezone=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    company_accounting_profiles = sa.table(
        "company_accounting_profiles",
        sa.column("company_id", sa.String(length=64)),
        sa.column("accounting_standard", sa.String(length=32)),
        sa.column("industry_type", sa.String(length=64)),
    )

    profile_rows = {}
    if inspector.has_table("company_accounting_profiles"):
        profile_rows = {
            str(row["company_id"]): row
            for row in bind.execute(sa.select(company_accounting_profiles)).mappings().all()
        }

    for company_row in bind.execute(sa.select(companies)).mappings().all():
        company_id = str(company_row["id"])
        profile_row = profile_rows.get(company_id)
        bind.execute(
            settings.insert().values(
                company_id=company_id,
                accounting_standard=(
                    str(profile_row["accounting_standard"])
                    if profile_row is not None and profile_row["accounting_standard"] is not None
                    else "PCG_2026"
                ),
                industry_type=(
                    str(profile_row["industry_type"])
                    if profile_row is not None and profile_row["industry_type"] is not None
                    else "unknown"
                ),
                main_business_code=str(company_row["main_business_code"] or "unknown"),
                company_scale_code=str(company_row["company_scale_code"] or "1_10"),
                default_locale=str(company_row["default_locale"] or "en-US"),
                consent_agreed_at=company_row["consent_agreed_at"],
                created_at=company_row["created_at"],
                updated_at=company_row["updated_at"] or company_row["created_at"],
            )
        )

    company_columns = {column["name"] for column in inspector.get_columns("companies")}
    # 降级的目标是回到 `20260416_0015` 的 schema，
    # 所以必须把本 revision 新增的合并字段从 `companies` 清理掉，
    # 避免旧代码仍然面对“双份字段同时存在”的半回退状态。
    with op.batch_alter_table("companies", recreate="always") as batch_op:
        if "updated_at" in company_columns:
            batch_op.drop_column("updated_at")
        if "consent_agreed_at" in company_columns:
            batch_op.drop_column("consent_agreed_at")
        if "default_locale" in company_columns:
            batch_op.drop_column("default_locale")
        if "company_scale_code" in company_columns:
            batch_op.drop_column("company_scale_code")
        if "main_business_code" in company_columns:
            batch_op.drop_column("main_business_code")
