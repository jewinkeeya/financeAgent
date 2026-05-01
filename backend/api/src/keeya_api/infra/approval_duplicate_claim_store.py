"""审批凭证重复使用风险的只读存储查询。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.engine import Connection

from migrations.schema import approval_tickets


@dataclass(frozen=True, slots=True)
class DuplicateApprovalClaimSummary:
    """同公司历史审批候选的泛化重复风险摘要。"""

    detected: bool
    candidate_count: int
    source_file_ids: tuple[str, ...]
    scan_truncated: bool = False


def summarize_duplicate_approval_claims(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    current_ticket_id: str | None,
    limit: int = 500,
) -> DuplicateApprovalClaimSummary:
    """按 source_file_id 查找同公司历史审批候选，只返回泛化统计。

    中文注释：这里刻意不返回历史 ticket id、申请人或状态。重复使用凭证只是一条
    风险提示，不应借由 Main Chat payload 泄露用户未必有权查看的历史审批详情。
    """

    normalized_source_ids = _dedupe_string_values(source_file_ids)
    if not normalized_source_ids:
        return DuplicateApprovalClaimSummary(
            detected=False,
            candidate_count=0,
            source_file_ids=(),
            scan_truncated=False,
        )

    bounded_limit = max(1, min(int(limit), 5000))
    conditions = [
        approval_tickets.c.company_id == company_id,
        approval_tickets.c.ticket_type.in_(["expense", "external_service_purchase"]),
    ]
    if current_ticket_id:
        conditions.append(approval_tickets.c.id != current_ticket_id)
    rows = (
        connection.execute(
            select(
                approval_tickets.c.id,
                approval_tickets.c.source_doc_id,
                approval_tickets.c.evidence_source_file_ids,
            )
            .where(*conditions)
            .order_by(approval_tickets.c.updated_at.desc(), approval_tickets.c.id.asc())
            .limit(bounded_limit + 1)
        )
        .mappings()
        .all()
    )
    scan_truncated = len(rows) > bounded_limit
    rows_to_scan = rows[:bounded_limit]
    source_id_set = set(normalized_source_ids)
    matched_source_ids: list[str] = []
    candidate_count = 0

    for row in rows_to_scan:
        candidate_source_ids = _dedupe_string_values(
            [
                row.get("source_doc_id"),
                *_string_list(row.get("evidence_source_file_ids")),
            ]
        )
        matched_for_ticket = [
            source_id
            for source_id in normalized_source_ids
            if source_id in source_id_set.intersection(candidate_source_ids)
        ]
        if not matched_for_ticket:
            continue
        candidate_count += 1
        for source_id in matched_for_ticket:
            if source_id not in matched_source_ids:
                matched_source_ids.append(source_id)

    return DuplicateApprovalClaimSummary(
        detected=candidate_count > 0,
        candidate_count=candidate_count,
        source_file_ids=tuple(matched_source_ids),
        scan_truncated=scan_truncated,
    )


def _dedupe_string_values(values: Sequence[object]) -> tuple[str, ...]:
    output: list[str] = []
    for value in values:
        text = _string_value(value)
        if text is None or text in output:
            continue
        output.append(text)
    return tuple(output)


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        return [text for item in value if (text := _string_value(item)) is not None]
    return []


def _string_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None
