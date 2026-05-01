"""Add report_artifacts foundation for immutable reporting snapshots.

迁移边界：
1. 只新增 `report_artifacts`，不引入 `analysis_query_logs` 或 control layer 预埋表；
2. 表内保存的是“已生成报表”的不可变快照、warning/error、trace 和导出元数据；
3. 模板路由真相仍在 runtime 从 `bank_accounts.enterprise_type` 解析，本表不复制该决策输入。

回滚说明：
- downgrade 仅删除 `report_artifacts` 及其索引/约束；
- 由于该表代表正式产物真相源，生产回滚前应先确认没有上层 API/skill 继续依赖该 revision。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260415_0010"
down_revision = "20260415_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create immutable reporting artifact storage."""

    # `report_artifacts` 只负责保存当次报表产物快照。
    # 这里显式拆出 warnings/errors/trace/export 四类 JSON 字段，是为了避免后续所有
    # 语义都被塞回一个大 payload_json，导致回滚、审计和调用方解析边界失控。
    op.create_table(
        "report_artifacts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("report_type", sa.String(length=32), nullable=False),
        sa.Column("period_key", sa.String(length=32), nullable=False),
        sa.Column("period_from", sa.String(length=10), nullable=False),
        sa.Column("period_to", sa.String(length=10), nullable=False),
        sa.Column("requested_template", sa.String(length=16), nullable=True),
        sa.Column("template_used", sa.String(length=16), nullable=False),
        sa.Column(
            "report_family",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'operating'"),
        ),
        sa.Column(
            "strict_mode",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("source_mode", sa.String(length=64), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
        sa.Column(
            "trace_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "version_no",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "verification_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column(
            "snapshot_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "warnings_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "errors_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("disclaimer_text", sa.Text(), nullable=True),
        sa.Column(
            "trace_refs_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "export_metadata_json",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "generated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint("trace_version >= 1", name="report_artifacts_trace_version_positive"),
        sa.CheckConstraint("version_no >= 1", name="report_artifacts_version_no_positive"),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_report_artifacts_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_artifacts")),
        sa.UniqueConstraint(
            "company_id",
            "report_type",
            "period_key",
            "version_no",
            name="uq_report_artifacts_company_type_period_version",
        ),
    )
    op.create_index(
        op.f("ix_report_artifacts_company_id"),
        "report_artifacts",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_report_artifacts_report_type"),
        "report_artifacts",
        ["report_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_report_artifacts_period_key"),
        "report_artifacts",
        ["period_key"],
        unique=False,
    )


def downgrade() -> None:
    """Drop immutable reporting artifact storage."""

    op.drop_index(op.f("ix_report_artifacts_period_key"), table_name="report_artifacts")
    op.drop_index(op.f("ix_report_artifacts_report_type"), table_name="report_artifacts")
    op.drop_index(op.f("ix_report_artifacts_company_id"), table_name="report_artifacts")
    op.drop_table("report_artifacts")
