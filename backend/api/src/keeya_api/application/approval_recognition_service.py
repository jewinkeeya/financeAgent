"""审批通过后 recognition 凭证行构造。

本模块只负责把已审批单据和 confirmed voucher 转成 recognition 可消费的
稳定行数据；真正写 `accounting_events` 仍由 `accounting_event_service`
统一完成，避免在多个入口拼出不同幂等键或 payload。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

from sqlalchemy.engine import RowMapping

from keeya_api.application.reconciliation_voucher_allocation_service import (
    build_voucher_allocation_lines,
)


@dataclass(frozen=True)
class ApprovalRecognitionLine:
    """审批 recognition 的凭证级稳定输入行。"""

    source_line_id: str
    invoice_id: str | None
    source_file_id: str | None
    amount_minor: int
    currency: str
    pcg_code: str | None
    allocation_basis: str
    ocr_amount_minor: int | None


def build_approval_recognition_lines(
    *,
    approval_row: Mapping[str, Any] | RowMapping,
    invoice_rows: Sequence[Mapping[str, Any] | RowMapping],
) -> list[ApprovalRecognitionLine]:
    """按 confirmed voucher 与审批金额生成 recognition 行。

    AI 编辑注释：
    这里复用凭证级自动分摊规则：OCR 金额只作为多凭证比例参考，最终
    recognition 金额仍以 approved approval amount 为上限。这样能处理
    “OCR 合计金额与报销总额不一致”的场景，同时不会把未确认 OCR 当总账真相。
    """

    return [
        ApprovalRecognitionLine(
            source_line_id=line.source_line_id,
            invoice_id=line.invoice_id,
            source_file_id=line.source_file_id,
            amount_minor=line.allocated_amount_minor,
            currency=line.currency,
            pcg_code=line.allocated_pcg_code,
            allocation_basis=line.allocation_basis,
            ocr_amount_minor=line.ocr_amount_minor,
        )
        for line in build_voucher_allocation_lines(
            approval_row=approval_row,
            invoice_rows=invoice_rows,
        )
        if line.allocated_amount_minor > 0
    ]


def resolve_recognition_amount_minor(
    *,
    approval_row: Mapping[str, Any] | RowMapping,
    invoice_rows: Sequence[Mapping[str, Any] | RowMapping],
    source_line_id: str,
    fallback_allocation_rows: Sequence[Mapping[str, Any] | RowMapping],
) -> int:
    """解析凭证级 recognition 原始确认金额。

    AI 编辑注释：
    allocation 的 `allocated_amount_minor` 表达本次清账/分摊金额，不能直接等同
    recognition 原始确认金额。优先复用审批凭证拆分结果；只有人工行找不到对应
    confirmed voucher 时，才退回同一 source_line 已确认 allocation 的合计。
    """

    for line in build_approval_recognition_lines(
        approval_row=approval_row,
        invoice_rows=invoice_rows,
    ):
        if line.source_line_id == source_line_id:
            return line.amount_minor
    return sum(abs(int(row["allocated_amount_minor"])) for row in fallback_allocation_rows)


def resolve_approval_source_version(approval_row: Mapping[str, Any] | RowMapping) -> int:
    """解析审批版本；缺省为 1，避免把银行流水分类版本误作审批版本。"""

    for field_name in ("ticket_version", "version_no"):
        value = approval_row.get(field_name)
        if value not in (None, ""):
            return max(int(value), 1)
    return 1


def resolve_approval_accounting_date(
    approval_row: Mapping[str, Any] | RowMapping,
) -> datetime:
    """选择 recognition 会计日期。

    AI 编辑注释：
    当前 approval 表没有独立 approved_at 字段，因此按 expected_date -> due_date
    -> updated_at -> created_at 回退。这里不使用银行流水日期，因为本函数服务于
    “审批通过但尚未清账”的 recognition 阶段。
    """

    for field_name in ("expected_date", "due_date", "updated_at", "created_at"):
        value = approval_row.get(field_name)
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.now(UTC)


def build_approval_evidence_version(
    *,
    approval_row: Mapping[str, Any] | RowMapping,
    lines: Sequence[ApprovalRecognitionLine],
) -> str:
    """生成 recognition 幂等键使用的 evidence hash。"""

    approval_version = resolve_approval_source_version(approval_row)
    digest = sha256()
    digest.update(str(approval_row["id"]).encode("utf-8"))
    digest.update(f":v{approval_version}".encode())
    for line in sorted(lines, key=lambda item: item.source_line_id):
        # AI 编辑注释：evidence hash 覆盖 source line、金额、币种和 PCG。
        # 未 posted 时这些确认值变化会生成新的幂等键；已 posted 后由上层
        # reversal/adjustment 策略处理，不允许静默覆盖原始总账凭证。
        digest.update(
            "|".join(
                (
                    line.source_line_id,
                    line.invoice_id or "",
                    line.source_file_id or "",
                    str(line.amount_minor),
                    line.currency,
                    line.pcg_code or "",
                )
            ).encode("utf-8")
        )
    return digest.hexdigest()[:16]
