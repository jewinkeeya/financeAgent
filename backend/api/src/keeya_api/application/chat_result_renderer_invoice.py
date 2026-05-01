"""发票 OCR 任务的主聊天 preview 渲染器。"""

from __future__ import annotations

from collections.abc import Mapping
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
from keeya_api.infra.database import get_engine
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from keeya_api.infra.ocr_task_store import OcrTaskNotFoundError, get_ocr_task_summary
from keeya_contracts.auth import AuthContext

INVOICE_JOB_TYPE = "invoice_ocr"
_NON_VOUCHER_REASON_CODE = "NON_VOUCHER_DOCUMENT"


def render_invoice_result_preview(
    *,
    job_id: str,
    auth_context: AuthContext,
) -> ResultPreview:
    """渲染 invoice_ocr preview。

    本 renderer 只读取 normalized 候选值作为“任务输出摘要”，不会读取或
    写入 confirmed_value，也不会把 PASS/WARN 文案表达成正式财务结论。所有查询都以
    `auth_context.company_id` 限定；跨 company 或不可见任务统一降级为无业务字段的
    access_denied preview，避免把供应商、金额等候选值泄漏给错误租户。
    """

    try:
        summary = get_ocr_task_summary(company_id=auth_context.company_id, job_id=job_id)
    except OcrTaskNotFoundError:
        return access_denied_preview()

    task_state = enum_value(summary.task_state)
    verification_status = enum_value(summary.verification_status, default="pending")
    check_result = load_latest_company_check_result(
        company_id=auth_context.company_id,
        job_id=job_id,
        job_type=INVOICE_JOB_TYPE,
    )
    if should_render_failure_preview(
        task_state=task_state,
        verification_status=verification_status,
    ):
        failure_reasons = issue_items_from_check_result(
            check_result,
            fallback_code="invoice_preview_failed",
            fallback_message="Invoice OCR checker failed.",
        )
        primary_reason_code = _primary_failure_reason_code(failure_reasons)
        return ResultPreview(
            payload={
                "status": "failed",
                "task_state": task_state,
                "verification_status": verification_status,
                "business_trustworthy": False,
                "business_result_generated": False,
                "primary_reason_code": primary_reason_code,
                "required_action_type": _required_action_type_for_failure(
                    primary_reason_code,
                    summary_required_action_type=summary.required_action_type,
                ),
                "failure_reasons": failure_reasons,
            },
            summary_text=None,
        )
    if task_state != "succeeded" or verification_status == "pending":
        return in_progress_preview(
            task_state=task_state,
            verification_status=verification_status,
        )

    normalized_values = _load_invoice_normalized_values(
        company_id=auth_context.company_id,
        job_id=job_id,
        source_file_id=summary.business_ref_id,
    )
    if normalized_values is None:
        return unavailable_preview(task_state=task_state, verification_status=verification_status)

    payload = {
        "status": "completed",
        "task_state": task_state,
        "verification_status": verification_status,
        "business_trustworthy": False,
        **_invoice_business_fields(normalized_values),
    }
    if verification_status == "WARN":
        payload["warnings"] = issue_items_from_check_result(
            check_result,
            fallback_code="invoice_preview_warning",
            fallback_message="Invoice OCR checker returned warnings.",
        )

    return ResultPreview(payload=payload, summary_text=_invoice_summary_text(payload))


def _load_invoice_normalized_values(
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
) -> dict[str, Any] | None:
    engine = get_engine()
    with engine.begin() as connection:
        row = (
            connection.execute(
                select(ocr_invoice_records.c.normalized_values_json).where(
                    ocr_invoice_records.c.company_id == company_id,
                    ocr_invoice_records.c.job_id == job_id,
                    ocr_invoice_records.c.source_file_id == source_file_id,
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return None
    values = row["normalized_values_json"]
    return mapping_value(values) if isinstance(values, Mapping) else None


def _invoice_business_fields(values: Mapping[str, Any]) -> dict[str, object]:
    currency = _first_present(values, "currency")
    return {
        "vendor_name": _first_present(values, "vendor_name", "supplier_name"),
        "invoice_number": _first_present(values, "invoice_number", "invoice_no"),
        "invoice_date": _first_present(values, "invoice_date"),
        "amount_ht": _format_major_amount(_first_present(values, "amount_ht")),
        "amount_tva": _format_major_amount(
            _first_present(values, "amount_tva", "tva_amount", "amount_vat")
        ),
        "amount_ttc": _format_major_amount(_first_present(values, "amount_ttc", "invoice_amount")),
        "tva_rate": _first_present(values, "tva_rate", "vat_rate"),
        "currency": currency,
    }


def _invoice_summary_text(payload: Mapping[str, object]) -> str:
    ttc = _format_amount_with_currency(payload.get("amount_ttc"), payload.get("currency"))
    return (
        "OCR 解析字段："
        f"供应商={_display_field(payload.get('vendor_name'))}，"
        f"HT={_display_field(payload.get('amount_ht'))}，"
        f"TVA={_display_field(payload.get('amount_tva'))}，"
        f"TTC={ttc}，"
        f"凭证日期={_display_field(payload.get('invoice_date'))}。"
        "这是凭证处理结果预览，不代表已提交审批或已进入 PRD09。"
    )


def _primary_failure_reason_code(failure_reasons: list[dict[str, str]]) -> str | None:
    # 中文注释：这里不重新排序 reason code；checker 持久化前已经按 PRD 08 排好。
    # renderer 只把第一主因透传给 Main Chat/Pending，避免聊天层把候选字段当业务事实重算。
    for item in failure_reasons:
        code = item.get("code")
        if code:
            return code
    return None


def _required_action_type_for_failure(
    primary_reason_code: str | None,
    *,
    summary_required_action_type: object,
) -> str:
    if summary_required_action_type is not None:
        return enum_value(summary_required_action_type)
    if primary_reason_code == _NON_VOUCHER_REASON_CODE:
        return "mark_invalid"
    return "upload_missing_file"


def _first_present(values: Mapping[str, Any], *keys: str) -> object:
    for key in keys:
        value = values.get(key)
        if value is not None:
            return value
    return None


def _format_amount_with_currency(amount: object, currency: object) -> str:
    amount_text = _display_field(_format_major_amount(amount))
    currency_text = _display_field(currency)
    if amount_text == "—":
        return amount_text
    if currency_text == "—":
        return amount_text
    return f"{amount_text} {currency_text}"


def _format_major_amount(value: object) -> object:
    decimal_value = _decimal_value(value)
    if decimal_value is None:
        return value
    return str(decimal_value.quantize(Decimal("0.01")))


def _decimal_value(value: object) -> Decimal | None:
    # 中文注释：OCR preview 只展示 major-unit 金额。这里格式化 amount_ttc/HT/TVA，
    # 明确不读取 invoice_amount_minor，避免把 820.00 EUR 和 82000 cents 混在同一文案里。
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    text = str(value).strip()
    if not text:
        return None
    normalized = (
        text.replace("\u202f", "")
        .replace("\xa0", "")
        .replace(" ", "")
        .replace("€", "")
        .replace("EUR", "")
        .replace("eur", "")
        .replace(",", ".")
    )
    try:
        return Decimal(normalized)
    except (InvalidOperation, ValueError):
        return None


def _display_field(value: object) -> str:
    if value is None:
        return "—"
    text = str(value).strip()
    return text or "—"
