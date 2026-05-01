from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

from sqlalchemy import (
    select,
)
from sqlalchemy.engine import Connection

from keeya_api.application.task_action_token_validator import (
    ValidationError,
)
from keeya_domain import (
    RequiredActionType,
)
from migrations.schema import (
    transactions,
)

# 本文件由 store facade 行为保持拆分而来，只移动既有实现边界。
# 拆分目标是降低单文件维护成本；不得在这里变更任务状态机、幂等 key、恢复或通知语义。
from .models import (
    BankStatementProcessingDecision,
)
from .persistence import (
    _booked_at_value,
    _int_value,
    _row_fingerprint,
)
from .storage import (
    _load_record_row,
)
from .summary_utils import (
    _bound_bank_account_id,
    _candidate_rows_from_record,
    _record_job_id,
)
from .tables import (
    bank_statement_parse_records,
)
from .value_helpers import (
    _optional_string,
)


def _required_action_type_from_checker_payload(
    checker_payload: Mapping[str, object],
) -> RequiredActionType | None:
    raw_value = checker_payload.get("required_action_type")
    if not isinstance(raw_value, str) or raw_value == "":
        return None
    try:
        return RequiredActionType(raw_value)
    except ValueError:
        return None


def _duplicate_candidates_from_checker_payload(
    checker_payload: Mapping[str, object],
) -> list[dict[str, object]]:
    raw_value = checker_payload.get("duplicate_candidates")
    if not isinstance(raw_value, Sequence) or isinstance(raw_value, str):
        return []
    candidates: list[dict[str, object]] = []
    for item in raw_value:
        if isinstance(item, Mapping):
            candidates.append({str(key): value for key, value in item.items()})
    return candidates


