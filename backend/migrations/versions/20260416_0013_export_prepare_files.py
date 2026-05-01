"""Add export_files for export_prepare formal file results.

迁移边界：
1. 本 revision 只新增 `export_files`，不改 `report_artifacts`、`jobs` 或
   `job_items` 的既有列；
2. `export_files` 只保存 checker 通过后的正式派生导出文件，失败文件和半成品继续
   由 job/audit/telemetry 表达，避免下游误消费损坏文件；
3. `job_id` 必须保持非空并指向成功任务，外键不设置 `SET NULL`，保证正式文件能追溯
   到产生它的任务闭环。

回滚说明：
- downgrade 删除 `export_files` 及其索引/约束；
- 本表是从 `report_artifacts` 派生的正式文件记录，删除不会破坏底层财务事实；
- 生产回滚时还应清理 `KEYYA_EXPORT_STORE_DIR` 下对应派生文件，避免孤儿文件长期存在。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260416_0013"
down_revision = "20260415_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create formal export file records for export_prepare."""

    op.create_table(
        "export_files",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("artifact_id", sa.String(length=64), nullable=False),
        sa.Column(
            "job_type",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'export_prepare'"),
        ),
        sa.Column("export_format", sa.String(length=16), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=128), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("download_url", sa.Text(), nullable=False),
        sa.Column("checksum", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column(
            "verification_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'PASS'"),
        ),
        sa.Column(
            "generated_at",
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
        sa.CheckConstraint("export_format IN ('pdf', 'xlsx')", name="export_files_export_format"),
        sa.CheckConstraint("size_bytes > 0", name="export_files_size_bytes_positive"),
        sa.CheckConstraint(
            "verification_status IN ('PASS', 'WARN', 'FAIL')",
            name="export_files_verification_status",
        ),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_export_files_company_id_companies"),
            ondelete="CASCADE",
        ),
        # 这里故意不设置 ondelete。正式文件必须稳定追溯到成功 job，
        # 使用 SET NULL 会与 nullable=False 冲突，也会破坏审计闭环。
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name=op.f("fk_export_files_job_id_jobs"),
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["report_artifacts.id"],
            name=op.f("fk_export_files_artifact_id_report_artifacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_export_files")),
        sa.UniqueConstraint(
            "company_id",
            "job_type",
            "artifact_id",
            "export_format",
            "source_version",
            name="uq_export_files_company_job_artifact_format_source",
        ),
    )
    op.create_index(
        "ix_export_files_company_artifact",
        "export_files",
        ["company_id", "artifact_id"],
        unique=False,
    )
    op.create_index(
        "ix_export_files_company_job",
        "export_files",
        ["company_id", "job_id"],
        unique=False,
    )
    op.create_index(
        "ix_export_files_company_format",
        "export_files",
        ["company_id", "export_format"],
        unique=False,
    )


def downgrade() -> None:
    """Drop formal export file records."""

    op.drop_index("ix_export_files_company_format", table_name="export_files")
    op.drop_index("ix_export_files_company_job", table_name="export_files")
    op.drop_index("ix_export_files_company_artifact", table_name="export_files")
    op.drop_table("export_files")
