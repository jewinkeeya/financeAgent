"""Add PRD12.9 reporting trace tables: snapshots, versions, files.

迁移目标：
1. 保留既有 `report_artifacts` 作为定稿报表主体，不做破坏性改动；
2. 新增 `report_snapshots/report_versions/report_files` 三表，补齐“版本 -> 快照 -> 文件”追溯链路；
3. Demo 阶段允许 `report_files.file_hash/file_size` 为空，后续 export_prepare 产出实体文件后可再补齐。

回滚边界：
- downgrade 仅删除本迁移新增的三张表与索引；
- 不删除 `report_artifacts` 和 `export_files`，避免影响既有报表历史与导出能力。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260418_0019"
down_revision = "20260417_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create report_snapshots/report_versions/report_files tables."""

    # `report_snapshots` 只保存快照元信息，不重复存大 JSON。
    op.create_table(
        "report_snapshots",
        sa.Column("snapshot_id", sa.String(length=96), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("period_start", sa.String(length=10), nullable=False),
        sa.Column("period_end", sa.String(length=10), nullable=False),
        sa.Column("report_family", sa.String(length=16), nullable=False),
        sa.Column("input_digest", sa.String(length=64), nullable=False),
        sa.Column("tx_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint("tx_count >= 0", name="report_snapshots_tx_count_non_negative"),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["companies.id"],
            name=op.f("fk_report_snapshots_company_id_companies"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("snapshot_id", name=op.f("pk_report_snapshots")),
    )
    op.create_index(
        "ix_report_snapshots_company_id",
        "report_snapshots",
        ["company_id"],
        unique=False,
    )
    op.create_index(
        "ix_report_snapshots_company_period",
        "report_snapshots",
        ["company_id", "period_start", "period_end"],
        unique=False,
    )

    # `report_versions` 负责绑定 artifact 与 snapshot/rule/engine 版本关系。
    op.create_table(
        "report_versions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("artifact_id", sa.String(length=64), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", sa.String(length=96), nullable=False),
        sa.Column("rule_version", sa.String(length=64), nullable=False),
        sa.Column("engine_version", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'finalized'"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.CheckConstraint("version_no >= 1", name="report_versions_version_no_positive"),
        sa.CheckConstraint(
            "status IN ('finalized', 'superseded', 'archived')",
            name="report_versions_status",
        ),
        sa.ForeignKeyConstraint(
            ["artifact_id"],
            ["report_artifacts.id"],
            name=op.f("fk_report_versions_artifact_id_report_artifacts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["report_snapshots.snapshot_id"],
            name=op.f("fk_report_versions_snapshot_id_report_snapshots"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_versions")),
        sa.UniqueConstraint("artifact_id", name="uq_report_versions_artifact_id"),
    )
    op.create_index(
        "ix_report_versions_snapshot_id",
        "report_versions",
        ["snapshot_id"],
        unique=False,
    )
    op.create_index(
        "ix_report_versions_created_at",
        "report_versions",
        ["created_at"],
        unique=False,
    )

    # `report_files` 描述版本下的标准文件清单，形成最小文件追溯索引。
    op.create_table(
        "report_files",
        sa.Column("version_id", sa.String(length=64), nullable=False),
        sa.Column("file_type", sa.String(length=16), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("file_hash", sa.String(length=128), nullable=True),
        sa.Column("file_size", sa.Integer(), nullable=True),
        sa.CheckConstraint("file_type IN ('pdf', 'excel', 'json')", name="report_files_file_type"),
        sa.CheckConstraint(
            "file_size IS NULL OR file_size >= 0",
            name="report_files_file_size_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["report_versions.id"],
            name=op.f("fk_report_files_version_id_report_versions"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("version_id", "file_type", name="uq_report_files_version_type"),
    )
    op.create_index(
        "ix_report_files_version_id",
        "report_files",
        ["version_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop report trace tables in reverse dependency order."""

    op.drop_index("ix_report_files_version_id", table_name="report_files")
    op.drop_table("report_files")

    op.drop_index("ix_report_versions_created_at", table_name="report_versions")
    op.drop_index("ix_report_versions_snapshot_id", table_name="report_versions")
    op.drop_table("report_versions")

    op.drop_index("ix_report_snapshots_company_period", table_name="report_snapshots")
    op.drop_index("ix_report_snapshots_company_id", table_name="report_snapshots")
    op.drop_table("report_snapshots")