def _find_cross_file_duplicate_evidence(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    bank_account_id: str,
    candidate_rows: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    if not candidate_rows:
        return None

    current_match_keys = sorted(_row_match_key(row) for row in candidate_rows)
    candidate_records = connection.execute(
        select(bank_statement_parse_records).where(
            bank_statement_parse_records.c.company_id == company_id,
            bank_statement_parse_records.c.source_file_id != source_file_id,
        )
    ).mappings().all()
    for record in candidate_records:
        if _bound_bank_account_id(record) != bank_account_id:
            continue
        matched_candidate_rows = _candidate_rows_from_record(record)
        if sorted(_row_match_key(row) for row in matched_candidate_rows) != current_match_keys:
            continue
        matched_source_file_id = str(record["source_file_id"])
        matched_transaction_ids = connection.execute(
            select(transactions.c.id).where(
                transactions.c.company_id == company_id,
                transactions.c.source_file_id == matched_source_file_id,
            )
        ).scalars().all()
        return {
            "evidence_type": "cross_file_exact_match",
            "matched_source_file_id": matched_source_file_id,
            "matched_job_id": _record_job_id(record),
            "matched_transaction_ids": [
                str(transaction_id) for transaction_id in matched_transaction_ids
            ],
            "matched_row_fingerprints": [
                {
                    "row_fingerprint": str(row["row_fingerprint"]),
                    "occurrence_index": _int_value(row.get("occurrence_index")),
                }
                for row in matched_candidate_rows
            ],
        }

    existing_rows = connection.execute(
        select(transactions).where(
            transactions.c.company_id == company_id,
            transactions.c.bank_account_id == bank_account_id,
            transactions.c.source_file_id != source_file_id,
        )
    ).mappings().all()
    rows_by_source_file: dict[str, list[dict[str, object]]] = {}
    occurrence_counters: dict[tuple[str, str], int] = {}
    for row in existing_rows:
        row_source_file_id = str(row["source_file_id"])
        fingerprint_payload = _transaction_fingerprint_payload(dict(row))
        fingerprint = _row_fingerprint(fingerprint_payload)
        occurrence_key = (row_source_file_id, fingerprint)
        occurrence_index = occurrence_counters.get(occurrence_key, 0)
        occurrence_counters[occurrence_key] = occurrence_index + 1
        rows_by_source_file.setdefault(row_source_file_id, []).append(
            {
                "transaction_id": str(row["id"]),
                "row_fingerprint": fingerprint,
                "occurrence_index": occurrence_index,
                "fingerprint_payload": fingerprint_payload,
            }
        )

    for matched_source_file_id, matched_rows in rows_by_source_file.items():
        matched_keys = sorted(
            (
                str(row["row_fingerprint"]),
                _int_value(row.get("occurrence_index")),
            )
            for row in matched_rows
        )
        if matched_keys != current_match_keys:
            continue
        matched_record = _load_record_row(
            connection,
            company_id=company_id,
            source_file_id=matched_source_file_id,
        )
        return {
            "evidence_type": "cross_file_exact_match",
            "matched_source_file_id": matched_source_file_id,
            "matched_job_id": _record_job_id(matched_record),
            "matched_transaction_ids": [
                str(row["transaction_id"]) for row in matched_rows
            ],
            "matched_row_fingerprints": [
                {
                    "row_fingerprint": str(row["row_fingerprint"]),
                    "occurrence_index": _int_value(row.get("occurrence_index")),
                    "fingerprint_payload": dict(
                        cast(Mapping[str, object], row["fingerprint_payload"])
                    ),
                }
                for row in matched_rows
            ],
        }
    return None


def _transaction_fingerprint_payload(row: Mapping[str, object]) -> dict[str, object]:
    return {
        "booked_at": _booked_at_value(row),
        "amount_minor": _int_value(row.get("amount_minor")),
        "currency": _optional_string(row.get("currency")) or "EUR",
        "counterparty_name": _optional_string(row.get("counterparty_name")),
        "description": _optional_string(row.get("description")),
        "bank_reference": _optional_string(row.get("bank_reference")),
        "original_currency": _optional_string(row.get("original_currency")),
        "original_amount_minor": _int_value(row.get("original_amount_minor"), default=0)
        if row.get("original_amount_minor") is not None
        else None,
    }


def _row_match_key(row: Mapping[str, object]) -> tuple[str, int]:
    return (str(row["row_fingerprint"]), _int_value(row.get("occurrence_index")))

def _merge_checker_payload(
    *,
    checker_payload: Mapping[str, object],
    decision: BankStatementProcessingDecision,
    candidate_snapshot_hash: str | None,
    duplicate_candidates: Sequence[Mapping[str, object]],
    duplicate_evidence: Mapping[str, object] | None,
    formal_result: Mapping[str, object],
) -> dict[str, object]:
    merged = {str(key): value for key, value in checker_payload.items()}
    merged["verification_status"] = decision.verification_status.value
    merged["checker_message"] = decision.checker_message
    merged["reason_codes"] = list(decision.reason_codes)
    merged["required_action_type"] = (
        decision.required_action_type.value
        if decision.required_action_type is not None
        else None
    )
    merged["failure_type"] = decision.failure_type
    merged["candidate_snapshot_hash"] = candidate_snapshot_hash
    merged["duplicate_candidates"] = [dict(candidate) for candidate in duplicate_candidates]
    merged["duplicate_evidence"] = dict(duplicate_evidence or {})
    merged["formal_result"] = dict(formal_result)
    return merged


def _merge_prompt_runtime_payload(
    *,
    prompt_runtime_payload: Mapping[str, object] | None,
    bank_account_id: str,
) -> dict[str, object]:
    merged = {str(key): value for key, value in (prompt_runtime_payload or {}).items()}
    merged["bound_bank_account_id"] = bank_account_id
    return merged

def _parse_failure_reason(decision: BankStatementProcessingDecision) -> str:
    reason_code = decision.reason_codes[0] if decision.reason_codes else None
    if reason_code is None and decision.failure_type is not None:
        reason_code = decision.failure_type
    if reason_code is None:
        reason_code = "unknown"
    return f"parse_failed:{reason_code}"


def _reason_code_for_validation_error(error: ValidationError) -> str:
    mapping = {
        ValidationError.MISSING_REQUIRED_FIELD: "missing_required_field",
        ValidationError.STALE_JOB_VERSION: "stale_submission",
        ValidationError.ACTION_TOKEN_MISMATCH: "action_token_mismatch",
        ValidationError.ACTION_TOKEN_CONSUMED: "action_token_consumed",
        ValidationError.ACTION_EXPIRED: "expired",
        ValidationError.ACTOR_ROLE_FORBIDDEN: "actor_role_forbidden",
    }
    return mapping[error]
