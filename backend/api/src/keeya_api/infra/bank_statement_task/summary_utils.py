from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.engine import RowMapping

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    BankStatementTaskStoreError,
)
from .value_helpers import (
    _isoformat,
    _mapping_value,
)


def _normalize_resolution_payload(
    resolution_payload: Mapping[str, object] | None,
) -> dict[str, object]:
    normalized = {str(key): value for key, value in (resolution_payload or {}).items()}
    if "note" in normalized and normalized["note"] is None:
        normalized.pop("note")
    return normalized

def _build_formal_result(
    *,
    status: str,
    action_type: str | None,
    resolution_outcome: str | None,
    transaction_ids: Sequence[str],
    persisted_at: datetime | None,
    persisted_by: str | None,
    resolution_payload: Mapping[str, object] | None,
    reason_code: str | None,
    action_token: str | None,
) -> dict[str, object]:
    return {
        "status": status,
        "action_type": action_type,
        "resolution_outcome": resolution_outcome,
        "transaction_ids": [str(transaction_id) for transaction_id in transaction_ids],
        "persisted_at": _isoformat(persisted_at) if persisted_at is not None else None,
        "persisted_by": persisted_by,
        "resolution_payload": _normalize_resolution_payload(resolution_payload),
        "reason_code": reason_code,
        "action_token": action_token,
    }

def _candidate_rows_from_record(
    record_row: RowMapping | dict[str, Any] | None,
) -> list[dict[str, object]]:
    if record_row is None:
        return []
    raw_rows = record_row.get("normalized_rows_json")
    if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, str):
        return []
    rows: list[dict[str, object]] = []
    for item in raw_rows:
        if isinstance(item, Mapping):
            rows.append({str(key): value for key, value in item.items()})
    return rows


def _formal_result_from_checker(checker_payload: Mapping[str, object]) -> dict[str, object]:
    raw_value = checker_payload.get("formal_result")
    if isinstance(raw_value, Mapping):
        return {str(key): value for key, value in raw_value.items()}
    return _build_formal_result(
        status="pending",
        action_type=None,
        resolution_outcome=None,
        transaction_ids=[],
        persisted_at=None,
        persisted_by=None,
        resolution_payload=None,
        reason_code=None,
        action_token=None,
    )


def _candidate_snapshot_hash_from_record(
    record_row: RowMapping | dict[str, Any] | None,
) -> str | None:
    if record_row is None:
        return None
    checker_payload = _mapping_value(record_row["checker_json"])
    raw_value = checker_payload.get("candidate_snapshot_hash")
    return str(raw_value) if isinstance(raw_value, str) and raw_value != "" else None


def _bound_bank_account_id(record_row: RowMapping | dict[str, Any] | None) -> str | None:
    if record_row is None:
        return None
    source_file_payload = _mapping_value(record_row["source_file_json"])
    raw_value = source_file_payload.get("bank_account_id")
    if isinstance(raw_value, str) and raw_value != "":
        return raw_value
    prompt_payload = _mapping_value(record_row["prompt_runtime_json"])
    prompt_value = prompt_payload.get("bound_bank_account_id")
    return str(prompt_value) if isinstance(prompt_value, str) and prompt_value != "" else None


def _require_bound_bank_account_id(record_row: RowMapping | dict[str, Any]) -> str:
    bank_account_id = _bound_bank_account_id(record_row)
    if bank_account_id is None:
        raise BankStatementTaskStoreError(
            f"bank account binding missing for source_file_id={record_row['source_file_id']}"
        )
    return bank_account_id


def _record_job_id(record_row: RowMapping | dict[str, Any] | None) -> str | None:
    if record_row is None:
        return None
    raw_value = record_row.get("job_id")
    return str(raw_value) if raw_value is not None else None
