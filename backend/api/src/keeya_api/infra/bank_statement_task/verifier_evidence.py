from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


def build_bank_statement_verifier_runtime_context(
    *,
    company_id: str,
    job_id: str,
    source_file_id: str,
    source_channel: str,
    candidate_rows: Sequence[Mapping[str, object]],
    formal_result_target: str,
    downstream_intent: Sequence[str],
    actor_id: str | None = None,
) -> dict[str, object]:
    # 中文注释：同步 verifier gate 只需要低敏业务轮廓来判断“能否继续写入”。
    # 这里故意不携带 description、counterparty、reference、文件正文或 base64，
    # 避免 verifier provider 的日志/请求成为银行流水明细的第二事实源。
    period_start, period_end = _period(candidate_rows)
    total_debit, total_credit = _totals(candidate_rows)
    context: dict[str, object] = {
        "company_id": company_id,
        "job_id": job_id,
        "source_file_id": source_file_id,
        "source_channel": source_channel,
        "business_ref_type": "bank_statement",
        "business_ref_id": source_file_id,
        "candidate_row_count": len(candidate_rows),
        "total_debit": _decimal_text(total_debit),
        "total_credit": _decimal_text(total_credit),
        "formal_result_target": formal_result_target,
        "downstream_intent": [str(item) for item in downstream_intent],
    }
    if actor_id is not None:
        context["actor_id"] = actor_id
    if period_start is not None:
        context["period_start"] = period_start
    if period_end is not None:
        context["period_end"] = period_end
    return context


def _period(rows: Sequence[Mapping[str, object]]) -> tuple[str | None, str | None]:
    dates = sorted(date_value for row in rows if (date_value := _row_date(row)) is not None)
    if not dates:
        return None, None
    return dates[0], dates[-1]


def _totals(rows: Sequence[Mapping[str, object]]) -> tuple[Decimal, Decimal]:
    debit = Decimal("0")
    credit = Decimal("0")
    for row in rows:
        amount = _row_amount(row)
        if amount is None:
            continue
        if amount < 0:
            debit += abs(amount)
        elif amount > 0:
            credit += amount
    return debit, credit


def _row_date(row: Mapping[str, object]) -> str | None:
    raw_value = row.get("booked_at") or row.get("transaction_date")
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value.date().isoformat()
    if isinstance(raw_value, date):
        return raw_value.isoformat()
    text = str(raw_value).strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    return text or None


def _row_amount(row: Mapping[str, object]) -> Decimal | None:
    if row.get("amount_minor") is not None:
        try:
            return Decimal(str(row["amount_minor"])) / Decimal("100")
        except (InvalidOperation, ValueError):
            return None
    raw_amount = row.get("amount")
    if raw_amount is None:
        return None
    try:
        return Decimal(str(raw_amount))
    except (InvalidOperation, ValueError):
        return None


def _decimal_text(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")
