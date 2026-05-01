from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Protocol


class RateProvider(Protocol):
    def eur_rate_for(self, *, currency: str, transaction_date: date) -> Decimal | None:
        """Return the EUR rate for one source currency on the transaction date."""


FALLBACK_EUR_RATES: Mapping[str, Decimal] = {
    "SGD": Decimal("0.69"),
    "USD": Decimal("0.92"),
    "GBP": Decimal("1.17"),
    "CHF": Decimal("1.05"),
}

_CENT = Decimal("0.01")


class ExternalRateProvider:
    def __init__(self, *, timeout_seconds: float = 2.0) -> None:
        self.timeout_seconds = timeout_seconds

    def eur_rate_for(self, *, currency: str, transaction_date: date) -> Decimal | None:
        # 默认 provider 只使用标准库访问免认证汇率端点，且所有网络、
        # HTTP、JSON 或字段异常都会关闭为 `None`，由 normalizer 的 fallback 逻辑
        # 接管。这里不能把外部 API 可用性当作任务成功前提，也不能引入新三方依赖。
        source_currency = currency.upper()
        if source_currency == "EUR":
            return Decimal("1")
        encoded_currency = urllib.parse.quote(source_currency)
        url = (
            f"https://api.frankfurter.dev/v2/rate/{encoded_currency}/EUR"
            f"?date={transaction_date.isoformat()}"
        )
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                if response.status < 200 or response.status >= 300:
                    return None
                payload = json.loads(response.read().decode("utf-8"))
        except (
            OSError,
            TimeoutError,
            ValueError,
            urllib.error.URLError,
            urllib.error.HTTPError,
        ):
            return None

        if not isinstance(payload, Mapping):
            return None
        base = _string_value(payload.get("base"))
        quote = _string_value(payload.get("quote"))
        if base is None or base.upper() != source_currency:
            return None
        if quote is None or quote.upper() != "EUR":
            return None
        return _decimal_value(payload.get("rate"))


def normalize_bank_statement_rows(
    *,
    raw_rows: Sequence[Mapping[str, object]],
    normalized_rows: Sequence[Mapping[str, object]],
    rate_provider: RateProvider | None = None,
) -> list[dict[str, object]]:
    provider = rate_provider or ExternalRateProvider()
    raw_rows_by_index = _raw_rows_by_index(raw_rows)
    normalized: list[dict[str, object]] = []

    for position, normalized_row in enumerate(normalized_rows):
        output_row = _copy_mapping(normalized_row)
        normalized_value = _normalized_value(output_row)
        raw_row = _matching_raw_row(
            raw_rows=raw_rows,
            raw_rows_by_index=raw_rows_by_index,
            normalized_row=normalized_row,
            position=position,
        )
        raw_value = _raw_value(raw_row)
        source_amount = _source_amount(normalized_value=normalized_value, raw_value=raw_value)
        source_currency = _source_currency(normalized_value=normalized_value, raw_value=raw_value)

        if source_amount is None:
            normalized.append(output_row)
            continue

        if source_currency == "EUR":
            # EUR 已是记账本位币，只允许应用支付网关 fee 口径修正，
            # 不额外写 original_currency/original_amount_minor，避免把本位币交易
            # 伪装成“外币折算”并污染后续 duplicate fingerprint。
            normalized_value["amount"] = _format_decimal_amount(source_amount)
            normalized_value["currency"] = "EUR"
            normalized.append(output_row)
            continue

        transaction_date = _transaction_date(normalized_value=normalized_value, raw_value=raw_value)
        rate, rate_source = _rate_for(
            provider=provider,
            currency=source_currency,
            transaction_date=transaction_date,
        )
        original_amount_minor = _amount_minor(source_amount)
        normalized_value["original_currency"] = source_currency
        normalized_value["original_amount_minor"] = original_amount_minor
        normalized_value["original_currency_amount"] = (
            f"{source_currency} {_format_decimal_amount(source_amount)}"
        )

        if rate is None:
            # 未知币种在 provider 与本地 fallback 都不可用时不能写成 EUR
            # 或 1:1 金额。这里保留原币审计信息、清空 amount，并写入显式错误，
            # 让 processing/persistence 后续按 has_amount=false 跳过正式入库。
            normalized_value["amount"] = None
            normalized_value["currency"] = source_currency
            normalized_value["normalization_error"] = "exchange_rate_unavailable"
            _append_note(
                output_row,
                normalized_value,
                "normalization_error=exchange_rate_unavailable",
            )
            normalized.append(output_row)
            continue

        normalized_value["amount"] = _format_decimal_amount(source_amount * rate)
        normalized_value["currency"] = "EUR"
        if rate_source == "fallback":
            _append_note(output_row, normalized_value, "rate_source=fallback")
        normalized.append(output_row)

    return normalized


def _copy_mapping(row: Mapping[str, object]) -> dict[str, object]:
    return {str(key): deepcopy(value) for key, value in row.items()}


def _normalized_value(row: dict[str, object]) -> dict[str, object]:
    value = row.get("normalized_value")
    if isinstance(value, Mapping):
        copied = {str(key): deepcopy(field_value) for key, field_value in value.items()}
        row["normalized_value"] = copied
        return copied
    return row


