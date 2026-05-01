"""凭证只读查询存储层。

本模块只负责把 invoices/source_files/approval_tickets/approval_transaction_matches/
transactions 这几张正式表拼成前端读取所需的最小只读投影，不在这里解释业务状态，
也不把 OCR/匹配结果重新写回数据库。
"""

from __future__ import annotations

from sqlalchemy import MetaData, Table, and_, inspect, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.sql.elements import ColumnElement

from migrations.schema import (
    approval_tickets,
    approval_transaction_matches,
    invoices,
    source_files,
    transactions,
)

from .database import get_engine


def list_company_invoice_rows(company_id: str) -> list[RowMapping]:
    """读取当前公司可见的凭证列表基础行。"""

    statement = (
        select(
            invoices,
            source_files.c.mime_type.label("source_file_mime_type"),
            source_files.c.download_url.label("source_file_download_url"),
            source_files.c.preview_url.label("source_file_preview_url"),
            source_files.c.storage_key.label("source_file_storage_key"),
            source_files.c.original_filename.label("source_file_original_filename"),
            source_files.c.created_at.label("source_file_created_at"),
        )
        .select_from(
            invoices.join(
                source_files,
                (invoices.c.company_id == source_files.c.company_id)
                & (invoices.c.source_file_id == source_files.c.id),
            )
        )
        .where(
            invoices.c.company_id == company_id,
            _invoice_artifact_visibility_filter(),
        )
        .order_by(
            invoices.c.updated_at.desc(),
            invoices.c.created_at.desc(),
            invoices.c.id.desc(),
        )
    )
    with get_engine().begin() as connection:
        return list(connection.execute(statement).mappings().all())


def get_company_invoice_row(company_id: str, invoice_id: str) -> RowMapping | None:
    """读取单张凭证详情页所需的基础行。"""

    statement = (
        select(
            invoices,
            source_files.c.mime_type.label("source_file_mime_type"),
            source_files.c.download_url.label("source_file_download_url"),
            source_files.c.preview_url.label("source_file_preview_url"),
            source_files.c.storage_key.label("source_file_storage_key"),
            source_files.c.original_filename.label("source_file_original_filename"),
            source_files.c.created_at.label("source_file_created_at"),
        )
        .select_from(
            invoices.join(
                source_files,
                (invoices.c.company_id == source_files.c.company_id)
                & (invoices.c.source_file_id == source_files.c.id),
            )
        )
        .where(
            invoices.c.company_id == company_id,
            invoices.c.id == invoice_id,
            _invoice_artifact_visibility_filter(),
        )
    )
    with get_engine().begin() as connection:
        return connection.execute(statement).mappings().one_or_none()


def list_latest_invoice_match_rows(company_id: str) -> list[RowMapping]:
    """按 invoice_id 返回最新一条通过审批证据链解析得到的匹配记录。

    中文注释：匹配真相已经收敛到 `approval_ticket + transaction`，因此这里不能再
    直接靠匹配表里的 invoice 外键回查。新的读路径是：
    `invoice -> source_file -> approval_tickets evidence -> approval_transaction_matches`。
    """

    with get_engine().begin() as connection:
        invoice_rows = _list_company_invoice_identity_rows(connection, company_id=company_id)
        approval_rows = _list_company_invoice_referencing_approval_rows(
            connection,
            company_id=company_id,
        )
        approval_match_rows = _list_company_approval_match_rows(
            connection,
            company_id=company_id,
        )

    latest_by_invoice = _build_latest_match_rows_by_invoice(
        invoice_rows=invoice_rows,
        approval_rows=approval_rows,
        approval_match_rows=approval_match_rows,
    )
    return list(latest_by_invoice.values())


