"""银行流水解析任务的主聊天 preview 渲染器。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select

from keeya_api.application.chat_result_renderer import (
    ResultPreview,
    access_denied_preview,
    enum_value,
    in_progress_preview,
    issue_items_from_check_result,
    load_latest_company_check_result,
    mapping_value,
    should_render_failure_preview,
    unavailable_preview,
)
from keeya_api.infra.bank_statement_task.tables import bank_statement_parse_records
from keeya_api.infra.bank_statement_task_store import (
    BankStatementTaskNotFoundError,
    get_bank_statement_task_summary,
    load_bank_statement_source_snapshot,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext
from migrations.schema import jobs  # type: ignore[import-untyped]

BANK_JOB_TYPE = "bank_statement_parse"
_PRD09_SOURCE_JOB_TYPES = ("classification", "reconciliation")
_PRD09_SOURCE_BUSINESS_REF_TYPES = (
    "classification_source_file",
    "reconciliation_source_file",
)
_PRD09_JOB_TYPE_ORDER = {"classification": 0, "reconciliation": 1}


def render_bank_result_preview(
    *,
    job_id: str,
    auth_context: AuthContext,
) -> ResultPreview:
    """渲染 bank_statement_parse preview。

    本 renderer 只汇总已解析候选行，`total_debit/total_credit` 是聊天
    展示摘要，不是对账或报表口径。读取 parse record 时必须同时约束 company、
    source_file 和 job_id；如果任一记录不可见或缺失，返回不含业务字段的安全降级。
    """

    try:
        summary = get_bank_statement_task_summary(
            company_id=auth_context.company_id,
            job_id=job_id,
        )
    except BankStatementTaskNotFoundError:
        return access_denied_preview()

    task_state = enum_value(summary.task_state)
    verification_status = enum_value(summary.verification_status, default="pending")
    check_result = load_latest_company_check_result(
        company_id=auth_context.company_id,
        job_id=job_id,
        job_type=BANK_JOB_TYPE,
    )
    if should_render_failure_preview(
        task_state=task_state,
        verification_status=verification_status,
    ):
        return ResultPreview(
            payload={
                "status": "failed",
                "task_state": task_state,
                "verification_status": verification_status,
                "business_trustworthy": False,
                "failure_reasons": issue_items_from_check_result(
                    check_result,
                    fallback_code="bank_statement_preview_failed",
                    fallback_message="Bank statement checker failed.",
                ),
            },
            summary_text=None,
        )
    if task_state != "succeeded" or verification_status == "pending":
        return in_progress_preview(
            task_state=task_state,
            verification_status=verification_status,
        )

    record_payload = _load_bank_record_payload(
        company_id=auth_context.company_id,
        job_id=job_id,
        source_file_id=summary.business_ref_id,
    )
    if record_payload is None:
        return unavailable_preview(task_state=task_state, verification_status=verification_status)

    source_snapshot = load_bank_statement_source_snapshot(
        company_id=auth_context.company_id,
        source_file_id=summary.business_ref_id,
    )
    checker_payload = mapping_value(record_payload.get("checker_json"))
    formal_result = mapping_value(checker_payload.get("formal_result"))
    fields = _bank_business_fields(
        rows=_candidate_rows(record_payload.get("normalized_rows_json")),
        source_payload={
            **mapping_value(record_payload.get("source_file_json")),
            **(source_snapshot or {}),
        },
        prompt_payload=mapping_value(record_payload.get("prompt_runtime_json")),
    )
    fields.update(
        _bank_prd09_fields(
            company_id=auth_context.company_id,
            source_file_id=summary.business_ref_id,
            formal_result=formal_result,
        )
    )
    payload: dict[str, object] = {
        "status": "completed",
        "task_state": task_state,
        "verification_status": verification_status,
        "business_trustworthy": False,
        **fields,
    }
    if verification_status == "WARN":
        payload["warnings"] = issue_items_from_check_result(
            check_result,
            fallback_code="bank_statement_preview_warning",
            fallback_message="Bank statement checker returned warnings.",
        )

    return ResultPreview(payload=payload, summary_text=_bank_summary_text(payload))


def _load_bank_record_payload(
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
) -> dict[str, Any] | None:
    engine = get_engine()
    with engine.begin() as connection:
        row = (
            connection.execute(
                select(bank_statement_parse_records).where(
                    bank_statement_parse_records.c.company_id == company_id,
                    bank_statement_parse_records.c.job_id == job_id,
                    bank_statement_parse_records.c.source_file_id == source_file_id,
                )
            )
            .mappings()
            .one_or_none()
        )
    return dict(row) if row is not None else None


def _bank_business_fields(
    *,
    rows: list[dict[str, Any]],
    source_payload: Mapping[str, Any],
    prompt_payload: Mapping[str, Any],
) -> dict[str, object]:
    dates = sorted(date_value for row in rows if (date_value := _row_date(row)) is not None)
    debit, credit = _totals(rows)
    fields: dict[str, object] = {
        "period_start": dates[0] if dates else None,
        "period_end": dates[-1] if dates else None,
        "row_count": len(rows),
        "total_debit": _decimal_text(debit),
        "total_credit": _decimal_text(credit),
        "format": _statement_format(source_payload),
    }
    bank_brand = _bank_brand(source_payload, prompt_payload)
    if bank_brand is not None:
        fields["bank_brand"] = bank_brand
    return fields


def _candidate_rows(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [mapping_value(item) for item in value if isinstance(item, Mapping)]


def _totals(rows: Sequence[Mapping[str, Any]]) -> tuple[Decimal, Decimal]:
    debit = Decimal("0")
    credit = Decimal("0")
    for row in rows:
        amount = _row_amount(row)
        if amount is None:
            continue
        if amount < 0:
            debit += abs(amount)
        elif amount > 0:
            credit += amount
    return debit, credit


def _row_amount(row: Mapping[str, Any]) -> Decimal | None:
    raw_value = row.get("amount")
    if raw_value is None:
        normalized_value = row.get("normalized_value")
        if isinstance(normalized_value, Mapping):
            raw_value = normalized_value.get("amount")
    if raw_value is None and row.get("amount_minor") is not None:
        raw_value = Decimal(str(row["amount_minor"])) / Decimal("100")
    try:
        return Decimal(str(raw_value)) if raw_value is not None else None
    except (InvalidOperation, ValueError):
        return None


def _row_date(row: Mapping[str, Any]) -> str | None:
    # 中文注释：worker 正式落库的银行流水候选行使用 `booked_at`，
    # parser 原始候选和部分历史 preview fixture 仍可能使用 `transaction_date`。
    # Main Chat 只做展示摘要，因此这里按稳定字段优先读取，不反推或改写交易日期。
    raw_value = _first_row_value(row, "booked_at", "transaction_date", "date", "value_date")
    if raw_value is None:
        normalized_value = row.get("normalized_value")
        if isinstance(normalized_value, Mapping):
            raw_value = _first_row_value(
                normalized_value,
                "booked_at",
                "transaction_date",
                "date",
                "value_date",
            )
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.date().isoformat()
    if isinstance(raw_value, date):
        return raw_value.isoformat()
    value = str(raw_value).strip()
    if _looks_like_iso_datetime(value):
        return value[:10]
    return value or None


def _first_row_value(row: Mapping[str, Any], *keys: str) -> object | None:
    for key in keys:
        value = row.get(key)
        if value is not None:
            return value
    return None


def _looks_like_iso_datetime(value: str) -> bool:
    return len(value) >= 10 and value[4:5] == "-" and value[7:8] == "-"


def _bank_prd09_fields(
    *,
    company_id: str,
    source_file_id: str,
    formal_result: Mapping[str, Any],
) -> dict[str, object]:
    # 中文注释：PRD09 入流状态只能来自 formal_result 与真实下游 jobs。
    # renderer 只读不写，避免 Main Chat 根据候选行或聊天文本自行承诺分类/对账。
    fields: dict[str, object] = {}
    formal_result_status = _first_text(formal_result, "status")
    if formal_result_status is not None:
        fields["formal_result_status"] = formal_result_status

    downstream_jobs = _load_prd09_downstream_jobs(
        company_id=company_id,
        source_file_id=source_file_id,
    )
    downstream_job_types = _sorted_prd09_job_types(
        {str(row.get("job_type")) for row in downstream_jobs}
    )
    if downstream_job_types:
        fields["prd09_intake_status"] = "created"
        fields["prd09_downstream_job_count"] = len(downstream_jobs)
        fields["prd09_downstream_job_types"] = downstream_job_types
        fields["prd09_downstream_job_states"] = [
            {
                "job_type": str(row.get("job_type")),
                "task_state": str(row.get("task_state")),
            }
            for row in downstream_jobs
        ]
    elif formal_result_status == "persisted":
        fields["prd09_intake_status"] = "not_created"
        fields["prd09_downstream_job_count"] = 0
        fields["prd09_downstream_job_types"] = []
    return fields


def _load_prd09_downstream_jobs(
    *,
    company_id: str,
    source_file_id: str,
) -> list[dict[str, object]]:
    engine = get_engine()
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(
                    jobs.c.id,
                    jobs.c.job_type,
                    jobs.c.task_state,
                )
                .where(
                    jobs.c.company_id == company_id,
                    jobs.c.business_ref_id == source_file_id,
                    jobs.c.job_type.in_(_PRD09_SOURCE_JOB_TYPES),
                    jobs.c.business_ref_type.in_(_PRD09_SOURCE_BUSINESS_REF_TYPES),
                )
                .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _sorted_prd09_job_types(job_types: set[str]) -> list[str]:
    return sorted(
        job_types,
        key=lambda job_type: (_PRD09_JOB_TYPE_ORDER.get(job_type, 99), job_type),
    )


def _statement_format(source_payload: Mapping[str, Any]) -> str | None:
    raw_value = _first_text(source_payload, "detected_format", "source_format", "format")
    if raw_value is None:
        mime_type = _first_text(source_payload, "mime_type", "mimeType")
        raw_value = _format_from_mime_type(mime_type)
    normalized = raw_value.lower().replace("_", "-") if raw_value is not None else ""
    if normalized in {"csv", "text/csv"}:
        return "CSV"
    if normalized in {"ofx", "application/ofx"}:
        return "OFX"
    if normalized in {"scanned-pdf", "scan-pdf"}:
        return "scanned-pdf"
    if normalized in {"pdf", "application/pdf"}:
        return "PDF"
    return raw_value.upper() if raw_value is not None else None


def _format_from_mime_type(mime_type: str | None) -> str | None:
    if mime_type is None:
        return None
    normalized = mime_type.lower()
    if normalized == "text/csv":
        return "csv"
    if normalized == "application/ofx":
        return "ofx"
    if normalized == "application/pdf":
        return "pdf"
    return None


def _bank_brand(
    source_payload: Mapping[str, Any],
    prompt_payload: Mapping[str, Any],
) -> str | None:
    direct = _first_text(source_payload, "bank_brand", "brand", "bank_name")
    if direct is not None:
        return direct
    brand_profile = source_payload.get("brand_profile") or prompt_payload.get("brand_profile")
    if isinstance(brand_profile, Mapping):
        return _first_text(brand_profile, "bank_brand", "name", "brand")
    return _first_text(prompt_payload, "bank_brand", "brand", "bank_name")


def _bank_summary_text(payload: Mapping[str, object]) -> str:
    return (
        "Preview: "
        f"period={payload.get('period_start')}..{payload.get('period_end')}, "
        f"row_count={payload.get('row_count')}, "
        f"total_debit={payload.get('total_debit')}, "
        f"total_credit={payload.get('total_credit')}. "
        "This is parsed task output, not a verified financial conclusion."
    )


def _decimal_text(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def _first_text(values: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = values.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return None