def _raw_rows_by_index(raw_rows: Sequence[Mapping[str, object]]) -> dict[int, Mapping[str, object]]:
    by_index: dict[int, Mapping[str, object]] = {}
    for raw_row in raw_rows:
        row_index = _int_or_none(raw_row.get("row_index"))
        if row_index is not None:
            by_index[row_index] = raw_row
    return by_index


def _matching_raw_row(
    *,
    raw_rows: Sequence[Mapping[str, object]],
    raw_rows_by_index: Mapping[int, Mapping[str, object]],
    normalized_row: Mapping[str, object],
    position: int,
) -> Mapping[str, object] | None:
    row_index = _int_or_none(normalized_row.get("row_index"))
    if row_index is not None and row_index in raw_rows_by_index:
        return raw_rows_by_index[row_index]
    if position < len(raw_rows):
        return raw_rows[position]
    return None


def _raw_value(raw_row: Mapping[str, object] | None) -> Mapping[str, object]:
    if raw_row is None:
        return {}
    raw_value = raw_row.get("raw_value")
    if isinstance(raw_value, Mapping):
        return raw_value
    return raw_row


def _source_amount(
    *,
    normalized_value: Mapping[str, object],
    raw_value: Mapping[str, object],
) -> Decimal | None:
    raw_amount = _lookup_case_insensitive(raw_value, "Amount")
    raw_fee = _lookup_case_insensitive(raw_value, "Fee")
    amount = _decimal_value(raw_amount)
    fee = _decimal_value(raw_fee)
    if amount is not None and fee is not None:
        return amount - fee
    return _decimal_value(normalized_value.get("amount"))


def _source_currency(
    *,
    normalized_value: Mapping[str, object],
    raw_value: Mapping[str, object],
) -> str:
    raw_currency = _string_value(
        _first_present(
            _lookup_case_insensitive(raw_value, "Currency"),
            _lookup_case_insensitive(raw_value, "currency"),
        )
    )
    normalized_currency = _string_value(normalized_value.get("currency")) or "EUR"
    if raw_currency is not None and raw_currency.upper() != "EUR":
        return raw_currency.upper()
    return normalized_currency.upper()


def _transaction_date(
    *,
    normalized_value: Mapping[str, object],
    raw_value: Mapping[str, object],
) -> date:
    raw_date = _first_present(
        normalized_value.get("transaction_date"),
        normalized_value.get("booked_at"),
        normalized_value.get("date"),
        _lookup_case_insensitive(raw_value, "Date"),
        _lookup_case_insensitive(raw_value, "Created"),
    )
    if isinstance(raw_date, datetime):
        return raw_date.date()
    if isinstance(raw_date, date):
        return raw_date
    if isinstance(raw_date, str) and raw_date.strip() != "":
        try:
            return datetime.fromisoformat(raw_date.strip()).date()
        except ValueError:
            pass
    return date.today()


def _rate_for(
    *,
    provider: RateProvider,
    currency: str,
    transaction_date: date,
) -> tuple[Decimal | None, str | None]:
    try:
        provider_rate = provider.eur_rate_for(currency=currency, transaction_date=transaction_date)
    except Exception:
        provider_rate = None
    if provider_rate is not None:
        return provider_rate, "provider"
    fallback_rate = FALLBACK_EUR_RATES.get(currency)
    if fallback_rate is not None:
        return fallback_rate, "fallback"
    return None, None


def _append_note(
    output_row: dict[str, object],
    normalized_value: dict[str, object],
    note: str,
) -> None:
    row_notes = _notes(output_row.get("parsing_notes"))
    value_notes = _notes(normalized_value.get("parsing_notes"))
    for target in (row_notes, value_notes):
        if note not in target:
            target.append(note)
    output_row["parsing_notes"] = row_notes
    normalized_value["parsing_notes"] = value_notes


def _notes(raw_notes: object) -> list[str]:
    if isinstance(raw_notes, str) and raw_notes != "":
        return [raw_notes]
    if isinstance(raw_notes, Sequence) and not isinstance(raw_notes, str):
        return [str(note) for note in raw_notes if str(note) != ""]
    return []


def _amount_minor(amount: Decimal) -> int:
    return int((amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _format_decimal_amount(amount: Decimal) -> str:
    return str(amount.quantize(_CENT, rounding=ROUND_HALF_UP))


def _decimal_value(raw_value: object) -> Decimal | None:
    if raw_value is None:
        return None
    try:
        return Decimal(str(raw_value).strip())
    except (InvalidOperation, ValueError):
        return None


def _lookup_case_insensitive(row: Mapping[str, object], key: str) -> object:
    expected = key.casefold()
    for raw_key, value in row.items():
        if str(raw_key).casefold() == expected:
            return value
    return None


def _string_value(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    return value if value != "" else None


def _int_or_none(raw_value: object) -> int | None:
    try:
        return int(str(raw_value))
    except (TypeError, ValueError):
        return None


def _first_present(*values: object) -> object:
    for value in values:
        if value is not None:
            return value
    return None
