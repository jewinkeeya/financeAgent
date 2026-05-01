"""审批草稿/详情到 approval_submit_card 的统一映射。

本模块只负责把后端 canonical 审批对象投影成 Main Chat / Teams 都能消费的
`approval_submit_card` 展示模型，不直接写数据库、不执行审批状态机，也不读取
聊天文本。这样 Teams 在保存草稿、提交草稿后可以复用同一份映射逻辑刷新卡片，
避免再次分叉出另一套前端专用字段。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from keeya_api.application import approval_external_service_purchase as external_purchase
from keeya_contracts.shared import (
    ApprovalDraftIntakeResponseContract,
    ApprovalTicketDetailResponseContract,
)
from keeya_teams_bot.approval_card_i18n import (
    approval_card_evidence_display_status,
    resolve_approval_card_locale,
)


def build_approval_submit_card_from_draft_response(
    response: ApprovalDraftIntakeResponseContract,
) -> dict[str, object]:
    """把保存草稿响应映射成 approval_submit_card。"""

    return _approval_submit_card_payload(
        ticket=response.ticket.model_dump(mode="json"),
        workflow_context=response.workflow_context,
    )


def build_approval_submit_card_from_detail_response(
    response: ApprovalTicketDetailResponseContract,
) -> dict[str, object]:
    """把 canonical 审批详情映射成 approval_submit_card。"""

    workflow_context = response.workflow_context or {}
    return _approval_submit_card_payload(
        ticket=response.ticket.model_dump(mode="json"),
        workflow_context=workflow_context,
    )


def _approval_submit_card_payload(
    *,
    ticket: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    locale = resolve_approval_card_locale(
        workflow_context.get("locale"),
        ticket.get("locale"),
    )
    evidence_rows = [
        _approval_submit_card_evidence_row(item, locale=locale)
        for item in _mapping_list(workflow_context.get("ocr_evidence_items"))
    ]
    evidence_blocking_codes = _string_list(
        workflow_context.get("ocr_evidence_blocking_codes")
    ) or _dedupe(
        [
            code
            for item in evidence_rows
            for code in _string_list(item.get("blocking_codes"))
        ]
    )
    evidence_warning_codes = _string_list(workflow_context.get("ocr_evidence_warnings"))
    missing_fields = _string_list(workflow_context.get("draft_missing_fields"))
    ticket_id = _optional_string(ticket.get("id")) or _optional_string(ticket.get("ticket_id"))
    ticket_status = _optional_string(ticket.get("status")) or "draft"
    ticket_version = _optional_int(ticket.get("ticket_version")) or 1
    submit_blocked_reasons = _dedupe([*missing_fields, *evidence_blocking_codes])
    submit_enabled = ticket_status == "draft" and not submit_blocked_reasons
    return {
        "approval_ticket_id": ticket_id,
        "ticket_id": ticket_id,
        "ticket_type": _optional_string(ticket.get("ticket_type")) or "expense",
        "status": ticket_status,
        "current_node": _optional_string(ticket.get("current_node")) or "applicant_draft",
        "locale": locale,
        "applicant_id": _optional_string(ticket.get("applicant_id")),
        "source_doc_id": _optional_string(ticket.get("source_doc_id")),
        "source_file_id": _optional_string(ticket.get("source_doc_id")),
        "amount_minor": _optional_int(ticket.get("amount_minor")) or 0,
        "currency": _optional_string(ticket.get("currency")) or "EUR",
        "supplier_name": _optional_string(ticket.get("counterparty_name")),
        "counterparty_name": _optional_string(ticket.get("counterparty_name")),
        **_external_purchase_card_fields(ticket=ticket, workflow_context=workflow_context),
        "expected_payment_date": _optional_string(ticket.get("expected_date")),
        "expense_date": _optional_string(ticket.get("expected_date")),
        "purpose_description": _optional_string(workflow_context.get("purpose_description")),
        "missing_fields": missing_fields,
        "risk_reasons": _dedupe([*evidence_blocking_codes, *evidence_warning_codes]),
        "duplicate_claim_detected": bool(workflow_context.get("duplicate_claim_detected")),
        "duplicate_claim_candidate_count": _optional_int(
            workflow_context.get("duplicate_claim_candidate_count")
        )
        or 0,
        "duplicate_claim_source_file_ids": _string_list(
            workflow_context.get("duplicate_claim_source_file_ids")
        ),
        "duplicate_claim_scan_truncated": bool(
            workflow_context.get("duplicate_claim_scan_truncated")
        ),
        "evidence_rows": evidence_rows,
        "ocr_evidence_consumer_readiness": _optional_string(
            workflow_context.get("ocr_evidence_consumer_readiness")
        )
        or ("blocked" if evidence_blocking_codes else "ready"),
        "submit_action": {
            "type": "approval.submit_draft",
            "enabled": submit_enabled,
            "ticket_id": ticket_id,
            "ticket_version": ticket_version,
            "blocked_reasons": submit_blocked_reasons,
        },
        "formal_approval_submitted": ticket_status != "draft",
        "payment_executed": False,
        "prd09_side_effect": False,
    }


def _approval_submit_card_evidence_row(
    item: Mapping[str, object],
    *,
    locale: str,
) -> dict[str, object]:
    evidence_status = _optional_string(item.get("evidence_status")) or "missing_ocr_result"
    return {
        "source_file_id": _optional_string(item.get("source_file_id")),
        "source_name": _optional_string(item.get("source_name"))
        or _optional_string(item.get("file_name")),
        "file_type": _optional_string(item.get("file_type")),
        "mime_type": _optional_string(item.get("mime_type")),
        "invoice_id": _optional_string(item.get("invoice_id")),
        "verification_status": _optional_string(item.get("verification_status")),
        "confirmation_status": _optional_string(item.get("confirmation_status")),
        "evidence_status": evidence_status,
        "card_status": _card_evidence_status(evidence_status),
        "display_status": _card_evidence_display_status(
            evidence_status,
            locale=locale,
        ),
        "severity": _card_evidence_severity(evidence_status),
        "supplier_name": _optional_string(item.get("supplier_name")),
        "invoice_date": _optional_string(item.get("invoice_date")),
        "amount_ttc": item.get("amount_ttc"),
        "currency": _optional_string(item.get("currency")),
        "voucher_type": _optional_string(item.get("voucher_type")),
        "document_type": _optional_string(item.get("document_type")),
        "blocking_codes": _string_list(item.get("blocking_codes")),
        "warning_codes": _string_list(item.get("warning_codes")),
    }


def _external_purchase_card_fields(
    *,
    ticket: Mapping[str, object],
    workflow_context: Mapping[str, object],
) -> dict[str, object]:
    # 外采卡片只投影结构化字段，不从聊天文本反推供应商或账户事实。
    return {
        key: _optional_string(workflow_context.get(key)) or _optional_string(ticket.get(key))
        for key in external_purchase.EXTERNAL_SERVICE_PURCHASE_CONTEXT_FIELD_KEYS
    }


def _card_evidence_status(evidence_status: str) -> str:
    if evidence_status in {"confirmed", "review_recommended"}:
        return "recognized"
    if evidence_status in {"missing_ocr_result", "processing"}:
        return "processing"
    # AI 编辑注释：Main Chat 凭证行只暴露「处理中 / 已识别 / Review」三态；
    # WARN、FAIL、缺核心字段和旧 required action 都应落到同一个可点击 Review 入口，
    # 避免 canonical detail 刷新后又退回历史的「提示」文案。
    return "needs_review"


def _card_evidence_display_status(evidence_status: str, *, locale: str) -> str:
    return approval_card_evidence_display_status(
        evidence_status=evidence_status,
        locale=locale,
    )


def _card_evidence_severity(evidence_status: str) -> str:
    if evidence_status == "confirmed":
        return "success"
    if evidence_status in {"missing_ocr_result", "processing"}:
        return "warning"
    return "warning"


def _optional_string(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _optional_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip():
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    output: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            output.append({str(key): entry for key, entry in item.items()})
    return output


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [text for item in value if (text := _optional_string(item)) is not None]
    return []


def _dedupe(values: Sequence[str]) -> list[str]:
    output: list[str] = []
    for value in values:
        if value and value not in output:
            output.append(value)
    return output
