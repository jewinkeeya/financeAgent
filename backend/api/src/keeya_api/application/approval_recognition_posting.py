"""审批 recognition-only 事件和 posting link 写入。

本模块承接 09.05 的“审批通过先确认费用/往来，后续再按 allocation 清账”
写入细节，避免把新职责继续堆进已经接近行数阈值的
`accounting_event_service.py`。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.approval_recognition_service import ApprovalRecognitionLine
from keeya_api.constants.posting import (
    EVENT_SCENARIO_BY_EVENT_TYPE,
    EVENT_TEMPLATE_CODE_BY_EVENT_TYPE,
)
from keeya_api.infra import posting_store
from keeya_api.utils.posting import build_stable_object_id, empty_posting_refs, merge_posting_refs
from keeya_contracts.auth import AuthContext
from keeya_domain import AccountingEventStatus, AccountingEventType, ApprovalPostingStatus


def upsert_approval_recognition_event(
    *,
    connection: Connection,
    auth_context: AuthContext,
    company_id: str,
    approval_row: RowMapping,
    recognition_event_type: AccountingEventType,
    line: ApprovalRecognitionLine,
    approval_version: int,
    evidence_version: str,
    accounting_date: datetime,
    force_rebuild: bool,
) -> RowMapping:
    """创建或复用 approved approval 的 recognition-only 会计事件。"""

    approval_id = str(approval_row["id"])
    payload_json = {
        # AI 编辑注释：recognition-only payload 冻结审批和凭证侧可信事实。
        # `transaction_id=None` 是有意为之，表示本事件尚未进入银行清账阶段；
        # settlement 后续必须另以 allocation_group 作为 source。
        "ticket_id": approval_id,
        "ticket_ids": [approval_id],
        "ticket_type": str(approval_row["ticket_type"]),
        "source_line_id": line.source_line_id,
        "invoice_id": line.invoice_id,
        "invoice_ids": [line.invoice_id] if line.invoice_id is not None else [],
        "source_file_ids": [line.source_file_id] if line.source_file_id is not None else [],
        "transaction_id": None,
        "classification_id": None,
        "classification_version": None,
        "approval_version": approval_version,
        "evidence_version": evidence_version,
        "pcg_code": line.pcg_code,
        "amount_minor": line.amount_minor,
        "currency": line.currency,
        "template_code": EVENT_TEMPLATE_CODE_BY_EVENT_TYPE[recognition_event_type],
        "entry_mode": "recognition",
        "allocation_group_id": None,
        "allocation_group_ids": [],
        "bank_transaction_ids": [],
        "allocation_ids": [],
        "allocation_basis": line.allocation_basis,
        "ocr_amount_minor": line.ocr_amount_minor,
        "counterparty_name": _nullable_str(approval_row.get("counterparty_name")),
        "audit_actor_id": auth_context.actor_id,
    }
    idempotency_key = build_voucher_recognition_idempotency_key(
        company_id=company_id,
        ticket_id=approval_id,
        source_line_id=line.source_line_id,
        event_type=recognition_event_type,
        source_version=approval_version,
        evidence_version=evidence_version,
    )
    values = {
        "company_id": company_id,
        "event_type": recognition_event_type.value,
        "source_type": (
            "approval_ticket" if line.source_line_id == approval_id else "approval_voucher"
        ),
        "source_id": line.source_line_id,
        "source_version": approval_version,
        "scenario_code": EVENT_SCENARIO_BY_EVENT_TYPE[recognition_event_type],
        "accounting_date": accounting_date,
        "amount_minor": line.amount_minor,
        "currency": line.currency,
        "idempotency_key": idempotency_key,
        "payload_json": payload_json,
        "updated_at": datetime.now(UTC),
    }
    existing_event = posting_store.get_accounting_event_by_idempotency_key(
        connection,
        idempotency_key=idempotency_key,
    )
    if existing_event is None:
        return posting_store.insert_accounting_event(
            connection,
            values={
                "event_id": build_stable_object_id("aevt_", idempotency_key),
                "status": AccountingEventStatus.DRAFTED.value,
                "created_by": auth_context.actor_id,
                "created_at": datetime.now(UTC),
                **values,
            },
        )
    if force_rebuild and str(existing_event["status"]) != AccountingEventStatus.POSTED.value:
        return posting_store.update_accounting_event(
            connection,
            event_id=str(existing_event["event_id"]),
            values={**values, "status": AccountingEventStatus.DRAFTED.value},
        )
    return existing_event


def upsert_recognition_only_posting_link(
    *,
    connection: Connection,
    approval_row: RowMapping,
    event_rows: list[RowMapping],
) -> RowMapping:
    """维护 recognition-only 审批桥接行。"""

    ticket_id = str(approval_row["id"])
    link_id = build_stable_object_id(
        "plink_",
        approval_row["company_id"],
        ticket_id,
        approval_row["ticket_type"],
    )
    existing_link = posting_store.get_posting_link_by_ticket(
        connection,
        company_id=str(approval_row["company_id"]),
        ticket_id=ticket_id,
    )
    current_refs = (
        existing_link["posting_refs_json"] if existing_link is not None else empty_posting_refs()
    )
    posted_event_rows = [
        row for row in event_rows if str(row["status"]) == AccountingEventStatus.POSTED.value
    ]
    next_refs = merge_posting_refs(
        current_refs if isinstance(current_refs, Mapping) else None,
        updates={
            "recognition_event_ids": [
                str(row["event_id"])
                for row in event_rows
                if "recognition" in str(row["event_type"])
            ],
            "settlement_event_ids": [],
            "recognition_entry_ids": [
                build_stable_object_id("jentry_", str(row["event_id"]))
                for row in posted_event_rows
                if "recognition" in str(row["event_type"])
            ],
            "settlement_entry_ids": [],
            "bank_transaction_ids": [],
            "allocation_group_ids": [],
        },
    )
    posting_status = resolve_recognition_only_status(event_rows)
    return posting_store.upsert_posting_link(
        connection,
        link_id=link_id,
        values={
            "company_id": str(approval_row["company_id"]),
            "ticket_id": ticket_id,
            "ticket_type": str(approval_row["ticket_type"]),
            "allocation_group_id": None,
            "payment_execution_ref": None,
            "payment_export_batch_no": None,
            "approval_display_ref": _nullable_str(approval_row.get("external_reference"))
            or ticket_id,
            "bank_reference_json": {
                "matched_transaction_id": None,
                "bank_transaction_ids": [],
                "bank_reference": None,
            },
            "posting_status": posting_status.value,
            "posting_refs_json": next_refs,
            "last_posted_at": None,
            "updated_at": datetime.now(UTC),
            "created_at": datetime.now(UTC),
        },
    )


def resolve_recognition_only_status(event_rows: list[RowMapping]) -> ApprovalPostingStatus:
    """recognition-only posted 时仍返回 partially_posted。"""

    statuses = {str(row["status"]) for row in event_rows}
    if statuses and statuses == {AccountingEventStatus.POSTED.value}:
        # AI 编辑注释：此状态只代表确认分录已入账，不代表付款/收款已清账。
        return ApprovalPostingStatus.PARTIALLY_POSTED
    if AccountingEventStatus.POSTED.value in statuses:
        return ApprovalPostingStatus.PARTIALLY_POSTED
    if statuses:
        return ApprovalPostingStatus.PENDING_POSTING
    return ApprovalPostingStatus.NOT_STARTED


def build_voucher_recognition_idempotency_key(
    *,
    company_id: str,
    ticket_id: str,
    source_line_id: str,
    event_type: AccountingEventType,
    source_version: int,
    evidence_version: str,
) -> str:
    """生成不依赖银行流水分类版本的 recognition 幂等键。"""

    return (
        "recognition:"
        f"{company_id}:{ticket_id}:{source_line_id}:{event_type.value}:"
        f"{source_version}:{evidence_version}"
    )


def _nullable_str(value: object) -> str | None:
    if value in (None, ""):
        return None
    return str(value)
