"""审批单凭证级分摊读取 helper。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import invoices


def list_confirmed_voucher_invoices_for_approval(
    connection: Connection,
    *,
    company_id: str,
    approval_row: Mapping[str, Any] | RowMapping,
) -> list[RowMapping]:
    """按审批单证据顺序读取可参与凭证级分摊的 confirmed invoices。"""

    evidence_refs = _approval_evidence_refs(approval_row)
    if not evidence_refs:
        return []
    rows = list(
        connection.execute(
            select(invoices).where(
                invoices.c.company_id == company_id,
                invoices.c.confirmation_status == "confirmed",
                invoices.c.verification_status != "FAIL",
                or_(
                    invoices.c.id.in_(evidence_refs),
                    invoices.c.source_file_id.in_(evidence_refs),
                ),
            )
        )
        .mappings()
        .all()
    )
    evidence_order = {ref: index for index, ref in enumerate(evidence_refs)}
    return sorted(rows, key=lambda row: _voucher_sort_key(row, evidence_order))


def _approval_evidence_refs(approval_row: Mapping[str, Any] | RowMapping) -> list[str]:
    refs: list[str] = []
    source_doc_id = _nullable_str(approval_row.get("source_doc_id"))
    if source_doc_id is not None:
        refs.append(source_doc_id)
    for value in _string_list(approval_row.get("evidence_source_file_ids")):
        if value not in refs:
            refs.append(value)
    return refs


def _voucher_sort_key(
    row: Mapping[str, Any] | RowMapping,
    evidence_order: Mapping[str, int],
) -> tuple[int, str, str]:
    invoice_order = evidence_order.get(str(row["id"]))
    source_file_order = evidence_order.get(str(row["source_file_id"]))
    order = min(
        invoice_order if invoice_order is not None else 999_999,
        source_file_order if source_file_order is not None else 999_999,
    )
    date_value = row.get("invoice_date") or row.get("created_at")
    if isinstance(date_value, datetime):
        date_key = date_value.isoformat()
    else:
        date_key = str(date_value or "")
    return (order, date_key, str(row["id"]))


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item not in (None, "")]


def _nullable_str(value: object) -> str | None:
    if value in (None, ""):
        return None
    return str(value)
