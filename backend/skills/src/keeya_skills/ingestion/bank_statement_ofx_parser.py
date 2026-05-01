from __future__ import annotations

import re
from datetime import datetime
from io import StringIO
from typing import Any, Literal, TypedDict, cast

from ofxparse import OfxParser  # type: ignore[import-untyped]

OFX_BLOCK_RE = re.compile(
    r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|</BANKMSGSRSV1>)",
    re.I | re.S,
)
OFX_TAG_RE = re.compile(r"<([A-Z0-9]+)>([^<\r\n]+)", re.I)


class StatementTransaction(TypedDict):
    transaction_date: str
    description: str
    amount: float
    currency: str | None
    transaction_type: str | None
    counterparty: str | None
    reference: str | None
    original_currency_amount: str | None
    source_file_id: str | None


class StatementChecker(TypedDict):
    verification_status: Literal["PASS", "FAIL"]
    reason_codes: list[str]
    failure_type: str | None
    checker_message: str


class StatementContext(TypedDict):
    source_format: Literal["ofx"]
    statement_currency: str | None
    transaction_count: int


class ParsedBankStatement(TypedDict):
    normalized_rows: list[StatementTransaction]
    transactions: list[StatementTransaction]
    checker: StatementChecker
    context: StatementContext


def parse_ofx(text: str) -> ParsedBankStatement:
    try:
        ofx = OfxParser.parse(StringIO(text.lstrip("\ufeff")))
        statement = _resolve_statement(ofx)
        statement_currency = _normalize_optional_text(getattr(statement, "currency", None))
        transactions = [
            _normalize_transaction(transaction, statement_currency)
            for transaction in getattr(statement, "transactions", [])
        ]
    except Exception:
        # 中文注释：主链入口仍固定为 parse_ofx()。部分银行导出的 OFX SGML
        # 缺少完整 account/statement wrapper，ofxparse 无法建模但 STMTTRN
        # 块仍是确定性结构；这里仅在 ofxparse 拒绝时解析明确 OFX tag，
        # 不根据自然语言或上下文猜测交易。
        statement_currency = _extract_currency(text)
        transactions = _parse_flat_sgml_transactions(text, statement_currency)

    if not transactions:
        return {
            "transactions": [],
            "normalized_rows": [],
            "checker": {
                "verification_status": "FAIL",
                "reason_codes": ["NO_TRANSACTIONS_FOUND"],
                "failure_type": "empty_statement",
                "checker_message": "OFX parsed successfully but did not contain any transactions.",
            },
            "context": {
                "source_format": "ofx",
                "statement_currency": statement_currency,
                "transaction_count": 0,
            },
        }

    return {
        "transactions": transactions,
        "normalized_rows": transactions,
        "checker": {
            "verification_status": "PASS",
            "reason_codes": [],
            "failure_type": None,
            "checker_message": "OFX parsed deterministically.",
        },
        "context": {
            "source_format": "ofx",
            "statement_currency": statement_currency,
            "transaction_count": len(transactions),
        },
    }


def _parse_flat_sgml_transactions(
    text: str,
    statement_currency: str | None,
) -> list[StatementTransaction]:
    transactions: list[StatementTransaction] = []
    for block in OFX_BLOCK_RE.findall(text):
        tags = {
            key.upper(): " ".join(value.split())
            for key, value in OFX_TAG_RE.findall(block)
            if value.strip()
        }
        transaction_date = _date_from_ofx_value(tags.get("DTPOSTED"))
        amount = _amount_from_ofx_value(tags.get("TRNAMT"))
        if transaction_date is None or amount is None:
            continue
        payee = _normalize_optional_text(tags.get("NAME"))
        memo = _normalize_optional_text(tags.get("MEMO"))
        transaction_type = _normalize_optional_text(tags.get("TRNTYPE"))
        transactions.append(
            {
                "transaction_date": transaction_date,
                "description": _build_description(payee, memo),
                "amount": amount,
                "currency": statement_currency,
                "transaction_type": (
                    transaction_type.upper() if transaction_type is not None else None
                ),
                "counterparty": payee,
                "reference": _first_non_empty(tags.get("FITID"), tags.get("CHECKNUM")),
                "original_currency_amount": None,
                "source_file_id": None,
            }
        )
    return transactions


def _extract_currency(text: str) -> str | None:
    match = re.search(r"<CURDEF>([^<\r\n]+)", text, re.I)
    if match is None:
        return None
    return _normalize_optional_text(match.group(1))


def _date_from_ofx_value(value: str | None) -> str | None:
    if value is None:
        return None
    compact = value.strip()
    if len(compact) < 8:
        return None
    try:
        return datetime.strptime(compact[:8], "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _amount_from_ofx_value(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value.strip()), 2)
    except ValueError:
        return None


def _resolve_statement(ofx: object) -> object:
    ofx_object = cast(Any, ofx)
    account = ofx_object.account
    if account is not None and account.statement is not None:
        return account.statement

    accounts = ofx_object.accounts
    if accounts:
        statement = accounts[0].statement
        if statement is not None:
            return statement

    raise ValueError("OFX payload does not contain a bank statement.")


def _normalize_transaction(transaction: object, currency: str | None) -> StatementTransaction:
    transaction_object = cast(Any, transaction)
    payee = _normalize_optional_text(transaction_object.payee)
    memo = _normalize_optional_text(transaction_object.memo)
    reference = _first_non_empty(
        _normalize_optional_text(transaction_object.id),
        _normalize_optional_text(transaction_object.checknum),
    )
    transaction_date = cast(datetime, transaction_object.date).date().isoformat()
    transaction_type = _normalize_optional_text(transaction_object.type)

    return {
        "transaction_date": transaction_date,
        "description": _build_description(payee, memo),
        "amount": round(float(transaction_object.amount), 2),
        "currency": currency,
        "transaction_type": transaction_type.upper() if transaction_type is not None else None,
        "counterparty": payee,
        "reference": reference,
        "original_currency_amount": None,
        "source_file_id": None,
    }


def _build_description(payee: str | None, memo: str | None) -> str:
    description_parts = [part for part in (payee, memo) if part]
    if not description_parts:
        return ""
    if len(description_parts) == 2 and description_parts[0] == description_parts[1]:
        return description_parts[0]
    return " | ".join(description_parts)


def _normalize_optional_text(value: object) -> str | None:
    if value is None:
        return None
    normalized = " ".join(str(value).split())
    return normalized.upper() if normalized.lower() == "eur" else normalized


def _first_non_empty(*values: str | None) -> str | None:
    for value in values:
        if value:
            return value
    return None