def get_latest_invoice_match_row(company_id: str, invoice_id: str) -> RowMapping | None:
    """读取单张凭证通过审批证据链解析得到的最新匹配记录及流水摘要。"""

    with get_engine().begin() as connection:
        invoice_row = connection.execute(
            select(
                invoices.c.id.label("invoice_id"),
                invoices.c.source_file_id.label("source_file_id"),
            ).where(
                invoices.c.company_id == company_id,
                invoices.c.id == invoice_id,
            )
        ).mappings().one_or_none()
        if invoice_row is None:
            return None

        approval_rows = _list_company_invoice_referencing_approval_rows(
            connection,
            company_id=company_id,
        )
        approval_match_rows = _list_company_approval_match_rows(
            connection,
            company_id=company_id,
        )

    latest_by_invoice = _build_latest_match_rows_by_invoice(
        invoice_rows=[invoice_row],
        approval_rows=approval_rows,
        approval_match_rows=approval_match_rows,
    )
    return latest_by_invoice.get(invoice_id)


def _list_company_invoice_identity_rows(
    connection,
    *,
    company_id: str,
) -> list[RowMapping]:
    """读取 invoice -> source_file 的最小映射。

    中文注释：这里故意只取 `id + source_file_id`，因为后续只需要把审批单证据链解析
    回具体 invoice，避免把完整 OCR 字段重复搬运到辅助读路径。
    """

    return list(
        connection.execute(
            select(
                invoices.c.id.label("invoice_id"),
                invoices.c.source_file_id.label("source_file_id"),
            ).where(invoices.c.company_id == company_id)
        )
        .mappings()
        .all()
    )


def _list_company_invoice_referencing_approval_rows(
    connection,
    *,
    company_id: str,
) -> list[RowMapping]:
    """读取当前公司审批单侧的证据归属与回写交易摘要。

    中文注释：invoice 详情页现在必须从审批单证据链反查匹配结果，因此这里把
    `source_doc_id / evidence_source_file_ids / matched_transaction_id` 一次取齐，
    再在 Python 层解析“这张凭证被哪些审批单引用”。
    """

    statement = (
        select(
            approval_tickets.c.id.label("approval_ticket_id"),
            approval_tickets.c.source_doc_id,
            approval_tickets.c.evidence_source_file_ids,
            approval_tickets.c.matched_transaction_id,
            approval_tickets.c.reconciliation_status.label("approval_reconciliation_status"),
            approval_tickets.c.updated_at.label("approval_updated_at"),
            approval_tickets.c.created_at.label("approval_created_at"),
            transactions.c.booked_at.label("transaction_booked_at"),
            transactions.c.amount_minor.label("transaction_amount_minor"),
            transactions.c.currency.label("transaction_currency"),
            transactions.c.counterparty_name.label("transaction_counterparty_name"),
            transactions.c.description.label("transaction_description"),
            transactions.c.bank_reference.label("transaction_bank_reference"),
            transactions.c.reconciliation_status.label("transaction_reconciliation_status"),
        )
        .select_from(
            approval_tickets.outerjoin(
                transactions,
                (approval_tickets.c.company_id == transactions.c.company_id)
                & (approval_tickets.c.matched_transaction_id == transactions.c.id),
            )
        )
        .where(approval_tickets.c.company_id == company_id)
        .order_by(
            approval_tickets.c.updated_at.desc(),
            approval_tickets.c.created_at.desc(),
            approval_tickets.c.id.desc(),
        )
    )
    return list(connection.execute(statement).mappings().all())


