"""凭证级对账分摊计算。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.engine import RowMapping


@dataclass(frozen=True)
class VoucherAllocationLine:
    """审批单下可写入 allocation 的凭证级分摊行。"""

    approval_ticket_id: str
    source_line_id: str
    invoice_id: str | None
    source_file_id: str | None
    allocated_amount_minor: int
    currency: str
    allocated_pcg_code: str | None
    allocation_basis: str
    label: str | None
    ocr_amount_minor: int | None


def build_voucher_allocation_lines(
    *,
    approval_row: Mapping[str, Any] | RowMapping,
    invoice_rows: Sequence[Mapping[str, Any] | RowMapping],
) -> list[VoucherAllocationLine]:
    """按 OCR 凭证金额与审批总额生成凭证级分摊行。

    AI 编辑注释：OCR 金额在这里是分摊参考，不是最终付款真相。
    多凭证 OCR 合计与审批金额不一致时，先用 OCR 金额做权重按比例切到审批总额；
    后续人工仍可以逐凭证覆盖金额和 PCG。
    """

    approval_id = str(approval_row["id"])
    approval_amount_minor = abs(int(approval_row["amount_minor"]))
    approval_currency = str(approval_row.get("currency") or "EUR")
    if not invoice_rows:
        return [
            VoucherAllocationLine(
                approval_ticket_id=approval_id,
                source_line_id=approval_id,
                invoice_id=None,
                source_file_id=None,
                allocated_amount_minor=approval_amount_minor,
                currency=approval_currency,
                allocated_pcg_code=None,
                allocation_basis="approval_amount",
                label=_approval_label(approval_row),
                ocr_amount_minor=None,
            )
        ]

    weights = [max(_int_or_zero(row.get("invoice_amount_minor")), 0) for row in invoice_rows]
    if len(invoice_rows) == 1:
        amounts = [approval_amount_minor]
        basis = "single_voucher_approval_amount"
    elif sum(weights) > 0:
        amounts = _split_amount_by_weights(total_amount=approval_amount_minor, weights=weights)
        basis = (
            "ocr_invoice_amount"
            if sum(weights) == approval_amount_minor
            else "proportional_ocr_invoice_amount"
        )
    else:
        amounts = _split_amount_equally(
            total_amount=approval_amount_minor,
            line_count=len(invoice_rows),
        )
        basis = "equal_split_missing_ocr_amount"

    lines: list[VoucherAllocationLine] = []
    for index, invoice_row in enumerate(invoice_rows):
        invoice_id = str(invoice_row["id"])
        currency = str(invoice_row.get("currency") or approval_currency)
        lines.append(
            VoucherAllocationLine(
                approval_ticket_id=approval_id,
                source_line_id=invoice_id,
                invoice_id=invoice_id,
                source_file_id=_nullable_str(invoice_row.get("source_file_id")),
                allocated_amount_minor=amounts[index],
                currency=currency,
                allocated_pcg_code=_nullable_str(invoice_row.get("suggested_pcg_code")),
                allocation_basis=basis,
                label=_invoice_label(invoice_row),
                ocr_amount_minor=_int_or_none(invoice_row.get("invoice_amount_minor")),
            )
        )
    return lines


def voucher_line_to_contract_payload(line: VoucherAllocationLine) -> dict[str, object]:
    return {
        "source_line_id": line.source_line_id,
        "invoice_id": line.invoice_id,
        "source_file_id": line.source_file_id,
        "label": line.label,
        "amount_minor": line.allocated_amount_minor,
        "currency": line.currency,
        "suggested_pcg_code": line.allocated_pcg_code,
    }


def _split_amount_by_weights(*, total_amount: int, weights: Sequence[int]) -> list[int]:
    total_weight = sum(weights)
    base_amounts = [(total_amount * weight) // total_weight for weight in weights]
    remainders = [(total_amount * weight) % total_weight for weight in weights]
    residual = total_amount - sum(base_amounts)
    for index in sorted(range(len(weights)), key=lambda item: (-remainders[item], item))[:residual]:
        base_amounts[index] += 1
    return base_amounts


def _split_amount_equally(*, total_amount: int, line_count: int) -> list[int]:
    base_amount = total_amount // line_count
    amounts = [base_amount for _ in range(line_count)]
    for index in range(total_amount - sum(amounts)):
        amounts[index] += 1
    return amounts


def _invoice_label(row: Mapping[str, Any] | RowMapping) -> str:
    invoice_number = _nullable_str(row.get("invoice_number"))
    supplier_name = _nullable_str(row.get("supplier_name"))
    if invoice_number and supplier_name:
        return f"{supplier_name} / {invoice_number}"
    return invoice_number or supplier_name or str(row["id"])


def _approval_label(row: Mapping[str, Any] | RowMapping) -> str:
    return (
        _nullable_str(row.get("external_reference"))
        or _nullable_str(row.get("source_doc_id"))
        or str(row["id"])
    )


def _int_or_zero(value: object) -> int:
    return _int_or_none(value) or 0


def _int_or_none(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _nullable_str(value: object) -> str | None:
    if value in (None, ""):
        return None
    return str(value)
