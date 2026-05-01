"""PRD09 分类只读视图服务。

本模块承接 PCG 目录、交易列表和交易详情查询。AI 拆分时刻意把展示投影、
期间解析和 enum 转换留在这里，避免 batch orchestrator 继续膨胀，且不改变
router 已消费的响应 schema。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import Enum
from typing import Any, TypeVar, cast

from fastapi import HTTPException, status
from sqlalchemy.engine import RowMapping

from keeya_api.infra.approval_workflow_store import get_consumable_approval_invoice
from keeya_api.infra.classification_store import (
    get_company_invoice,
    get_transaction_detail_row,
    list_active_pcg_categories,
    list_transaction_list_rows,
    load_approval_by_transaction,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    AllocationStatus,
    PcgCategoryListItemContract,
    PcgCategoryListResponseContract,
    TransactionListItemContract,
    TransactionListResponseContract,
)
from keeya_domain import AppRole, ClassificationSource, ClassificationStatus, PcgBalanceDirection

EnumT = TypeVar("EnumT", bound=Enum)


def list_pcg_category_catalog(
    *,
    auth_context: AuthContext,
    locale: str,
) -> PcgCategoryListResponseContract:
    """返回当前企业可见的 PCG 目录。

    这里同时处理行业过滤和业务友好展示名切换，保证前端只看到当前企业允许使用的
    科目集合，避免把仅某些行业可见的 PCG 选项错误地下发给所有公司。
    """

    category_rows, profile_row = list_active_pcg_categories(auth_context.company_id)
    industry_type = str(profile_row["industry_type"]) if profile_row is not None else "generic"
    prefer_business_friendly_display_name = auth_context.role in {
        AppRole.OWNER,
        AppRole.EMPLOYEE,
    }
    items: list[PcgCategoryListItemContract] = []
    for row in category_rows:
        category = _mapping_to_dict(row)
        if not _category_visible_for_industry(category, industry_type):
            continue
        items.append(
            PcgCategoryListItemContract(
                pcg_code=str(category["pcg_code"]),
                display_name=_resolve_display_name(
                    category,
                    locale,
                    prefer_business_friendly_display_name=prefer_business_friendly_display_name,
                ),
                label=_resolve_label(category, locale),
                icon=_nullable_str(category.get("icon")),
                color=_nullable_str(category.get("color")),
                balance_direction=_enum_or_none(
                    category.get("balance_direction"),
                    enum_type=PcgBalanceDirection,
                ),
                needs_invoice=bool(category["needs_invoice"]),
                report_bucket=_nullable_str(category.get("report_bucket")),
                allow_manual_classification=bool(category["allow_manual_classification"]),
            )
        )
    return PcgCategoryListResponseContract(items=items, total=len(items))


def list_transactions_view(
    *,
    auth_context: AuthContext,
    period_from: str | None,
    period_to: str | None,
    classification_status: str | None,
    reconciliation_status: str | None,
    page: int,
    page_size: int,
) -> TransactionListResponseContract:
    """返回交易列表视图。

    该视图只做聚合展示，不重算分类或对账真相；它读取正式表中的最新分类摘要，
    供列表页、待处理看板和 dashboard 使用。
    """

    normalized_period_from = _parse_period_start(period_from) if period_from is not None else None
    normalized_period_to = _parse_period_end(period_to) if period_to is not None else None
    if (
        normalized_period_from is not None
        and normalized_period_to is not None
        and normalized_period_from > normalized_period_to
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="period_from must be earlier than or equal to period_to",
        )
    rows, total = list_transaction_list_rows(
        auth_context.company_id,
        period_from=normalized_period_from,
        period_to=normalized_period_to,
        classification_status=classification_status,
        reconciliation_status=reconciliation_status,
        offset=(page - 1) * page_size,
        limit=page_size,
    )
    items = [
        TransactionListItemContract(
            id=str(row["id"]),
            booked_at=_isoformat(row["booked_at"]),
            amount_minor=int(row["amount_minor"]),
            currency=str(row["currency"]),
            counterparty_name=_nullable_str(row.get("counterparty_name")),
            description=_nullable_str(row.get("description")),
            bank_reference=_nullable_str(row.get("bank_reference")),
            reconciliation_status=str(row["reconciliation_status"]),
            classification_status=_enum_or_none(
                row.get("classification_status"),
                enum_type=ClassificationStatus,
            ),
            pcg_code=_nullable_str(row.get("pcg_code")),
            source=_enum_or_none(
                row.get("source"),
                enum_type=ClassificationSource,
            ),
            confidence=_nullable_float(row.get("confidence")),
            approval_ticket_id=_nullable_str(row.get("approval_ticket_id")),
            match_status=_nullable_str(row.get("match_status")),
            match_score=_nullable_float(row.get("match_score")),
            match_confidence=_nullable_str(row.get("match_confidence")),
            match_source=_nullable_str(row.get("match_source")),
            allocation_group_id=_nullable_str(row.get("allocation_group_id")),
            allocation_status=_enum_or_none(
                row.get("allocation_status"),
                enum_type=AllocationStatus,
            ),
            allocation_confidence=_nullable_float(row.get("allocation_confidence")),
            candidate_count=_nullable_int(row.get("candidate_count")),
        )
        for row in rows
    ]
    return TransactionListResponseContract(items=items, total=total)


def get_transaction_detail_view(
    *,
    auth_context: AuthContext,
    transaction_id: str,
) -> dict[str, object]:
    """返回交易详情页需要的最小真实视图。"""

    row = get_transaction_detail_row(auth_context.company_id, transaction_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="transaction not found")
    approval_row = load_approval_by_transaction(auth_context.company_id, transaction_id)
    invoice_row = None
    if approval_row is not None:
        # 中文注释：详情页优先复用正式 OCR evidence resolver；
        # 若历史审批单直接把 `source_doc_id` 指到 invoice id，则再走公司域内回读兜底，
        # 避免页面因为历史数据形态差异把已存在的关联票据完全隐藏。
        invoice_row = get_consumable_approval_invoice(auth_context.company_id, approval_row)
        source_doc_id = _nullable_str(approval_row.get("source_doc_id"))
        if invoice_row is None and source_doc_id is not None:
            invoice_row = get_company_invoice(auth_context.company_id, source_doc_id)
    return {
        "transaction": {
            "id": str(row["id"]),
            "booked_at": _isoformat(row["booked_at"]),
            "amount_minor": int(row["amount_minor"]),
            "currency": str(row["currency"]),
            "counterparty_name": _nullable_str(row.get("counterparty_name")),
            "description": _nullable_str(row.get("description")),
            "bank_reference": _nullable_str(row.get("bank_reference")),
            "reconciliation_status": str(row["reconciliation_status"]),
            "classification_status": _nullable_str(row.get("classification_status")),
            "pcg_code": _nullable_str(row.get("pcg_code")),
            "source": _nullable_str(row.get("source")),
            "confidence": _nullable_float(row.get("confidence")),
            "approval_ticket_id": _nullable_str(row.get("approval_ticket_id")),
            "match_status": _nullable_str(row.get("match_status")),
            "match_score": _nullable_float(row.get("match_score")),
            "match_confidence": _nullable_str(row.get("match_confidence")),
            "match_source": _nullable_str(row.get("match_source")),
            "allocation_group_id": _nullable_str(row.get("allocation_group_id")),
            "allocation_status": _nullable_str(row.get("allocation_status")),
            "allocation_confidence": _nullable_float(row.get("allocation_confidence")),
            "candidate_count": _nullable_int(row.get("candidate_count")),
            "reasoning": _nullable_str(row.get("classification_reasoning")),
        },
        "approval_ticket_id": (
            _nullable_str(approval_row.get("id")) if approval_row is not None else None
        ),
        "linked_invoice": (
            {
                "id": str(invoice_row["id"]),
                "supplier_name": _nullable_str(invoice_row.get("supplier_name")),
                "invoice_number": _nullable_str(invoice_row.get("invoice_number")),
                "invoice_date": _isoformat(invoice_row.get("invoice_date")),
                "amount_minor": (
                    int(invoice_row["invoice_amount_minor"])
                    if invoice_row.get("invoice_amount_minor") is not None
                    else None
                ),
                "currency": _nullable_str(invoice_row.get("currency")),
            }
            if invoice_row is not None
            else None
        ),
    }


def _category_visible_for_industry(row: Mapping[str, Any], industry_type: str) -> bool:
    """判断 PCG 是否对当前行业可见。

    该判断同时服务于目录展示和 LLM fallback 候选构造，避免出现“前端看不到，
    但模型仍能选中”的越权科目。
    """

    industry_scope = row.get("industry_scope")
    if not isinstance(industry_scope, list):
        return True
    normalized_scope = {str(value) for value in industry_scope}
    return "generic" in normalized_scope or industry_type in normalized_scope


def _resolve_display_name(
    row: Mapping[str, Any],
    locale: str,
    *,
    prefer_business_friendly_display_name: bool = False,
) -> str:
    mapping = _mapping_to_dict(row)
    # 中文注释：历史 SQL 列名仍叫 `display_name_sme`，当前先保持存量 schema 不动；
    # 这里仅在服务层把语义收敛为“业务友好展示名”，避免新代码继续传播 SME 命名。
    if prefer_business_friendly_display_name and mapping.get("display_name_sme"):
        return str(mapping["display_name_sme"])
    if locale.startswith("zh") and mapping.get("display_name_zh"):
        return str(mapping["display_name_zh"])
    if locale.startswith("en") and mapping.get("display_name_en"):
        return str(mapping["display_name_en"])
    return str(mapping["display_name_fr"])


def _resolve_label(row: Mapping[str, Any], locale: str) -> str:
    mapping = _mapping_to_dict(row)
    if locale.startswith("zh") and mapping.get("label_zh"):
        return str(mapping["label_zh"])
    if locale.startswith("en") and mapping.get("label_en"):
        return str(mapping["label_en"])
    return str(mapping["label_fr"])


def _parse_period_start(value: str) -> datetime:
    return datetime.fromisoformat(f"{value}T00:00:00+00:00")


def _parse_period_end(value: str) -> datetime:
    return datetime.fromisoformat(f"{value}T23:59:59+00:00")


def _isoformat(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _nullable_float(value: object) -> float | None:
    if value is None:
        return None
    return float(str(value))


def _nullable_int(value: object) -> int | None:
    if value is None:
        return None
    return int(str(value))


def _mapping_to_dict(row: Mapping[str, Any] | RowMapping) -> dict[str, Any]:
    return dict(row)


def _enum_or_none(
    value: object,
    *,
    enum_type: type[EnumT],
) -> EnumT | None:
    if value is None:
        return None
    enum_constructor = cast(Any, enum_type)
    return cast(EnumT, enum_constructor(str(value)))
