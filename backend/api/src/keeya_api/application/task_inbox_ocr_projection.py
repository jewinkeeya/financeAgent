from __future__ import annotations

from contextlib import nullcontext
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from sqlalchemy import select, tuple_
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import OperationalError

from keeya_api.application.task_inbox_models import (
    TaskInboxOcrCandidateContract,
    TaskInboxOcrCandidateFieldContract,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records

_OCR_JOB_TYPE = "invoice_ocr"
_NORMALIZED_SOURCE: Literal["normalized_value"] = "normalized_value"

_DISPLAY_FIELDS: tuple[tuple[str, str], ...] = (
    ("supplier_name", "Supplier"),
    ("supplier_siren", "Supplier SIREN/SIRET"),
    ("supplier_tva_no", "Supplier tax ID"),
    ("supplier_address", "Supplier address"),
    ("invoice_number", "Invoice number"),
    ("invoice_date", "Invoice date"),
    ("due_date", "Due date"),
    ("amount_ht", "Amount excl. tax"),
    ("tva_rate", "Tax rate"),
    ("tva_amount", "Tax amount"),
    ("amount_ttc", "Amount incl. tax"),
    ("currency", "Currency"),
    ("document_type", "Document type"),
    ("document_kind", "Document kind"),
    ("parsing_confidence", "Parsing confidence"),
    ("ocr_confidence", "OCR confidence"),
    ("parsing_notes", "Parsing notes"),
)


def build_task_inbox_ocr_candidate(
    *,
    company_id: str,
    job_id: str,
    job_type: str,
    source_file_id: str | None,
    check_details: Mapping[str, object],
) -> TaskInboxOcrCandidateContract | None:
    """读取 OCR 任务详情页需要的候选字段投影。

    AI 编辑注释：Task Inbox 是 read model，不拥有 OCR 可信状态推进权。
    这里仅在 `invoice_ocr` 且已有 `source_file_id` 时读取
    `ocr_invoice_records.normalized_values_json`，并把它标记为 normalized candidate。
    函数不会写入 `confirmed_fields_json`，也不会把候选值推送到 PRD09 下游。
    """

    if job_type != _OCR_JOB_TYPE or source_file_id is None:
        return None

    record = _load_ocr_record(
        company_id=company_id,
        job_id=job_id,
        source_file_id=source_file_id,
    )
    return build_task_inbox_ocr_candidate_from_record(
        job_type=job_type,
        record=record,
        check_details=check_details,
    )


def build_task_inbox_ocr_candidate_from_record(
    *,
    job_type: str,
    record: Mapping[str, Any] | None,
    check_details: Mapping[str, object],
) -> TaskInboxOcrCandidateContract | None:
    """用已预取的 OCR 记录构建候选字段投影。"""

    if job_type != _OCR_JOB_TYPE:
        return None
    if record is None:
        return None

    normalized_values = _mapping_or_empty(record.get("normalized_values_json"))
    if not normalized_values:
        return None

    fields = [
        TaskInboxOcrCandidateFieldContract(
            key=key,
            label=label,
            value=_scalar_value(normalized_values.get(key)),
            source=_NORMALIZED_SOURCE,
        )
        for key, label in _DISPLAY_FIELDS
        if key in normalized_values and _scalar_value(normalized_values.get(key)) is not None
    ]
    if not fields:
        return None

    confirmed_fields = _mapping_or_empty(record.get("confirmed_fields_json"))
    return TaskInboxOcrCandidateContract(
        source=_NORMALIZED_SOURCE,
        confirmation_status="confirmed" if confirmed_fields else "candidate",
        confirmed_fields_present=bool(confirmed_fields),
        reason_codes=_reason_codes(check_details),
        fields=fields,
    )


def load_task_inbox_ocr_records_by_job_source(
    *,
    company_id: str,
    job_source_pairs: Sequence[tuple[str, str]],
    connection: Connection | None = None,
) -> dict[tuple[str, str], Mapping[str, Any]]:
    """批量读取 Task Inbox 当前页需要的 OCR side table 记录。"""

    unique_pairs = tuple(dict.fromkeys(job_source_pairs))
    if not unique_pairs:
        return {}

    try:
        # 中文注释：列表页会和 `task_inbox` 其它查询复用同一事务。
        # 这里支持注入 connection，避免批量 OCR 侧表读取再额外开启一次事务。
        connection_scope = (
            nullcontext(connection)
            if connection is not None
            else get_engine().begin()
        )
        with connection_scope as active_connection:
            rows = (
                active_connection.execute(
                    select(ocr_invoice_records).where(
                        ocr_invoice_records.c.company_id == company_id,
                        tuple_(
                            ocr_invoice_records.c.job_id,
                            ocr_invoice_records.c.source_file_id,
                        ).in_(unique_pairs),
                    )
                )
                .mappings()
                .all()
            )
    except OperationalError:
        # 中文注释：部分轻量测试库和旧本地库可能尚未创建 OCR side table。
        # 列表批量读取遇到这种情况同样降级为空投影，保持详情页和列表页语义一致。
        return {}

    # AI 编辑注释：OCR side table 以 company + source_file 唯一，列表页按
    # `(job_id, source_file_id)` 复用记录，既避免跨任务串数据，也避免每条 item
    # 单独打一条 SQL。若旧数据出现重复行，后读覆盖不改变业务状态，只影响只读投影。
    return {
        (str(row["job_id"]), str(row["source_file_id"])): _row_mapping(row)
        for row in rows
    }


def _load_ocr_record(
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
) -> Mapping[str, Any] | None:
    try:
        with get_engine().begin() as connection:
            row = (
                connection.execute(
                    select(ocr_invoice_records).where(
                        ocr_invoice_records.c.company_id == company_id,
                        ocr_invoice_records.c.job_id == job_id,
                        ocr_invoice_records.c.source_file_id == source_file_id,
                    )
                )
                .mappings()
                .one_or_none()
            )
    except OperationalError:
        # 中文注释：部分轻量测试库和旧本地库可能尚未创建 OCR side table。
        # Inbox 读模型遇到这种情况只能降级为无 OCR 候选投影，不能让任务详情 500；
        # 正式确认写入仍由 OCR store 在写路径创建/校验该表。
        return None
    return _row_mapping(row) if row is not None else None


def _row_mapping(row: RowMapping) -> dict[str, Any]:
    """把 SQLAlchemy RowMapping 收敛成普通 dict，方便上层只读投影传递。"""

    return {str(key): item for key, item in row.items()}


def _reason_codes(check_details: Mapping[str, object]) -> list[str]:
    raw_codes = check_details.get("reason_codes")
    if isinstance(raw_codes, list):
        return [str(code) for code in raw_codes if code is not None and str(code)]
    reason_code = check_details.get("reason_code")
    if reason_code is None or not str(reason_code):
        return []
    return [str(reason_code)]


def _mapping_or_empty(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return {}


def _scalar_value(value: object) -> str | int | float | bool | None:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)
