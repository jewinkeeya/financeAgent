"""审批草稿 Review 凭证提交后的正式字段晋升。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import Connection

from keeya_api.auth.actor_identity import canonical_auth_user_id
from keeya_api.infra.database import get_engine
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records, upsert_ocr_invoice_record
from keeya_api.infra.prd09_intake_store import project_confirmed_invoice_fields
from keeya_contracts.auth import AuthContext
from migrations.schema import invoices, jobs

REVIEWED_EVIDENCE_PROMOTION_REASON = "approval_draft_evidence_review_submit"
_PROMOTED_REVIEW_VERIFICATION_STATUS = "WARN"
_CONFIRMED_STATUS = "confirmed"


def promote_reviewed_evidence(
    auth_context: AuthContext,
    ticket_id: str,
    workflow_context: Mapping[str, object],
) -> int:
    """在审批草稿提交成功后，把 Review 字段晋升为正式凭证字段。

    中文注释：Review Save 只写审批上下文；只有正式提交审批已经成功后，本函数才把
    申请人复核字段写入 `ocr_invoice_records.confirmed_fields_json`，并同步投影
    `invoices` 的展示字段。它不创建 PRD09 job，approved bridge 仍是下游入流门禁。
    """

    reviews = _mapping_list(workflow_context.get("evidence_reviews"))
    if not reviews:
        return 0
    promoted_count = 0
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        for review in reviews:
            source_file_id = _optional_string(review.get("source_file_id"))
            reviewed_fields = _mapping(review.get("reviewed_fields")) or {}
            confirmed_fields = _promotable_confirmed_fields(reviewed_fields)
            if source_file_id is None or confirmed_fields is None:
                continue
            # 中文注释：如果 OCR runtime 后续已经产生 confirmed_fields_json，
            # 它比草稿里的旧 Review 快照更新、更可信；提交时不得反向覆盖。
            if _has_existing_confirmed_fields(
                connection,
                company_id=auth_context.company_id,
                source_file_id=source_file_id,
            ):
                continue
            invoice_id = _ensure_review_invoice_projection_target(
                connection,
                company_id=auth_context.company_id,
                source_file_id=source_file_id,
                now=now,
            )
            if not project_confirmed_invoice_fields(
                connection,
                company_id=auth_context.company_id,
                source_file_id=source_file_id,
                confirmed_fields=confirmed_fields,
                now=now,
            ):
                continue
            upsert_ocr_invoice_record(
                connection,
                company_id=auth_context.company_id,
                invoice_id=invoice_id,
                source_file_id=source_file_id,
                job_id=_latest_invoice_ocr_job_id(
                    connection,
                    company_id=auth_context.company_id,
                    source_file_id=source_file_id,
                )
                or f"approval-review:{uuid4().hex}",
                raw_values=None,
                normalized_values=None,
                confirmed_fields=confirmed_fields,
                override_by=canonical_auth_user_id(auth_context),
                override_reason=REVIEWED_EVIDENCE_PROMOTION_REASON,
                override_at=now,
                now=now,
            )
            promoted_count += 1
    return promoted_count


def _ensure_review_invoice_projection_target(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
    now: datetime,
) -> str:
    existing = (
        connection.execute(
            select(invoices)
            .where(
                invoices.c.company_id == company_id,
                invoices.c.source_file_id == source_file_id,
            )
            .order_by(invoices.c.updated_at.desc(), invoices.c.created_at.desc())
        )
        .mappings()
        .first()
    )
    verification_status = (
        str(existing["verification_status"])
        if existing is not None and str(existing["verification_status"]) == "PASS"
        else _PROMOTED_REVIEW_VERIFICATION_STATUS
    )
    if existing is not None:
        connection.execute(
            update(invoices)
            .where(invoices.c.id == existing["id"])
            .values(
                verification_status=verification_status,
                confirmation_status=_CONFIRMED_STATUS,
                invoice_status=_CONFIRMED_STATUS,
                updated_at=now,
            )
        )
        return str(existing["id"])

    invoice_id = str(uuid4())
    connection.execute(
        invoices.insert().values(
            id=invoice_id,
            company_id=company_id,
            source_file_id=source_file_id,
            verification_status=verification_status,
            confirmation_status=_CONFIRMED_STATUS,
            invoice_status=_CONFIRMED_STATUS,
            created_at=now,
            updated_at=now,
        )
    )
    return invoice_id


def _has_existing_confirmed_fields(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> bool:
    row = (
        connection.execute(
            select(ocr_invoice_records.c.confirmed_fields_json).where(
                ocr_invoice_records.c.company_id == company_id,
                ocr_invoice_records.c.source_file_id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    confirmed_fields = _mapping(row["confirmed_fields_json"]) if row is not None else None
    return confirmed_fields is not None and _has_required_confirmed_core(confirmed_fields)


def _latest_invoice_ocr_job_id(
    connection: Connection, *, company_id: str, source_file_id: str
) -> str | None:
    row = (
        connection.execute(
            select(jobs.c.id)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == "invoice_ocr",
                jobs.c.business_ref_id == source_file_id,
            )
            .order_by(jobs.c.updated_at.desc(), jobs.c.created_at.desc(), jobs.c.id.desc())
            .limit(1)
        )
        .mappings()
        .one_or_none()
    )
    return str(row["id"]) if row is not None else None


def _promotable_confirmed_fields(fields: Mapping[str, object]) -> dict[str, object] | None:
    confirmed_fields = {
        str(key): value
        for key, value in fields.items()
        if value not in (None, "", [], {})
    }
    if not _has_required_confirmed_core(confirmed_fields):
        return None
    return confirmed_fields


def _has_required_confirmed_core(fields: Mapping[str, object]) -> bool:
    return (
        _optional_string(fields.get("invoice_date")) is not None
        and _positive_decimal(fields.get("amount_ttc")) is not None
        and _valid_currency(fields.get("currency")) is not None
    )


def _valid_currency(value: object) -> str | None:
    text = _optional_string(value)
    if text is None:
        return None
    currency = text.upper()
    return currency if len(currency) == 3 and currency.isalpha() else None


def _positive_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return amount if amount > 0 else None


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [
        {str(key): item_value for key, item_value in item.items()}
        for item in value
        if isinstance(item, Mapping)
    ]


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item_value for key, item_value in value.items()}
    return None


def _optional_string(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None
