from __future__ import annotations

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    UniqueConstraint,
)

from migrations.schema import (
    NAMING_CONVENTION,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。


record_metadata = MetaData(naming_convention=NAMING_CONVENTION)

bank_statement_parse_records = Table(
    "bank_statement_parse_records",
    record_metadata,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False, index=True),
    Column("source_file_id", String(64), nullable=False, index=True),
    Column("job_id", String(64), nullable=False, index=True),
    Column("source_file_json", JSON(), nullable=True),
    Column("raw_rows_json", JSON(), nullable=True),
    Column("normalized_rows_json", JSON(), nullable=True),
    Column("checker_json", JSON(), nullable=True),
    Column("prompt_runtime_json", JSON(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint(
        "company_id",
        "source_file_id",
        name="uq_bank_statement_parse_records_company_source_file",
    ),
)
