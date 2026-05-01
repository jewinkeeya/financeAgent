"""外部服务购买审批的专属编排辅助。

本模块集中处理 PRD11.5 的外采差异点：
1. 合同/报价/收款账户字段随 workflow context 留痕；
2. 供应商与收款账户风险由服务端根据历史审批派生；
3. 合同/报价 PDF 可作为非 OCR 发票证据进入审批；
4. 审批通过后生成待入账的费用确认候选事件。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.constants.posting import (
    EVENT_SCENARIO_BY_EVENT_TYPE,
    EVENT_TEMPLATE_CODE_BY_EVENT_TYPE,
)
from keeya_api.infra import posting_store
from keeya_api.infra.approval_workflow_store import (
    append_workflow_context_patch_snapshot,
    list_latest_workflow_context_snapshots,
)
from keeya_api.infra.database import get_engine
from keeya_api.utils.posting import (
    build_stable_object_id,
    empty_posting_refs,
    merge_posting_refs,
)
from keeya_domain import AccountingEventStatus, AccountingEventType, ApprovalPostingStatus
from migrations.schema import approval_tickets

EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE = "external_service_purchase"
EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS: tuple[str, ...] = (
    "payee_account_number",
    "payee_bank_code",
    "contract_ref",
    "quote_ref",
    "service_type",
)
_NON_OCR_EVIDENCE_WARNING = "external_service_non_ocr_evidence"
_MISSING_OCR_RESULT_BLOCKING_CODE = "ocr_evidence_missing_ocr_result"
_HISTORICAL_STATUS_VALUES = (
    "pending_department_head",
    "pending_finance",
    "pending_owner",
    "approved",
    "closed",
)


def enrich_external_service_purchase_submission(
    *,
    company_id: str,
    arguments: Mapping[str, object],
    precheck: Mapping[str, object],
) -> tuple[dict[str, object], dict[str, object]]:
    """为外采正式提交补齐服务端派生信号与非 OCR 证据口径。"""

    next_arguments = _derive_external_service_purchase_risk_signals(
        company_id=company_id,
        arguments=arguments,
    )
    return next_arguments, normalize_external_service_purchase_precheck(precheck)


def external_service_purchase_context_from_payload(
    payload: Mapping[str, object],
) -> dict[str, object]:
    """从 ticket/request/workflow payload 中抽取外采专属字段。"""

    context: dict[str, object] = {}
    for key in EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS:
        value = _nullable_str(payload.get(key))
        if value is not None:
            context[key] = value
    return context


def append_external_service_purchase_context_snapshot(
    *,
    connection: Connection,
    company_id: str,
    ticket_id: str,
    ticket_payload: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    """把外采专属字段追加到 workflow context，避开审批主表扩字段。"""

    if _nullable_str(ticket_payload.get("ticket_type")) != EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE:
        return {str(key): value for key, value in workflow_context.items()}
    patch = external_service_purchase_context_from_payload(ticket_payload)
    if not patch:
        return {str(key): value for key, value in workflow_context.items()}
    return append_workflow_context_patch_snapshot(
        connection,
        company_id=company_id,
        ticket_id=ticket_id,
        workflow_context_patch=patch,
    )


def normalize_external_service_purchase_precheck(
    precheck: Mapping[str, object],
) -> dict[str, object]:
    """允许合同/报价材料绕过发票 OCR 缺失阻断。

    合同或报价 PDF 不是发票 OCR 结果；这里仅解除提交门禁，并用 warning 明示
    “非 OCR 发票证据”。后续 PRD09 入流仍不能把这类材料当作已确认发票事实。
    """

    items: list[dict[str, object]] = []
    for item in _mapping_list(precheck.get("ocr_evidence_items")):
        next_item = dict(item)
        blocking_codes = _without_code(
            _string_list(next_item.get("blocking_codes")),
            _MISSING_OCR_RESULT_BLOCKING_CODE,
        )
        if len(blocking_codes) != len(_string_list(next_item.get("blocking_codes"))):
            warning_codes = _dedupe([
                *_string_list(next_item.get("warning_codes")),
                _NON_OCR_EVIDENCE_WARNING,
            ])
            next_item.update(
                {
                    "evidence_status": "confirmed",
                    "verification_status": "NOT_REQUIRED",
                    "confirmation_status": "not_required",
                    "document_type": _nullable_str(next_item.get("document_type"))
                    or "external_service_material",
                    "voucher_type": _nullable_str(next_item.get("voucher_type"))
                    or "external_service_material",
                    "warning_codes": warning_codes,
                    "blocking_codes": blocking_codes,
                }
            )
        items.append(next_item)
    blocking_codes = _without_code(
        _string_list(precheck.get("blocking_codes")),
        _MISSING_OCR_RESULT_BLOCKING_CODE,
    )
    warning_codes = _dedupe([
        *_string_list(precheck.get("warning_codes")),
        *_string_list(precheck.get("ocr_evidence_warnings")),
        *[
            code
            for item in items
            for code in _string_list(item.get("warning_codes"))
        ],
    ])
    return {
        **{str(key): value for key, value in precheck.items()},
        "ocr_evidence_items": items,
        "blocking_codes": blocking_codes,
        "warning_codes": warning_codes,
        "ocr_evidence_warnings": warning_codes,
        "consumer_readiness": "blocked" if blocking_codes else "ready",
    }


def create_external_service_purchase_pending_posting(
    *,
    connection: Connection,
    company_id: str,
    ticket_row: RowMapping,
    workflow_context: Mapping[str, object],
    actor_id: str,
) -> None:
    """审批通过后创建外采费用确认候选事件与 posting link。"""

    if _nullable_str(ticket_row.get("ticket_type")) != EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE:
        return
    ticket_id = str(ticket_row["id"])
    event_type = AccountingEventType.EXPENSE_RECOGNITION
    idempotency_key = (
        f"approval:{EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE}:"
        f"{event_type.value}:{company_id}:{ticket_id}"
    )
    event_row = posting_store.get_accounting_event_by_idempotency_key(
        connection,
        idempotency_key=idempotency_key,
    )
    if event_row is None:
        event_row = posting_store.insert_accounting_event(
            connection,
            values={
                "event_id": build_stable_object_id("aevt_", idempotency_key),
                "company_id": company_id,
                "event_type": event_type.value,
                "source_type": "approval_ticket",
                "source_id": ticket_id,
                "source_version": _int_value(ticket_row.get("ticket_version")) or 1,
                "scenario_code": EVENT_SCENARIO_BY_EVENT_TYPE[event_type],
                "accounting_date": _datetime_value(ticket_row.get("updated_at")),
                "amount_minor": _int_value(ticket_row.get("amount_minor")) or 0,
                "currency": _nullable_str(ticket_row.get("currency")) or "EUR",
                "idempotency_key": idempotency_key,
                "status": AccountingEventStatus.DRAFTED.value,
                "payload_json": _posting_payload(ticket_row, workflow_context),
                "created_by": actor_id,
                "created_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
            },
        )
    existing_link = posting_store.get_posting_link_by_ticket(
        connection,
        company_id=company_id,
        ticket_id=ticket_id,
    )
    current_refs = (
        existing_link["posting_refs_json"]
        if existing_link is not None
        else empty_posting_refs()
    )
    next_refs = merge_posting_refs(
        current_refs if isinstance(current_refs, Mapping) else None,
        updates={"recognition_event_ids": [str(event_row["event_id"])]},
    )
    posting_store.upsert_posting_link(
        connection,
        link_id=build_stable_object_id(
            "plink_",
            company_id,
            ticket_id,
            EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE,
        ),
        values={
            "company_id": company_id,
            "ticket_id": ticket_id,
            "ticket_type": EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE,
            "approval_display_ref": ticket_id,
            "posting_status": ApprovalPostingStatus.PENDING_POSTING.value,
            "posting_refs_json": next_refs,
            "updated_at": datetime.now(UTC),
        },
    )


def _derive_external_service_purchase_risk_signals(
    *,
    company_id: str,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    next_arguments = {str(key): value for key, value in arguments.items()}
    counterparty_name = _nullable_str(next_arguments.get("counterparty_name"))
    current_account = _account_identity(next_arguments)
    derived_first_payee = False
    derived_account_changed = False
    if counterparty_name is not None:
        with get_engine().begin() as connection:
            rows = _historical_external_purchase_tickets(
                connection=connection,
                company_id=company_id,
                current_ticket_id=_nullable_str(next_arguments.get("ticket_id")),
            )
            snapshots = list_latest_workflow_context_snapshots(
                connection,
                company_id=company_id,
                ticket_ids=[str(row["id"]) for row in rows],
            )
        same_payee_rows = [
            row for row in rows
            if _normalize_text(row.get("counterparty_name")) == _normalize_text(counterparty_name)
        ]
        derived_first_payee = not same_payee_rows
        previous_accounts = {
            account for row in same_payee_rows
            for account in [_account_identity(snapshots.get(str(row["id"]), {}))]
            if account is not None
        }
        derived_account_changed = (
            current_account is not None
            and bool(previous_accounts)
            and current_account not in previous_accounts
        )
    next_arguments["is_first_payee"] = (
        bool(next_arguments.get("is_first_payee")) or derived_first_payee
    )
    next_arguments["is_account_changed"] = (
        bool(next_arguments.get("is_account_changed")) or derived_account_changed
    )
    risk_tags = set(_string_list(next_arguments.get("risk_tags")))
    if bool(next_arguments["is_first_payee"]):
        risk_tags.add("first_payee")
    if bool(next_arguments["is_account_changed"]):
        risk_tags.add("account_changed")
    next_arguments["risk_tags"] = sorted(risk_tags)
    return next_arguments


def _historical_external_purchase_tickets(
    *,
    connection: Connection,
    company_id: str,
    current_ticket_id: str | None,
) -> list[RowMapping]:
    statement = select(approval_tickets).where(
        approval_tickets.c.company_id == company_id,
        approval_tickets.c.ticket_type == EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE,
        approval_tickets.c.status.in_(_HISTORICAL_STATUS_VALUES),
    )
    if current_ticket_id is not None:
        statement = statement.where(approval_tickets.c.id != current_ticket_id)
    return list(connection.execute(statement).mappings().all())


def _posting_payload(
    ticket_row: RowMapping,
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    return {
        "template_code": EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[AccountingEventType.EXPENSE_RECOGNITION],
        "ticket_id": str(ticket_row["id"]),
        "ticket_type": EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE,
        "counterparty_name": _nullable_str(ticket_row.get("counterparty_name")),
        "expected_lines": [
            {"account_hint": "6xx", "direction": "debit"},
            {"account_hint": "401", "direction": "credit"},
        ],
        **external_service_purchase_context_from_payload(workflow_context),
    }


def _account_identity(payload: Mapping[str, object]) -> str | None:
    account = _nullable_str(payload.get("payee_account_number"))
    bank_code = _nullable_str(payload.get("payee_bank_code"))
    if account is None:
        return None
    return f"{_normalize_account(bank_code or '')}:{_normalize_account(account)}"


def _normalize_text(value: object) -> str | None:
    text = _nullable_str(value)
    return re.sub(r"\s+", " ", text).casefold() if text is not None else None


def _normalize_account(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", value).upper()


def _without_code(values: list[str], code: str) -> list[str]:
    return [value for value in values if value != code]


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _nullable_str(value: object) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _string_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in (_nullable_str(item) for item in value) if item is not None]


def _mapping_list(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _int_value(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _datetime_value(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return datetime.now(UTC)