def _list_company_approval_match_rows(
    connection,
    *,
    company_id: str,
) -> list[RowMapping]:
    """读取审批单与流水的正式匹配真相及流水摘要。

    中文注释：这里不再尝试携带 invoice 维度；调用方需要先从审批单证据链解析出
    “哪些 invoice 属于哪个 approval”，再把匹配结果投影回对应 invoice。
    """

    match_table = _resolve_approval_match_table(connection)
    if match_table is None:
        return []

    statement = (
        select(
            match_table.c.id.label("id"),
            match_table.c.approval_ticket_id,
            match_table.c.transaction_id,
            match_table.c.match_status,
            match_table.c.reconciliation_status,
            match_table.c.score,
            match_table.c.match_confidence,
            match_table.c.updated_at,
            match_table.c.created_at,
            transactions.c.booked_at.label("transaction_booked_at"),
            transactions.c.amount_minor.label("transaction_amount_minor"),
            transactions.c.currency.label("transaction_currency"),
            transactions.c.counterparty_name.label("transaction_counterparty_name"),
            transactions.c.description.label("transaction_description"),
            transactions.c.bank_reference.label("transaction_bank_reference"),
            transactions.c.reconciliation_status.label("transaction_reconciliation_status"),
        )
        .select_from(
            match_table.outerjoin(
                transactions,
                (match_table.c.company_id == transactions.c.company_id)
                & (match_table.c.transaction_id == transactions.c.id),
            )
        )
        .where(
            match_table.c.company_id == company_id,
            match_table.c.approval_ticket_id.is_not(None),
            match_table.c.transaction_id.is_not(None),
        )
        .order_by(
            match_table.c.updated_at.desc(),
            match_table.c.created_at.desc(),
            match_table.c.id.desc(),
        )
    )
    return list(connection.execute(statement).mappings().all())


def _resolve_approval_match_table(connection) -> Table | None:
    """解析当前数据库里可用于审批-流水匹配读取的表对象。"""

    # AI 编辑注释：线上库目前仍保留旧表名 `invoice_transaction_matches`，
    # 但当前代码与 PRD 语义已经收敛为审批单-流水匹配。这里把兼容限制在只读查询层：
    # 优先使用新表名；若线上尚未改表名，则反射旧表读取相同字段；若两者都不存在，
    # 凭证列表只退化为“无匹配状态”，不能因为辅助对账表缺失影响凭证主列表。
    table_names = set(inspect(connection).get_table_names())
    if approval_transaction_matches.name in table_names:
        return approval_transaction_matches
    if "invoice_transaction_matches" in table_names:
        return Table("invoice_transaction_matches", MetaData(), autoload_with=connection)
    return None


def _build_latest_match_rows_by_invoice(
    *,
    invoice_rows: list[RowMapping],
    approval_rows: list[RowMapping],
    approval_match_rows: list[RowMapping],
) -> dict[str, RowMapping]:
    """把 approval-centric 真相重新投影为 invoice 详情所需的最新匹配视图。

    中文注释：这里的关键不是“invoice 直接匹配哪条流水”，而是“引用了这张 invoice
    所属 source_file 的审批单，当前最新匹配到了哪条流水”。因此算法分两步：
    1. 先把审批单解析到它引用的 invoice 集合；
    2. 再把审批单匹配结果投影回这些 invoice。
    """

    invoice_ids_by_source_file: dict[str, list[str]] = {}
    known_invoice_ids: set[str] = set()
    for row in invoice_rows:
        invoice_id = str(row["invoice_id"])
        source_file_id = str(row["source_file_id"])
        known_invoice_ids.add(invoice_id)
        invoice_ids_by_source_file.setdefault(source_file_id, []).append(invoice_id)

    invoice_ids_by_approval: dict[str, set[str]] = {}
    for approval_row in approval_rows:
        approval_ticket_id = _nullable_str(approval_row.get("approval_ticket_id"))
        if approval_ticket_id is None:
            continue
        resolved_invoice_ids = _resolve_invoice_ids_for_approval(
            approval_row=approval_row,
            invoice_ids_by_source_file=invoice_ids_by_source_file,
            known_invoice_ids=known_invoice_ids,
        )
        if resolved_invoice_ids:
            invoice_ids_by_approval[approval_ticket_id] = resolved_invoice_ids

    latest_by_invoice: dict[str, RowMapping] = {}
    for match_row in approval_match_rows:
        approval_ticket_id = _nullable_str(match_row.get("approval_ticket_id"))
        if approval_ticket_id is None:
            continue
        for invoice_id in invoice_ids_by_approval.get(approval_ticket_id, set()):
            latest_by_invoice.setdefault(
                invoice_id,
                _with_invoice_id(match_row, invoice_id=invoice_id),
            )

    for approval_row in approval_rows:
        approval_ticket_id = _nullable_str(approval_row.get("approval_ticket_id"))
        if approval_ticket_id is None:
            continue
        if approval_row.get("matched_transaction_id") is None:
            continue
        fallback_row = _approval_row_to_fallback_match_row(approval_row)
        for invoice_id in invoice_ids_by_approval.get(approval_ticket_id, set()):
            latest_by_invoice.setdefault(
                invoice_id,
                _with_invoice_id(fallback_row, invoice_id=invoice_id),
            )

    return latest_by_invoice


