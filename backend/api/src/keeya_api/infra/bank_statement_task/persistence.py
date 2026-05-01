from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from sqlalchemy import (
    select,
    update,
)
from sqlalchemy.engine import Connection, RowMapping

from keeya_domain.shared import SourceChannel
from migrations.schema import (
    transactions,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .storage import (
    _load_record_row,
)
from .tables import (
    bank_statement_parse_records,
)
from .value_helpers import (
    _json_mapping,
    _mapping_value,
    _optional_string,
)


def _upsert_submission_record(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    bank_account_id: str,
    source_channel: SourceChannel,
    initiator_id: str,
    job_id: str,
    source_file_snapshot: Mapping[str, object] | None,
    now: datetime,
) -> None:
    existing = _load_record_row(connection, company_id=company_id, source_file_id=source_file_id)
    existing_source_file_json = (
        _mapping_value(existing["source_file_json"])
        if existing is not None
        else {}
    )
    source_file_json = {
        **existing_source_file_json,
        "source_file_id": source_file_id,
        "bank_account_id": bank_account_id,
        "source_channel": source_channel.value,
        "initiator_id": initiator_id,
    }
    if source_file_snapshot is not None:
        source_file_json.update(
            {str(key): value for key, value in source_file_snapshot.items()}
        )
    checker_json = _mapping_value(existing["checker_json"]) if existing is not None else {}
    prompt_runtime_json = (
        _mapping_value(existing["prompt_runtime_json"])
        if existing is not None
        else {}
    )
    prompt_runtime_json["bound_bank_account_id"] = bank_account_id

    values = {
        "company_id": company_id,
        "source_file_id": source_file_id,
        "job_id": job_id,
        "source_file_json": source_file_json,
        "raw_rows_json": existing["raw_rows_json"] if existing is not None else None,
        "normalized_rows_json": existing["normalized_rows_json"] if existing is not None else None,
        "checker_json": checker_json or None,
        "prompt_runtime_json": prompt_runtime_json,
        "updated_at": now,
    }
    if existing is not None:
        connection.execute(
            update(bank_statement_parse_records)
            .where(bank_statement_parse_records.c.id == existing["id"])
            .values(**values)
        )
        return

    connection.execute(
        bank_statement_parse_records.insert().values(
            id=str(uuid4()),
            created_at=now,
            **values,
        )
    )


def _update_record_payloads(
    connection: Connection,
    *,
    record_row: RowMapping | dict[str, Any],
    source_file_snapshot: Mapping[str, object] | None,
    raw_rows: Sequence[Mapping[str, object]],
    candidate_rows: Sequence[Mapping[str, object]],
    checker_payload: Mapping[str, object],
    prompt_runtime_payload: Mapping[str, object] | None,
    bank_account_id: str,
    source_channel: SourceChannel,
    initiator_id: str,
    now: datetime,
) -> None:
    source_file_json = _mapping_value(record_row["source_file_json"])
    if source_file_snapshot is not None:
        source_file_json.update({str(key): value for key, value in source_file_snapshot.items()})
    source_file_json["source_file_id"] = str(record_row["source_file_id"])
    source_file_json["bank_account_id"] = bank_account_id
    source_file_json["source_channel"] = source_channel.value
    source_file_json["initiator_id"] = initiator_id

    connection.execute(
        update(bank_statement_parse_records)
        .where(bank_statement_parse_records.c.id == record_row["id"])
        .values(
            source_file_json=source_file_json,
            raw_rows_json=[_json_mapping(row) for row in raw_rows],
            normalized_rows_json=[_json_mapping(row) for row in candidate_rows],
            checker_json=_json_mapping(checker_payload),
            prompt_runtime_json=_json_mapping(prompt_runtime_payload),
            updated_at=now,
        )
    )


def _write_formal_result(
    connection: Connection,
    *,
    record_row: RowMapping | dict[str, Any],
    formal_result: Mapping[str, object],
    now: datetime,
) -> None:
    latest_record = connection.execute(
        select(bank_statement_parse_records).where(
            bank_statement_parse_records.c.id == record_row["id"]
        )
    ).mappings().one()
    checker_payload = _mapping_value(latest_record["checker_json"])
    checker_payload["formal_result"] = dict(formal_result)
    connection.execute(
        update(bank_statement_parse_records)
        .where(bank_statement_parse_records.c.id == record_row["id"])
        .values(
            checker_json=checker_payload,
            updated_at=now,
        )
    )


def _persist_transactions(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    bank_account_id: str,
    candidate_rows: Sequence[Mapping[str, object]],
    now: datetime,
) -> list[str]:
    transaction_ids: list[str] = []
    for row in candidate_rows:
        # 普通 WARN 现在允许“可持久化部分先落库、缺失部分保留 WARN 提示”，
        # 因此这里不能因为单行缺日期/缺金额就把整批任务打成失败。
        # 只有满足最小落库字段的行才会生成 transaction，剩余问题继续由 checker WARN 暴露。
        if not bool(row.get("has_booked_at")) or not bool(row.get("has_amount")):
            continue
        transaction_id = _stable_transaction_id(
            company_id=company_id,
            source_file_id=source_file_id,
            bank_account_id=bank_account_id,
            row_fingerprint=str(row["row_fingerprint"]),
            occurrence_index=_int_value(row.get("occurrence_index")),
        )
        transaction_ids.append(transaction_id)
        existing = connection.execute(
            select(transactions.c.id).where(transactions.c.id == transaction_id)
        ).scalar_one_or_none()
        if existing is not None:
            continue

        original_currency, original_amount_minor = _original_amount_fields(row)
        connection.execute(
            transactions.insert().values(
                id=transaction_id,
                company_id=company_id,
                bank_account_id=bank_account_id,
                source_file_id=source_file_id,
                booked_at=_booked_at(row),
                amount_minor=_int_value(row.get("amount_minor")),
                currency=str(row["currency"]),
                counterparty_name=_optional_string(row.get("counterparty_name")),
                description=_optional_string(row.get("description")),
                bank_reference=_optional_string(row.get("bank_reference")),
                reconciliation_status="pending",
                original_currency=original_currency,
                original_amount_minor=original_amount_minor,
                created_at=now,
                updated_at=now,
            )
        )
    return transaction_ids


def _prepare_candidate_rows(
    normalized_rows: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    prepared_rows: list[dict[str, object]] = []
    occurrence_counter: dict[str, int] = {}
    for raw_row in normalized_rows:
        candidate = _candidate_row(raw_row)
        row_fingerprint = _row_fingerprint(candidate)
        occurrence_index = occurrence_counter.get(row_fingerprint, 0)
        occurrence_counter[row_fingerprint] = occurrence_index + 1
        candidate["row_fingerprint"] = row_fingerprint
        candidate["occurrence_index"] = occurrence_index
        prepared_rows.append(candidate)
    return prepared_rows


def _candidate_row(raw_row: Mapping[str, object]) -> dict[str, object]:
    normalized_value = raw_row.get("normalized_value")
    row = normalized_value if isinstance(normalized_value, Mapping) else raw_row
    booked_at = _booked_at_value(row)
    raw_amount = row.get("amount")
    amount_minor = _amount_minor(raw_amount)
    currency = _normalized_currency(row)
    description = _optional_string(
        row.get("description") or row.get("label")
    )
    counterparty_name = _optional_string(
        row.get("counterparty") or row.get("counterparty_name")
    )
    bank_reference = _optional_string(
        row.get("reference") or row.get("bank_reference")
    )
    original_currency, original_amount_minor = _original_amount_fields(row)
    return {
        "booked_at": booked_at,
        "amount_minor": amount_minor,
        "currency": currency,
        "counterparty_name": counterparty_name,
        "description": description,
        "bank_reference": bank_reference,
        "original_currency": original_currency,
        "original_amount_minor": original_amount_minor,
        "has_booked_at": booked_at is not None,
        "has_amount": raw_amount is not None,
    }


def _booked_at(row: Mapping[str, object]) -> datetime:
    raw_value = _raw_booked_at(row)
    if raw_value is None:
        raise ValueError("candidate row is missing booked_at/transaction_date")
    if isinstance(raw_value, datetime):
        value = raw_value
    else:
        value = datetime.fromisoformat(str(raw_value))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _booked_at_value(row: Mapping[str, object]) -> str | None:
    raw_value = _raw_booked_at(row)
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        value = raw_value
    else:
        value = datetime.fromisoformat(str(raw_value))
    if value.tzinfo is None:
        return value.date().isoformat()
    return value.astimezone(UTC).date().isoformat()


def _raw_booked_at(row: Mapping[str, object]) -> object:
    return (
        row.get("booked_at")
        or row.get("transaction_date")
        or row.get("date")
        or row.get("value_date")
    )


def _amount_minor(raw_amount: object) -> int:
    if isinstance(raw_amount, int):
        return raw_amount
    try:
        decimal_amount = Decimal(str(raw_amount))
    except (InvalidOperation, ValueError):
        return 0
    return int((decimal_amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _int_value(raw_value: object, *, default: int = 0) -> int:
    # 这里把来自 JSON candidate row 的 `object` 值统一收口成 int，避免
    # store 层一边依赖上游“通常会给数字”的隐含约定，一边在类型检查时失去保障。
    # 对 task store 来说，缺失或脏值都应该退回到显式默认值，而不是把 `object`
    # 直接塞进 `int()` 让静态类型和运行时行为同时变得不可控。
    if isinstance(raw_value, int):
        return raw_value
    if raw_value is None:
        return default
    try:
        return int(str(raw_value))
    except (TypeError, ValueError):
        return default


def _normalized_currency(row: Mapping[str, object]) -> str:
    raw_value = row.get("currency")
    if raw_value is None:
        return "EUR"
    return str(raw_value).upper()


def _original_amount_fields(row: Mapping[str, object]) -> tuple[str | None, int | None]:
    explicit_currency = _optional_string(row.get("original_currency"))
    explicit_amount = row.get("original_amount_minor")
    if explicit_currency is not None and explicit_amount is not None:
        return explicit_currency, _int_value(explicit_amount)

    raw_original_amount = row.get("original_currency_amount")
    if isinstance(raw_original_amount, str):
        parts = raw_original_amount.strip().split()
        if len(parts) == 2:
            try:
                return parts[0].upper(), _amount_minor(parts[1])
            except (InvalidOperation, ValueError):
                return None, None
    return None, None


def _candidate_snapshot_hash(candidate_rows: Sequence[Mapping[str, object]]) -> str | None:
    # 即使候选流水为空，requires_user_action 也仍然需要稳定的 object_version，
    # 否则 `mark_invalid` 这类“空候选但有动作卡”的场景无法通过 action-token 校验。
    # 这里统一对当前候选快照做哈希，空列表也返回固定摘要，而不是回退成 `None`。
    payload = json.dumps(
        [dict(row) for row in candidate_rows],
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _row_fingerprint(candidate_row: Mapping[str, object]) -> str:
    payload = json.dumps(
        {
            "booked_at": candidate_row.get("booked_at"),
            "amount_minor": candidate_row.get("amount_minor"),
            "currency": candidate_row.get("currency"),
            "counterparty_name": candidate_row.get("counterparty_name"),
            "description": candidate_row.get("description"),
            "bank_reference": candidate_row.get("bank_reference"),
            "original_currency": candidate_row.get("original_currency"),
            "original_amount_minor": candidate_row.get("original_amount_minor"),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stable_transaction_id(
    *,
    company_id: str,
    source_file_id: str,
    bank_account_id: str,
    row_fingerprint: str,
    occurrence_index: int,
) -> str:
    raw = (
        f"{company_id}|{source_file_id}|{bank_account_id}|"
        f"{row_fingerprint}|{occurrence_index}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
