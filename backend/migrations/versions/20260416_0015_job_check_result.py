"""Add job_check_results for checker recovery.

迁移边界：
1. 本 revision 只新增 `job_check_results`，不修改旧任务、通知或财务事实表；
2. 该表保存 checker 的结构化验证结论，用于服务恢复时回填
   `jobs.verification_status`；
3. checker 结论不等于业务结果真相，不能单独证明 OCR、报表、benchmark 等业务执行
   已经完成或可信。

回滚说明：
- downgrade 删除 `job_check_results` 及索引/约束；
- 回滚会丢失 checker 审计事实，但不会删除 `jobs / notifications /
  notification_logs`，也不会影响已落库业务结果。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260416_0015"
down_revision = "20260416_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create checker result storage used by restart recovery."""

    op.create_table(
        "job_check_results",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("checker_name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reason_code", sa.String(length=128), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=True),
        sa.Column("checked_version", sa.Integer(), nullable=False),
        sa.Column("rule_version", sa.String(length=64), nullable=False),
        sa.Column(
            "checked_at",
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
        sa.CheckConstraint(
            "status IN ('PASS', 'WARN', 'FAIL')",
            name="job_check_results_status",
        ),
        sa.CheckConstraint(
            "status = 'PASS' OR length(trim(coalesce(reason_code, ''))) > 0",
            name="job_check_results_warn_fail_reason_code",
        ),
        sa.CheckConstraint(
            "checked_version >= 1",
            name="job_check_results_checked_version_positive",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name=op.f("fk_job_check_results_job_id_jobs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_check_results")),
    )
    op.create_index(
        op.f("ix_job_check_results_job_id"),
        "job_check_results",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        "ix_job_check_results_job_version_checked_at",
        "job_check_results",
        ["job_id", "checked_version", "checked_at"],
        unique=False,
    )
    op.create_index(
        "ix_job_check_results_checker_status",
        "job_check_results",
        ["checker_name", "status"],
        unique=False,
    )
    op.create_index(
        "ix_job_check_results_reason_code",
        "job_check_results",
        ["reason_code"],
        unique=False,
    )


def downgrade() -> None:
    """Drop checker result storage without touching legacy task messages."""

    op.drop_index("ix_job_check_results_reason_code", table_name="job_check_results")
    op.drop_index("ix_job_check_results_checker_status", table_name="job_check_results")
    op.drop_index(
        "ix_job_check_results_job_version_checked_at",
        table_name="job_check_results",
    )
    op.drop_index(op.f("ix_job_check_results_job_id"), table_name="job_check_results")
    op.drop_table("job_check_results")
