from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

from keeya_skills.ingestion.currency_normalizer import (
    ExternalRateProvider,
    RateProvider,
    normalize_bank_statement_rows,
)


class FakeHttpResponse:
    def __init__(self, payload: Mapping[str, object], *, status: int = 200) -> None:
        self.payload = payload
        self.status = status

    def __enter__(self) -> FakeHttpResponse:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


class FakeRateProvider:
    def __init__(self, rates: Mapping[str, Decimal] | None = None, *, fail: bool = False) -> None:
        self.rates = {currency.upper(): rate for currency, rate in (rates or {}).items()}
        self.fail = fail
        self.calls: list[tuple[str, date]] = []

    def eur_rate_for(self, *, currency: str, transaction_date: date) -> Decimal | None:
        self.calls.append((currency.upper(), transaction_date))
        if self.fail:
            raise RuntimeError("provider unavailable")
        return self.rates.get(currency.upper())


def _value(row: Mapping[str, object]) -> dict[str, object]:
    normalized_value = row.get("normalized_value")
    assert isinstance(normalized_value, dict)
    return normalized_value


def test_external_provider_uses_frankfurter_v2_historical_rate_endpoint(
    monkeypatch: Any,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_external_provider_uses_frankfurter_v2_historical_rate_endpoint
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    requested_urls: list[str] = []
    requested_timeouts: list[float] = []

    def fake_urlopen(request: Any, *, timeout: float) -> FakeHttpResponse:
        requested_urls.append(request.full_url)
        requested_timeouts.append(timeout)
        return FakeHttpResponse(
            {
                "date": "2026-03-10",
                "base": "SGD",
                "quote": "EUR",
                "rate": 0.67528,
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    rate = ExternalRateProvider(timeout_seconds=1.5).eur_rate_for(
        currency="SGD",
        transaction_date=date(2026, 3, 10),
    )

    assert requested_urls == [
        "https://api.frankfurter.dev/v2/rate/SGD/EUR?date=2026-03-10"
    ]
    assert requested_timeouts == [1.5]
    assert rate == Decimal("0.67528")


def test_external_provider_rejects_mismatched_frankfurter_quote(
    monkeypatch: Any,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_external_provider_rejects_mismatched_frankfurter_quote
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    def fake_urlopen(request: object, *, timeout: float) -> FakeHttpResponse:
        return FakeHttpResponse(
            {
                "date": "2026-03-10",
                "base": "SGD",
                "quote": "USD",
                "rate": 0.74035,
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    assert (
        ExternalRateProvider().eur_rate_for(
            currency="SGD",
            transaction_date=date(2026, 3, 10),
        )
        is None
    )


def test_external_provider_returns_none_for_frankfurter_http_failure(
    monkeypatch: Any,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_external_provider_returns_none_for_frankfurter_http_failure
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    def fake_urlopen(request: object, *, timeout: float) -> FakeHttpResponse:
        return FakeHttpResponse(
            {
                "date": "2026-03-10",
                "base": "SGD",
                "quote": "EUR",
                "rate": 0.67528,
            },
            status=503,
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    assert (
        ExternalRateProvider().eur_rate_for(
            currency="SGD",
            transaction_date=date(2026, 3, 10),
        )
        is None
    )


def test_external_provider_returns_none_when_frankfurter_rate_is_missing(
    monkeypatch: Any,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_external_provider_returns_none_when_frankfurter_rate_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    def fake_urlopen(request: object, *, timeout: float) -> FakeHttpResponse:
        return FakeHttpResponse(
            {
                "date": "2026-03-10",
                "base": "SGD",
                "quote": "EUR",
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    assert (
        ExternalRateProvider().eur_rate_for(
            currency="SGD",
            transaction_date=date(2026, 3, 10),
        )
        is None
    )


def test_non_eur_row_uses_provider_rate_and_preserves_original_amount() -> None:
    """
    测试说明：
    测试场景标识：
    test_non_eur_row_uses_provider_rate_and_preserves_original_amount
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = FakeRateProvider({"SGD": Decimal("0.70")})

    rows = normalize_bank_statement_rows(
        raw_rows=[
            {
                "row_index": 7,
                "raw_value": {"Currency": "SGD", "Amount": "150.00"},
            }
        ],
        normalized_rows=[
            {
                "row_index": 7,
                "normalized_value": {
                    "transaction_date": "2026-03-10",
                    "description": "Singapore client payment",
                    "amount": "150.00",
                    "currency": "EUR",
                },
                "row_status": "valid",
            }
        ],
        rate_provider=provider,
    )

    assert provider.calls == [("SGD", date(2026, 3, 10))]
    assert rows[0]["row_index"] == 7
    normalized = _value(rows[0])
    assert normalized["amount"] == "105.00"
    assert normalized["currency"] == "EUR"
    assert normalized["original_currency"] == "SGD"
    assert normalized["original_amount_minor"] == 15000
    assert normalized["original_currency_amount"] == "SGD 150.00"


def test_eur_row_skips_provider_and_does_not_add_original_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_eur_row_skips_provider_and_does_not_add_original_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider = FakeRateProvider({"SGD": Decimal("0.70")})

    rows = normalize_bank_statement_rows(
        raw_rows=[],
        normalized_rows=[
            {
                "transaction_date": "2026-03-10",
                "description": "Local customer",
                "amount": "42.00",
                "currency": "EUR",
            }
        ],
        rate_provider=provider,
    )

    assert provider.calls == []
    assert rows == [
        {
            "transaction_date": "2026-03-10",
            "description": "Local customer",
            "amount": "42.00",
            "currency": "EUR",
        }
    ]


def test_provider_failure_uses_fallback_and_adds_parsing_note() -> None:
    """
    测试说明：
    测试场景标识：
    test_provider_failure_uses_fallback_and_adds_parsing_note
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    rows = normalize_bank_statement_rows(
        raw_rows=[
            {
                "row_index": 0,
                "raw_value": {"Currency": "USD", "Amount": "100.00"},
            }
        ],
        normalized_rows=[
            {
                "row_index": 0,
                "normalized_value": {
                    "transaction_date": "2026-03-10",
                    "description": "US marketplace",
                    "amount": "100.00",
                    "currency": "USD",
                },
            }
        ],
        rate_provider=FakeRateProvider(fail=True),
    )

    normalized = _value(rows[0])
    assert normalized["currency"] == "EUR"
    assert normalized["original_currency"] == "USD"
    assert normalized["original_amount_minor"] == 10000
    assert "rate_source=fallback" in rows[0]["parsing_notes"]
    assert "rate_source=fallback" in normalized["parsing_notes"]


def test_unknown_currency_without_rate_does_not_fabricate_eur_amount() -> None:
    """
    测试说明：
    测试场景标识：
    test_unknown_currency_without_rate_does_not_fabricate_eur_amount
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    rows = normalize_bank_statement_rows(
        raw_rows=[
            {
                "row_index": 0,
                "raw_value": {"Currency": "XYZ", "Amount": "50.00"},
            }
        ],
        normalized_rows=[
            {
                "row_index": 0,
                "normalized_value": {
                    "transaction_date": "2026-03-10",
                    "description": "Unsupported currency",
                    "amount": "50.00",
                    "currency": "XYZ",
                },
            }
        ],
        rate_provider=FakeRateProvider(),
    )

    normalized = _value(rows[0])
    assert normalized["amount"] is None
    assert normalized["currency"] == "XYZ"
    assert normalized["original_currency"] == "XYZ"
    assert normalized["original_amount_minor"] == 5000
    assert normalized["normalization_error"] == "exchange_rate_unavailable"
    assert "normalization_error=exchange_rate_unavailable" in rows[0]["parsing_notes"]


def test_payment_gateway_fee_is_removed_before_currency_conversion() -> None:
    """
    测试说明：
    测试场景标识：
    test_payment_gateway_fee_is_removed_before_currency_conversion
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    provider: RateProvider = FakeRateProvider({"SGD": Decimal("0.70")})

    rows = normalize_bank_statement_rows(
        raw_rows=[
            {
                "row_index": 0,
                "raw_value": {
                    "Created": "2026-03-10",
                    "Description": "Stripe payout",
                    "Amount": "-100.00",
                    "Fee": "-3.00",
                    "Currency": "SGD",
                },
            }
        ],
        normalized_rows=[
            {
                "row_index": 0,
                "normalized_value": {
                    "transaction_date": "2026-03-10",
                    "description": "Stripe payout",
                    "amount": "-100.00",
                    "currency": "EUR",
                    "transaction_type": "stripe",
                },
            }
        ],
        rate_provider=provider,
    )

    normalized = _value(rows[0])
    assert normalized["amount"] == "-67.90"
    assert normalized["currency"] == "EUR"
    assert normalized["original_currency"] == "SGD"
    assert normalized["original_amount_minor"] == -9700
    assert normalized["original_currency_amount"] == "SGD -97.00"
