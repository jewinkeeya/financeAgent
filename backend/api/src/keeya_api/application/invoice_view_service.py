"""凭证列表/详情只读视图服务。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import HTTPException, status
from sqlalchemy.engine import RowMapping

from keeya_api.application.approval import get_expense_approval_detail
from keeya_api.infra.classification_store import get_pcg_category
from keeya_api.infra.invoice_store import (
    get_company_invoice_row,
    get_latest_invoice_match_row,
    list_company_invoice_rows,
    list_latest_invoice_match_rows,
)
from keeya_api.infra.ocr_invoice_record_store import get_confirmed_invoice_fields
from keeya_contracts.auth import AuthContext

_CONFIRMED_DETAIL_FIELD_KEYS = (
    "document_type",
    "document_kind",
    "supplier_name",
    "supplier_siren",
    "supplier_tva_no",
    "supplier_address",
    "invoice_number",
    "invoice_date",
    "due_date",
    "amount_ht",
    "tva_rate",
    "amount_ttc",
    "tva_amount",
    "currency",
    "ocr_confidence",
    "suggested_category_id",
    "category_id",
    "suggested_pcg_code",
    "pcg_account",
)


def list_invoices_view(*, auth_context: AuthContext) -> dict[str, object]:
    """返回当前公司的真实凭证列表。"""

    invoice_rows = list_company_invoice_rows(auth_context.company_id)
    latest_match_rows = list_latest_invoice_match_rows(auth_context.company_id)
    latest_match_by_invoice = {
        str(row["invoice_id"]): row
        for row in latest_match_rows
        if row.get("invoice_id") is not None
    }

    items = [
        _build_invoice_item_payload(
            row,
            latest_match_row=latest_match_by_invoice.get(str(row["id"])),
        )
        for row in invoice_rows
    ]
    return {
        "items": items,
        "total": len(items),
    }


def get_invoice_detail_view(
    *,
    auth_context: AuthContext,
    invoice_id: str,
    approval_ticket_id: str | None = None,
) -> dict[str, object]:
    """返回单张凭证详情页所需的真实数据。"""

    invoice_row = get_company_invoice_row(auth_context.company_id, invoice_id)
    if invoice_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invoice not found")
    normalized_approval_ticket_id = _nullable_str(approval_ticket_id)
    if normalized_approval_ticket_id is not None:
        _assert_invoice_visible_from_approval_context(
            auth_context=auth_context,
            approval_ticket_id=normalized_approval_ticket_id,
            invoice_id=invoice_id,
            invoice_row=invoice_row,
        )

    latest_match_row = get_latest_invoice_match_row(auth_context.company_id, invoice_id)
    pcg_code = _nullable_str(invoice_row.get("suggested_pcg_code"))
    category_row = get_pcg_category(pcg_code) if pcg_code is not None else None

    return {
        "invoice": _build_invoice_item_payload(invoice_row, latest_match_row=latest_match_row),
        "category_label": _build_category_label(pcg_code=pcg_code, category_row=category_row),
        "confirmed_fields": _build_confirmed_fields_payload(
            get_confirmed_invoice_fields(auth_context.company_id, invoice_id)
        ),
        "line_items": _build_line_items_payload(invoice_row.get("line_items_json")),
        "matched_transaction": _build_matched_transaction_payload(latest_match_row),
    }


def _assert_invoice_visible_from_approval_context(
    *,
    auth_context: AuthContext,
    approval_ticket_id: str,
    invoice_id: str,
    invoice_row: RowMapping,
) -> None:
    """确认发票属于当前用户可见审批单的证据集合。"""

    approval_detail = get_expense_approval_detail(
        auth_context=auth_context,
        ticket_id=approval_ticket_id,
    )
    source_file_id = str(invoice_row["source_file_id"])
    referenced_ids = {
        _nullable_str(approval_detail.ticket.source_doc_id),
        *(_string_list(approval_detail.ticket.evidence_source_file_ids)),
    }
    workflow_context = approval_detail.workflow_context or {}
    for item in _mapping_list(workflow_context.get("ocr_evidence_items")):
        referenced_ids.add(_nullable_str(item.get("invoice_id")))
        referenced_ids.add(_nullable_str(item.get("source_file_id")))

    if invoice_id in referenced_ids or source_file_id in referenced_ids:
        return

    # 员工从审批草稿查看发票时，只允许看这张草稿确实引用的证据。
    # 这里返回 403 而不是静默 404，便于前端和测试区分“凭证不存在”和“审批证据不匹配”。
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="invoice is not attached to approval ticket",
    )


def _build_invoice_item_payload(
    row: RowMapping,
    *,
    latest_match_row: RowMapping | None,
) -> dict[str, object]:
    source_file_id = str(row["source_file_id"])
    mime_type = str(row["source_file_mime_type"])
    download_url = (
        _nullable_str(row.get("source_file_download_url"))
        or f"/source-files/{source_file_id}/download"
    )
    preview_url = (
        _nullable_str(row.get("source_file_preview_url"))
        or f"{download_url}?disposition=inline"
    )
    storage_key = _nullable_str(row.get("source_file_storage_key"))

    return {
        "id": str(row["id"]),
        "source_file_id": source_file_id,
        "supplier_name": _nullable_str(row.get("supplier_name")),
        "invoice_number": _nullable_str(row.get("invoice_number")),
        "invoice_date": _datetime_to_date_string(row.get("invoice_date")),
        "invoice_amount_minor": _nullable_int(row.get("invoice_amount_minor")),
        "currency": str(row["currency"]),
        "invoice_status": str(row["invoice_status"]),
        "verification_status": str(row["verification_status"]),
        "confirmation_status": str(row["confirmation_status"]),
        "ocr_confidence": _nullable_float(row.get("ocr_confidence")),
        "suggested_pcg_code": _nullable_str(row.get("suggested_pcg_code")),
        "match_state": _derive_match_state(row, latest_match_row=latest_match_row),
        "source_file": {
            "id": source_file_id,
            "download_url": download_url,
            "file_name": _source_file_display_name(
                original_filename=_nullable_str(row.get("source_file_original_filename")),
                storage_key=storage_key,
                mime_type=mime_type,
            ),
            "mime_type": mime_type,
            "preview_url": preview_url,
            # AI 编辑注释：详情页副标题展示的是原始凭证上传时间，而不是 OCR 识别出来的业务事实。
            # 因此这里只透传 source_files.created_at 审计元数据，不改变发票字段确认或下游可信边界。
            "created_at": _datetime_to_iso_string(row.get("source_file_created_at")),
        },
    }


def _source_file_display_name(
    *,
    original_filename: str | None,
    storage_key: str | None,
    mime_type: str,
) -> str:
    if original_filename is not None:
        return original_filename
    _ = storage_key
    suffix = _suffix_from_mime(mime_type)
    return f"上传凭证{suffix}"


def _build_line_items_payload(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []

    items: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        description = _first_string(
            item.get("label"),
            item.get("description"),
            item.get("name"),
        )
        if description is None:
            continue
        items.append(
            {
                "description": description,
                "quantity": _nullable_float(item.get("quantity"))
                or _nullable_float(item.get("qty")),
                # AI 编辑注释：历史/真实 invoices.line_items_json 同时存在两种金额口径：
                # 一种是已经归一化为前端契约直接消费的 `*_minor` 分单位整数，
                # 另一种是 PRD 08 OCR 结构里原样保留的 `unit_price` / `amount` 主币金额。
                # 详情 API 需要在这里兼容两种存量形态，统一向前端输出 minor units，
                # 避免 UI 再去猜金额单位，或把有值的单价/金额渲染成破折号。
                "unit_price_minor": _read_line_item_amount_minor(
                    item,
                    minor_key="unit_price_minor",
                    major_key="unit_price",
                ),
                "amount_minor": _read_line_item_amount_minor(
                    item,
                    minor_key="amount_minor",
                    major_key="amount",
                ),
                # AI 编辑注释：欧洲发票可能在行项目层出现多税率；
                # API 在这里直接透传每一行的 `tva_rate`/`vat_rate` 兼容字段，
                # 前端只负责展示，不根据发票级税额反推或合并税率。
                "tva_rate": _read_line_item_tax_rate(item),
            }
        )
    return items


def _build_confirmed_fields_payload(value: Mapping[str, object] | None) -> dict[str, object] | None:
    # AI 编辑注释：详情页只需要一小组财务核对字段。
    # 这里把 confirmed_fields_json 裁成白名单，既保留税号/金额/分类/商户名，也避免把内部 checker
    # 或 prompt 辅助字段透传给前端页面，维持 confirmed_value 的只读展示边界。
    if not value:
        return None

    payload: dict[str, object] = {}
    for key in _CONFIRMED_DETAIL_FIELD_KEYS:
        field_value = value.get(key)
        if field_value in (None, "", [], {}):
            continue
        payload[key] = field_value
    return payload or None


def _build_matched_transaction_payload(row: RowMapping | None) -> dict[str, object] | None:
    if row is None or row.get("transaction_id") is None:
        return None

    return {
        "id": str(row["transaction_id"]),
        "booked_at": _datetime_to_date_string(row.get("transaction_booked_at")),
        "amount_minor": _nullable_int(row.get("transaction_amount_minor")),
        "currency": _nullable_str(row.get("transaction_currency")),
        "counterparty_name": _nullable_str(row.get("transaction_counterparty_name")),
        "description": _nullable_str(row.get("transaction_description")),
        "bank_reference": _nullable_str(row.get("transaction_bank_reference")),
        "reconciliation_status": _nullable_str(row.get("transaction_reconciliation_status")),
        "score": _nullable_float(row.get("score")),
        "match_confidence": _nullable_str(row.get("match_confidence")),
        "match_status": _nullable_str(row.get("match_status")),
    }


def _derive_match_state(row: RowMapping, *, latest_match_row: RowMapping | None) -> str:
    # 中文注释：Artifacts > Invoices 的上游查询已经只放行 confirmed + PASS/WARN。
    # 这里仍保留一层防御判断，防止未来调用方绕过 store 时把未确认 OCR 候选误展示为
    # Unmatched；真正进入列表的 confirmed 凭证若尚无匹配结果，则表达为“未匹配”。
    if latest_match_row is not None and latest_match_row.get("transaction_id") is not None:
        reconciliation_status = str(latest_match_row.get("reconciliation_status") or "").lower()
        transaction_reconciliation_status = str(
            latest_match_row.get("transaction_reconciliation_status") or ""
        ).lower()
        if reconciliation_status == "matched" or transaction_reconciliation_status == "matched":
            return "matched"

    confirmation_status = str(row.get("confirmation_status") or "").lower()
    verification_status = str(row.get("verification_status") or "").upper()
    if confirmation_status != "confirmed" or verification_status not in {"PASS", "WARN"}:
        return "pending"
    return "unmatched"


def _build_category_label(*, pcg_code: str | None, category_row: RowMapping | None) -> str | None:
    if pcg_code is None:
        return None
    if category_row is None:
        return pcg_code
    display_name = _first_string(
        category_row.get("display_name_sme"),
        category_row.get("display_name_fr"),
        category_row.get("label_fr"),
    )
    if display_name is None:
        return pcg_code
    return f"{display_name} ({pcg_code})"


def _datetime_to_date_string(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.astimezone(UTC).date().isoformat()
    return _nullable_str(value)


def _datetime_to_iso_string(value: object) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    normalized = _nullable_str(value)
    return normalized or ""


def _nullable_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _read_line_item_tax_rate(item: Mapping[str, object]) -> float | None:
    # AI 编辑注释：历史 OCR 字段仍叫 `tva_rate`，但欧洲通用语义是 VAT / Tax rate。
    # 这里同时接受后续可能进入数据层的 `vat_rate`，保持只读详情 API 向前兼容。
    tax_rate = _nullable_float(item.get("tva_rate"))
    if tax_rate is not None:
        return tax_rate
    return _nullable_float(item.get("vat_rate"))


def _nullable_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in (_nullable_str(item) for item in value) if item is not None]


def _mapping_list(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _read_line_item_amount_minor(
    item: Mapping[str, object],
    *,
    minor_key: str,
    major_key: str,
) -> int | None:
    # AI 编辑注释：若数据库里已经落了 `*_minor`，这里直接透传；
    # 若仍是 OCR 原始结构的主币金额，则集中在后端视图层完成换算，
    # 保持前端详情表格只面对一种稳定金额契约。
    minor_value = _nullable_int(item.get(minor_key))
    if minor_value is not None:
        return minor_value
    return _major_currency_to_minor(item.get(major_key))


def _major_currency_to_minor(value: object) -> int | None:
    # AI 编辑注释：OCR 行项目金额以主币单位保存时，`3500.0` 表示 3500.00 EUR。
    # 前端格式化 helpers 统一假设传入的是 cent 级整数，因此这里用 Decimal 做
    # 四舍五入换算，避免浮点误差把 100.50 这类金额转成 10049 或 10051。
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return int((decimal_value * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _nullable_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _first_string(*values: object) -> str | None:
    for value in values:
        normalized = _nullable_str(value)
        if normalized is not None:
            return normalized
    return None


def _suffix_from_mime(mime_type: str) -> str:
    return {
        "application/pdf": ".pdf",
        "image/heic": ".heic",
        "image/heif": ".heif",
        "image/jpeg": ".jpg",
        "image/png": ".png",
    }.get(mime_type, "")
