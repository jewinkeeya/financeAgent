"""凭证级分摊 PCG 规则记忆。

本模块只处理“人工分摊页里，用户在某张凭证旁手工选择 PCG 并勾选未来沿用”的记忆。
金额分摊仍由 OCR 金额、审批金额和人工 allocation line 负责，绝不能从 memory 推导。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.classification_rule_writeback import build_runtime_memory_scope
from keeya_api.application.reconciliation_voucher_allocation_service import VoucherAllocationLine
from keeya_api.infra.approval_voucher_allocation_store import (
    list_confirmed_voucher_invoices_for_approval,
)
from keeya_api.infra.classification_store import get_company_profile
from keeya_api.memory.rule_topics import find_active_rule_topic, upsert_rule_topic
from keeya_api.utils.text import normalize_text
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ManualReconciliationAllocationLineContract

VOUCHER_PCG_RULE_SOURCE = "manual_allocation_voucher_pcg"
VOUCHER_PCG_RULE_CONFIDENCE = 1.0


@dataclass(frozen=True, slots=True)
class VoucherPcgRuleWriteback:
    """等待写入 rule topic 的凭证级 PCG 记忆载荷。"""

    counterparty_name: str
    industry_type: str
    pcg_code: str


def apply_voucher_pcg_rule_memory(
    *,
    auth_context: AuthContext,
    approval_row: Mapping[str, Any] | RowMapping,
    invoice_rows: Sequence[Mapping[str, Any] | RowMapping],
    voucher_lines: Sequence[VoucherAllocationLine],
) -> list[VoucherAllocationLine]:
    """在 allocation draft 中用已确认的凭证级 PCG 规则预填候选科目。

    AI 编辑注释：这里的 memory 只覆盖 `allocated_pcg_code` 建议值；`amount_minor`、
    `allocation_basis` 和候选范围仍完全来自审批单、confirmed OCR 凭证与数据库真相。
    """

    if not invoice_rows or not voucher_lines:
        return list(voucher_lines)

    scope = build_runtime_memory_scope(auth_context)
    industry_type = _company_industry_type(auth_context.company_id)
    invoice_by_id = {str(row["id"]): row for row in invoice_rows}
    enhanced_lines: list[VoucherAllocationLine] = []
    for line in voucher_lines:
        invoice_row = invoice_by_id.get(line.invoice_id or line.source_line_id)
        counterparty_name = build_voucher_pcg_rule_counterparty(
            approval_row=approval_row,
            invoice_row=invoice_row,
        )
        rule_topic = find_active_rule_topic(
            scope,
            counterparty_name=counterparty_name,
            industry_type=industry_type,
        )
        if rule_topic is None:
            enhanced_lines.append(line)
            continue
        enhanced_lines.append(replace(line, allocated_pcg_code=rule_topic.pcg_code))
    return enhanced_lines


def build_voucher_pcg_rule_writebacks(
    *,
    connection: Connection,
    company_id: str,
    lines: Sequence[ManualReconciliationAllocationLineContract],
    approvals_by_id: Mapping[str, Mapping[str, Any]],
) -> list[VoucherPcgRuleWriteback]:
    """把用户显式勾选的凭证行转换成 rule topic 写入载荷。"""

    industry_type = _company_industry_type(company_id)
    writebacks: list[VoucherPcgRuleWriteback] = []
    invoice_rows_by_approval: dict[str, list[RowMapping]] = {}
    for line in lines:
        if not line.apply_pcg_to_future:
            continue
        _assert_voucher_pcg_rule_line(line)
        approval_row = approvals_by_id[line.approval_ticket_id]
        invoice_rows = invoice_rows_by_approval.setdefault(
            line.approval_ticket_id,
            list_confirmed_voucher_invoices_for_approval(
                connection,
                company_id=company_id,
                approval_row=approval_row,
            ),
        )
        invoice_row = _resolve_invoice_row_for_line(line=line, invoice_rows=invoice_rows)
        if invoice_row is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="apply_pcg_to_future requires a confirmed voucher invoice",
            )
        counterparty_name = build_voucher_pcg_rule_counterparty(
            approval_row=approval_row,
            invoice_row=invoice_row,
        )
        if not normalize_text(counterparty_name):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="apply_pcg_to_future requires voucher supplier or approval counterparty",
            )
        writebacks.append(
            VoucherPcgRuleWriteback(
                counterparty_name=counterparty_name,
                industry_type=industry_type,
                pcg_code=str(line.allocated_pcg_code),
            )
        )
    return writebacks


def write_voucher_pcg_rule_topics(
    *,
    auth_context: AuthContext,
    writebacks: Sequence[VoucherPcgRuleWriteback],
    reasoning: str | None,
) -> None:
    """将凭证级 PCG 记忆写入 rule topic 文件。"""

    if not writebacks:
        return
    scope = build_runtime_memory_scope(auth_context)
    for writeback in writebacks:
        # AI 编辑注释：复用 rule topic 存储和索引能力，但使用专属 source 与复合 identity，
        # 避免交易对手级分类记忆和凭证级分摊 PCG 记忆互相误命中。
        upsert_rule_topic(
            scope,
            counterparty_name=writeback.counterparty_name,
            industry_type=writeback.industry_type,
            pcg_code=writeback.pcg_code,
            reasoning=reasoning,
            actor_id=auth_context.actor_id,
            source_channel=auth_context.channel.value,
            confidence=VOUCHER_PCG_RULE_CONFIDENCE,
            apply_to_future=True,
            source=VOUCHER_PCG_RULE_SOURCE,
        )


def build_voucher_pcg_rule_counterparty(
    *,
    approval_row: Mapping[str, Any] | RowMapping,
    invoice_row: Mapping[str, Any] | RowMapping | None,
) -> str | None:
    """构造 rule topic 的精确匹配 identity。

    AI 编辑注释：这里故意不使用发票号，因为发票号通常一次性出现，写进 identity 会让
    memory 无法在未来相似凭证中复用；优先使用供应商和 OCR 行项描述来表达“相似凭证”。
    """

    supplier_name = _nullable_str(invoice_row.get("supplier_name")) if invoice_row else None
    counterparty_name = supplier_name or _nullable_str(approval_row.get("counterparty_name"))
    if not normalize_text(counterparty_name):
        return None
    ticket_type = _nullable_str(approval_row.get("ticket_type")) or "approval"
    descriptor = _voucher_descriptor(invoice_row)
    parts = [ticket_type, counterparty_name]
    if descriptor and normalize_text(descriptor) != normalize_text(counterparty_name):
        parts.append(descriptor)
    return " / ".join(parts)


def _assert_voucher_pcg_rule_line(line: ManualReconciliationAllocationLineContract) -> None:
    if not line.allocated_pcg_code:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="apply_pcg_to_future requires allocated_pcg_code",
        )
    if not _is_voucher_level_line(line):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="apply_pcg_to_future is only supported for voucher-level PCG allocation",
        )


def _resolve_invoice_row_for_line(
    *,
    line: ManualReconciliationAllocationLineContract,
    invoice_rows: Sequence[Mapping[str, Any] | RowMapping],
) -> Mapping[str, Any] | RowMapping | None:
    for row in invoice_rows:
        if line.invoice_id and str(row["id"]) == line.invoice_id:
            return row
        if line.source_line_id and str(row["id"]) == line.source_line_id:
            return row
        if line.source_file_id and str(row["source_file_id"]) == line.source_file_id:
            return row
    return None


def _voucher_descriptor(invoice_row: Mapping[str, Any] | RowMapping | None) -> str | None:
    if invoice_row is None:
        return None
    line_item_labels = _line_item_labels(invoice_row.get("line_items_json"))
    if line_item_labels:
        return " / ".join(line_item_labels[:2])[:180]
    return _nullable_str(invoice_row.get("suggested_category_id"))


def _line_item_labels(value: object) -> list[str]:
    if isinstance(value, list):
        return [
            label
            for item in value
            if isinstance(item, Mapping)
            if (label := _line_item_label(item)) is not None
        ]
    if isinstance(value, Mapping):
        nested_items = value.get("items")
        if isinstance(nested_items, list):
            return _line_item_labels(nested_items)
        label = _line_item_label(value)
        return [label] if label else []
    return []


def _line_item_label(item: Mapping[str, Any]) -> str | None:
    for key in ("description", "label", "name", "item_name", "product_name", "service_name"):
        label = _nullable_str(item.get(key))
        if normalize_text(label):
            return label
    return None


def _company_industry_type(company_id: str) -> str:
    company_profile = get_company_profile(company_id)
    return str(company_profile["industry_type"]) if company_profile else "generic"


def _is_voucher_level_line(line: ManualReconciliationAllocationLineContract) -> bool:
    return bool(
        line.invoice_id
        or line.source_file_id
        or (line.source_line_id and line.source_line_id != line.approval_ticket_id)
    )


def _nullable_str(value: object) -> str | None:
    if value in (None, ""):
        return None
    return str(value)