def _resolve_invoice_ids_for_approval(
    *,
    approval_row: RowMapping,
    invoice_ids_by_source_file: dict[str, list[str]],
    known_invoice_ids: set[str],
) -> set[str]:
    """把单张审批单解析成它当前引用的 invoice 集合。"""

    resolved_invoice_ids: set[str] = set()
    source_doc_id = _nullable_str(approval_row.get("source_doc_id"))
    if source_doc_id is not None:
        if source_doc_id in known_invoice_ids:
            resolved_invoice_ids.add(source_doc_id)
        for invoice_id in invoice_ids_by_source_file.get(source_doc_id, []):
            resolved_invoice_ids.add(invoice_id)

    for source_file_id in _string_list(approval_row.get("evidence_source_file_ids")):
        for invoice_id in invoice_ids_by_source_file.get(source_file_id, []):
            resolved_invoice_ids.add(invoice_id)
    return resolved_invoice_ids


def _approval_row_to_fallback_match_row(approval_row: RowMapping) -> dict[str, object]:
    """把审批单上的 `matched_transaction_id` 投影成匹配行兼容视图。

    中文注释：这是给历史数据和极简调试数据的兼容兜底。
    如果正式 `approval_transaction_matches` 还没补齐，但审批单已经回写了
    `matched_transaction_id`，invoice 详情页仍然应该能看到真实已匹配状态。
    """

    return {
        "id": None,
        "approval_ticket_id": _nullable_str(approval_row.get("approval_ticket_id")),
        "transaction_id": _nullable_str(approval_row.get("matched_transaction_id")),
        "match_status": "approval_ticket_linked",
        "reconciliation_status": _nullable_str(approval_row.get("approval_reconciliation_status")),
        "score": None,
        "match_confidence": None,
        "updated_at": approval_row.get("approval_updated_at"),
        "created_at": approval_row.get("approval_created_at"),
        "transaction_booked_at": approval_row.get("transaction_booked_at"),
        "transaction_amount_minor": approval_row.get("transaction_amount_minor"),
        "transaction_currency": approval_row.get("transaction_currency"),
        "transaction_counterparty_name": approval_row.get("transaction_counterparty_name"),
        "transaction_description": approval_row.get("transaction_description"),
        "transaction_bank_reference": approval_row.get("transaction_bank_reference"),
        "transaction_reconciliation_status": approval_row.get("transaction_reconciliation_status"),
    }


def _with_invoice_id(row: RowMapping | dict[str, object], *, invoice_id: str) -> RowMapping:
    """为 invoice 视图补回稳定的 `invoice_id` 键。"""

    payload = dict(row)
    payload["invoice_id"] = invoice_id
    return payload


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        if item is None:
            continue
        normalized = str(item).strip()
        if normalized:
            items.append(normalized)
    return items


def _invoice_artifact_visibility_filter() -> ColumnElement[bool]:
    """返回 Artifacts > Invoices 的只读可见性条件。

    AI 编辑注释：OCR runtime 会为待确认、失败、待补件任务保留 invoices 壳，
    供审批确认面、action token 和审计链路继续定位；但这些壳不是正式凭证。
    Artifacts > Invoices 只展示已经确认且 checker 未失败的凭证，避免把 OCR 候选
    或失败材料误导成可对账/可下游消费的业务事实。
    """

    return and_(
        invoices.c.confirmation_status == "confirmed",
        invoices.c.verification_status.in_(("PASS", "WARN")),
    )
