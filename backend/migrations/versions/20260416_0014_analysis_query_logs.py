"""Add analysis_query_logs for controlled NL2SQL audit.

迁移边界：
1. 本 revision 只新增 `analysis_query_logs`，不改变任何财务事实表或 API contract；
2. 当前仓库已有 `20260415_0013` 与 `20260416_0013` 两个 head，本 revision 作为
   merge revision 收敛两条线，避免后续继续分叉；
3. 表内只保存 T6 只读查询链路的审计事实，不代表查询结果已经业务可信。

回滚说明：
- downgrade 删除 `analysis_query_logs` 及索引/约束；
- 回滚会丢失查询审计日志，但不会影响交易、分类、报表等财务事实；
- 生产回滚前如需保留审计证据，应先导出该表。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260416_0014"
down_revision = ("20260415_0013", "20260416_0013")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create controlled NL2SQL audit log storage."""

    op.create_table(
        "analysis_query_logs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("question_raw", sa.Text(), nullable=False),
        sa.Column("question_normalized", sa.Text(), nullable=False),
        sa.Column("query_intent", sa.String(length=64), nullable=False),
        sa.Column("sql_generated", sa.Text(), nullable=True),
        sa.Column("sql_executed", sa.Text(), nullable=True),
        sa.Column("sql_hash", sa.String(length=71), nullable=False),
        sa.Column("guardrail_status", sa.String(length=32), nullable=False),
        sa.Column(
            "guardrail_flags",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("execution_status", sa.String(length=32), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "row_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "latency_ms",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "prompt_version",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'t6_nl2sql_v1'"),
        ),
        sa.Column(
            "semantic_version",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'nl2sql_semantic_v1'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "guardrail_status IN ('allowed', 'rejected')",
            name="analysis_query_logs_guardrail_status",
        ),
        sa.CheckConstraint(
            "execution_status IN ('succeeded', 'failed', 'not_executed')",
            name="analysis_query_logs_execution_status",
        ),
        sa.CheckConstraint(
            "row_count >= 0",
            name="analysis_query_logs_row_count_non_negative",
        ),
        sa.CheckConstraint(
            "latency_ms >= 0",
            name="analysis_query_logs_latency_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_analysis_query_logs_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_query_logs")),
    )
    op.create_index(
        "ix_analysis_query_logs_company_created_at",
        "analysis_query_logs",
        ["company_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_analysis_query_logs_sql_hash",
        "analysis_query_logs",
        ["sql_hash"],
        unique=False,
    )
    op.create_index(
        "ix_analysis_query_logs_guardrail_status",
        "analysis_query_logs",
        ["guardrail_status"],
        unique=False,
    )
    op.create_index(
        "ix_analysis_query_logs_execution_status",
        "analysis_query_logs",
        ["execution_status"],
        unique=False,
    )
    op.create_index(
        "ix_analysis_query_logs_error_category",
        "analysis_query_logs",
        ["error_category"],
        unique=False,
    )


def downgrade() -> None:
    """Drop controlled NL2SQL audit log storage."""

    op.drop_index("ix_analysis_query_logs_error_category", table_name="analysis_query_logs")
    op.drop_index("ix_analysis_query_logs_execution_status", table_name="analysis_query_logs")
    op.drop_index("ix_analysis_query_logs_guardrail_status", table_name="analysis_query_logs")
    op.drop_index("ix_analysis_query_logs_sql_hash", table_name="analysis_query_logs")
    op.drop_index("ix_analysis_query_logs_company_created_at", table_name="analysis_query_logs")
    op.drop_table("analysis_query_logs")
