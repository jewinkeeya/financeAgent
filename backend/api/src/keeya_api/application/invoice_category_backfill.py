"""历史 invoices 分类建议回填。

本模块复用 OCR confirmed 投影使用的本地分类 helper，专门服务一次性 dry-run /
apply 命令。默认模式只补空的 invoices.suggested_category_id /
suggested_pcg_code；显式 repair 模式才会修复既有本地建议与当前强规则冲突的行。
两种模式都不创建 PRD09 job，也不修改 OCR record。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.invoice_category_suggestion import (
    category_id_for_pcg_code,
    suggest_invoice_category_from_confirmed_fields,
)
from migrations.schema import company_accounting_profiles, invoices, pcg_categories


@dataclass(frozen=True, slots=True)
class InvoiceCategoryBackfillProposal:
    """单张 invoice 的拟回填结果。"""

    invoice_id: str
    company_id: str
    source_file_id: str
    supplier_name: str | None
    previous_category_id: str | None
    previous_pcg_code: str | None
    suggested_category_id: str | None
    suggested_pcg_code: str | None
    reason_code: str
    matched_keywords: tuple[str, ...]
    overwrite_existing: bool = False

    def to_report_row(self) -> dict[str, object]:
        """转换成脚本可打印的稳定报告行。"""

        return {
            "invoice_id": self.invoice_id,
            "company_id": self.company_id,
            "source_file_id": self.source_file_id,
            "supplier_name": self.supplier_name,
            "previous_category_id": self.previous_category_id,
            "previous_pcg_code": self.previous_pcg_code,
            "suggested_category_id": self.suggested_category_id,
            "suggested_pcg_code": self.suggested_pcg_code,
            "reason_code": self.reason_code,
            "matched_keywords": list(self.matched_keywords),
            "overwrite_existing": self.overwrite_existing,
        }


def build_invoice_category_backfill_proposals(
    connection: Connection,
    *,
    company_id: str | None = None,
    limit: int | None = None,
    include_existing_conflicts: bool = False,
) -> list[InvoiceCategoryBackfillProposal]:
    """扫描历史 invoices，并返回 dry-run / apply 共用的回填建议。

    中文注释：
    1. 默认查询范围只包含 category 或 PCG 仍为空的历史 invoice；
    2. repair 模式会额外扫描有 line_items_json 的历史 invoice，但只对“旧本地建议
       与当前强规则冲突”的行生成覆盖 proposal；
    3. 已存在 PCG 但 category 为空时，只做 PCG -> 通俗 category 的确定性映射；
    4. 两者都为空时，才基于 invoice.line_items_json 和供应商文本推断。
    """

    category_rows = _load_active_pcg_categories(connection)
    active_pcg_codes = {
        str(row["pcg_code"]) for row in category_rows if _optional_string(row.get("pcg_code"))
    }
    statement = (
        select(
            invoices.c.id,
            invoices.c.company_id,
            invoices.c.source_file_id,
            invoices.c.supplier_name,
            invoices.c.invoice_number,
            invoices.c.suggested_category_id,
            invoices.c.suggested_pcg_code,
            invoices.c.line_items_json,
            company_accounting_profiles.c.industry_type,
        )
        .select_from(
            invoices.outerjoin(
                company_accounting_profiles,
                company_accounting_profiles.c.company_id == invoices.c.company_id,
            )
        )
        .where(
            or_(
                invoices.c.suggested_category_id.is_(None),
                invoices.c.suggested_category_id == "",
                invoices.c.suggested_pcg_code.is_(None),
                invoices.c.suggested_pcg_code == "",
                invoices.c.line_items_json.is_not(None) if include_existing_conflicts else False,
            )
        )
        .order_by(invoices.c.company_id.asc(), invoices.c.id.asc())
    )
    if company_id is not None:
        statement = statement.where(invoices.c.company_id == company_id)
    if limit is not None:
        statement = statement.limit(limit)
    rows = connection.execute(statement).mappings().all()
    proposals: list[InvoiceCategoryBackfillProposal] = []
    for row in rows:
        proposal = _proposal_from_invoice_row(
            row,
            category_rows=category_rows,
            active_pcg_codes=active_pcg_codes,
            include_existing_conflicts=include_existing_conflicts,
        )
        if proposal is not None:
            proposals.append(proposal)
    return proposals


def apply_invoice_category_backfill(
    connection: Connection,
    proposals: Iterable[InvoiceCategoryBackfillProposal],
    *,
    now: datetime,
) -> int:
    """按 dry-run proposal 执行更新，并返回实际更新行数。"""

    updated_count = 0
    for proposal in proposals:
        values: dict[str, object] = {"updated_at": now}
        conditions = [
            invoices.c.id == proposal.invoice_id,
            invoices.c.company_id == proposal.company_id,
        ]
        if proposal.overwrite_existing:
            # 中文注释：repair 模式必须精确匹配 dry-run 时看到的 previous 值才覆盖，
            # 避免用户在 dry-run 与 apply 之间人工改过分类后被脚本误写回旧判断。
            values["suggested_category_id"] = proposal.suggested_category_id
            values["suggested_pcg_code"] = proposal.suggested_pcg_code
            conditions.append(
                _previous_value_condition(
                    invoices.c.suggested_category_id,
                    proposal.previous_category_id,
                )
            )
            conditions.append(
                _previous_value_condition(
                    invoices.c.suggested_pcg_code,
                    proposal.previous_pcg_code,
                )
            )
        else:
            if proposal.suggested_category_id is not None:
                values["suggested_category_id"] = proposal.suggested_category_id
                conditions.append(_blank_column_condition(invoices.c.suggested_category_id))
            if proposal.suggested_pcg_code is not None:
                values["suggested_pcg_code"] = proposal.suggested_pcg_code
                conditions.append(_blank_column_condition(invoices.c.suggested_pcg_code))
        if len(values) == 1:
            continue
        result = connection.execute(
            update(invoices)
            .where(and_(*conditions))
            .values(**values)
        )
        updated_count += int(result.rowcount or 0)
    return updated_count


def _proposal_from_invoice_row(
    row: RowMapping,
    *,
    category_rows: list[RowMapping],
    active_pcg_codes: set[str],
    include_existing_conflicts: bool,
) -> InvoiceCategoryBackfillProposal | None:
    previous_category_id = _optional_string(row.get("suggested_category_id"))
    previous_pcg_code = _optional_string(row.get("suggested_pcg_code"))
    if previous_category_id is not None:
        if previous_pcg_code is None or not include_existing_conflicts:
            return None
        return _conflict_repair_proposal_from_invoice_row(
            row,
            category_rows=category_rows,
            previous_category_id=previous_category_id,
            previous_pcg_code=previous_pcg_code,
        )
    if previous_pcg_code is not None:
        category_id = (
            category_id_for_pcg_code(previous_pcg_code)
            if previous_pcg_code in active_pcg_codes
            else None
        )
        if category_id is None:
            return None
        return InvoiceCategoryBackfillProposal(
            invoice_id=str(row["id"]),
            company_id=str(row["company_id"]),
            source_file_id=str(row["source_file_id"]),
            supplier_name=_optional_string(row.get("supplier_name")),
            previous_category_id=previous_category_id,
            previous_pcg_code=previous_pcg_code,
            suggested_category_id=category_id,
            suggested_pcg_code=None,
            reason_code=f"existing_pcg_code.{previous_pcg_code}",
            matched_keywords=(),
        )

    confirmed_fields = _confirmed_fields_from_invoice_row(row)
    suggestion = suggest_invoice_category_from_confirmed_fields(
        confirmed_fields,
        candidate_pcg_categories=category_rows,
        industry_type=_optional_string(row.get("industry_type")),
    )
    if suggestion is None:
        return None
    return InvoiceCategoryBackfillProposal(
        invoice_id=str(row["id"]),
        company_id=str(row["company_id"]),
        source_file_id=str(row["source_file_id"]),
        supplier_name=_optional_string(row.get("supplier_name")),
        previous_category_id=previous_category_id,
        previous_pcg_code=previous_pcg_code,
        suggested_category_id=suggestion.category_id,
        suggested_pcg_code=suggestion.pcg_code,
        reason_code=suggestion.reason_code,
        matched_keywords=suggestion.matched_keywords,
    )


def _conflict_repair_proposal_from_invoice_row(
    row: RowMapping,
    *,
    category_rows: list[RowMapping],
    previous_category_id: str,
    previous_pcg_code: str,
) -> InvoiceCategoryBackfillProposal | None:
    previous_local_category = category_id_for_pcg_code(previous_pcg_code)
    if previous_local_category != previous_category_id:
        return None
    confirmed_fields = _confirmed_fields_from_invoice_row(row)
    suggestion = suggest_invoice_category_from_confirmed_fields(
        confirmed_fields,
        candidate_pcg_categories=category_rows,
        industry_type=_optional_string(row.get("industry_type")),
    )
    if suggestion is None:
        return None
    if (
        suggestion.category_id == previous_category_id
        and suggestion.pcg_code == previous_pcg_code
    ):
        return None
    # 中文注释：覆盖既有值比补空风险更高，因此 repair 只接受两个及以上关键词命中。
    # 这能覆盖 Bite/Internets/Latvian telecom 这类强证据，同时避免单个泛词误伤人工值。
    if len(suggestion.matched_keywords) < 2:
        return None
    return InvoiceCategoryBackfillProposal(
        invoice_id=str(row["id"]),
        company_id=str(row["company_id"]),
        source_file_id=str(row["source_file_id"]),
        supplier_name=_optional_string(row.get("supplier_name")),
        previous_category_id=previous_category_id,
        previous_pcg_code=previous_pcg_code,
        suggested_category_id=suggestion.category_id,
        suggested_pcg_code=suggestion.pcg_code,
        reason_code=f"repair_conflict.{suggestion.reason_code}",
        matched_keywords=suggestion.matched_keywords,
        overwrite_existing=True,
    )


def _confirmed_fields_from_invoice_row(row: Mapping[str, Any]) -> dict[str, Any]:
    # 中文注释：历史回填没有 raw/normalized OCR 参与，只把 invoice 已承载的正式字段
    # 重新包装成 confirmed_fields 形态，确保和在线投影链路使用同一套分类 helper。
    confirmed_fields: dict[str, Any] = {}
    for source_key, target_key in (
        ("supplier_name", "supplier_name"),
        ("invoice_number", "invoice_number"),
        ("line_items_json", "line_items_json"),
    ):
        value = row.get(source_key)
        if value is not None:
            confirmed_fields[target_key] = value
    return confirmed_fields


def _load_active_pcg_categories(connection: Connection) -> list[RowMapping]:
    return list(
        connection.execute(
            select(pcg_categories)
            .where(pcg_categories.c.is_active.is_(True))
            .order_by(pcg_categories.c.pcg_code.asc())
        )
        .mappings()
        .all()
    )


def _blank_column_condition(column: Any) -> Any:
    return or_(column.is_(None), column == "")


def _previous_value_condition(column: Any, previous_value: str | None) -> Any:
    if previous_value is None:
        return _blank_column_condition(column)
    return column == previous_value


def _optional_string(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None
