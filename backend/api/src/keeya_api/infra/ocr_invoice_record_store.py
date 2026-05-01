from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import NAMING_CONVENTION

from .database import get_engine

metadata = MetaData(naming_convention=NAMING_CONVENTION)

ocr_invoice_records = Table(
    "ocr_invoice_records",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False, index=True),
    Column("invoice_id", String(64), nullable=False, index=True),
    Column("source_file_id", String(64), nullable=False, index=True),
    Column("job_id", String(64), nullable=False, index=True),
    Column("raw_values_json", JSON(), nullable=True),
    Column("normalized_values_json", JSON(), nullable=True),
    Column("confirmed_fields_json", JSON(), nullable=True),
    Column("override_by", String(64), nullable=True),
    Column("override_reason", String(512), nullable=True),
    Column("override_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint(
        "company_id",
        "source_file_id",
        name="uq_ocr_invoice_records_company_source_file",
    ),
)


def upsert_ocr_invoice_record(
    connection: Connection,
    *,
    company_id: str,
    invoice_id: str,
    source_file_id: str,
    job_id: str,
    raw_values: Mapping[str, Any] | None,
    normalized_values: Mapping[str, Any] | None,
    confirmed_fields: Mapping[str, Any] | None,
    override_by: str | None,
    override_reason: str | None,
    override_at: datetime | None,
    now: datetime,
) -> None:
    metadata.create_all(bind=connection, checkfirst=True)

    existing = connection.execute(
        select(ocr_invoice_records).where(
            ocr_invoice_records.c.company_id == company_id,
            ocr_invoice_records.c.source_file_id == source_file_id,
        )
    ).mappings().one_or_none()

    values = {
        "company_id": company_id,
        "invoice_id": invoice_id,
        "source_file_id": source_file_id,
        "job_id": job_id,
        "raw_values_json": _json_value(raw_values, existing, "raw_values_json"),
        "normalized_values_json": _json_value(
            normalized_values,
            existing,
            "normalized_values_json",
        ),
        "confirmed_fields_json": _json_value(
            confirmed_fields,
            existing,
            "confirmed_fields_json",
        ),
        "override_by": _scalar_value(override_by, existing, "override_by"),
        "override_reason": _scalar_value(override_reason, existing, "override_reason"),
        "override_at": override_at or _existing_value(existing, "override_at"),
        "updated_at": now,
    }

    if existing is None:
        connection.execute(
            ocr_invoice_records.insert().values(
                id=str(uuid4()),
                created_at=now,
                **values,
            )
        )
        return

    connection.execute(
        update(ocr_invoice_records)
        .where(ocr_invoice_records.c.id == existing["id"])
        .values(**values)
    )


def get_confirmed_invoice_fields(company_id: str, invoice_id: str) -> dict[str, Any] | None:
    """读取单张凭证已确认的 OCR 字段快照。"""

    # AI 编辑注释：Artifacts 凭证详情只能展示 confirmed_fields_json。
    # 这里不回退 raw/normalized 候选，避免把未经确认的 OCR 值伪装成正式凭证事实。
    with get_engine().begin() as connection:
        metadata.create_all(bind=connection, checkfirst=True)
        row = (
            connection.execute(
                select(ocr_invoice_records.c.confirmed_fields_json).where(
                    ocr_invoice_records.c.company_id == company_id,
                    ocr_invoice_records.c.invoice_id == invoice_id,
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return None
    confirmed_fields = row.get("confirmed_fields_json")
    if isinstance(confirmed_fields, Mapping):
        return {str(key): value for key, value in confirmed_fields.items()}
    return None


def _json_value(
    value: Mapping[str, Any] | None,
    existing: RowMapping | None,
    key: str,
) -> dict[str, Any] | None:
    if value is not None:
        return dict(value)
    existing_value = _existing_value(existing, key)
    if isinstance(existing_value, Mapping):
        return dict(existing_value)
    return None


def _scalar_value(
    value: str | None,
    existing: RowMapping | None,
    key: str,
) -> str | None:
    if value is not None:
        return value
    existing_value = _existing_value(existing, key)
    if isinstance(existing_value, str):
        return existing_value
    return None


def _existing_value(
    existing: RowMapping | None,
    key: str,
) -> Any:
    if existing is None:
        return None
    return existing.get(key)
