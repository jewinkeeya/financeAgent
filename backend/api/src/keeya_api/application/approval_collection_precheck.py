"""回款审批应收匹配预审 helper。"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

COLLECTION_RECEIVABLE_PRECHECK_RULE_CODE = "collection_receivable_precheck"
_CUSTOMER_COLLECTION_TICKET_TYPE = "customer_collection"


def append_collection_receivable_precheck(
    payload: Mapping[str, object],
    *,
    arguments: Mapping[str, object],
    precheck: Mapping[str, object],
    ticket_type: str,
) -> dict[str, object]:
    """把回款应收预审摘要追加到审批 payload。

    中文说明：
    这里只做提交时刻的解释性预审，不推进审批状态机，也不写银行流水匹配、
    清账或 posted 分录。输入只来自正式提交参数和 OCR evidence precheck，
    不读取聊天文本或页面缓存，避免把临时上下文升级成财务事实。
    """

    mutable_payload = dict(payload)
    if ticket_type != _CUSTOMER_COLLECTION_TICKET_TYPE:
        return mutable_payload
    ticket_payload = _mapping(mutable_payload.get("ticket"))
    if ticket_payload is None:
        return mutable_payload
    precheck_payload = build_collection_receivable_precheck(
        arguments=arguments,
        precheck=precheck,
    )
    ticket_payload["collection_precheck"] = precheck_payload
    ticket_payload["collection_precheck_risk_codes"] = precheck_payload["risk_codes"]
    ticket_payload["collection_precheck_status"] = precheck_payload["status"]
    mutable_payload["ticket"] = ticket_payload
    rule_hits = _mapping_list(mutable_payload.get("rule_hits"))
    rule_hits.append(
        build_collection_receivable_precheck_rule_hit(
            ticket_id=str(
                ticket_payload.get("ticket_id") or ticket_payload.get("id") or "unknown"
            ),
            precheck=precheck_payload,
        )
    )
    mutable_payload["rule_hits"] = rule_hits
    return mutable_payload


def build_collection_receivable_precheck(
    *,
    arguments: Mapping[str, object],
    precheck: Mapping[str, object],
) -> dict[str, object]:
    """构建回款审批的最小应收匹配预审摘要。"""

    evidence_items = _mapping_list(precheck.get("ocr_evidence_items"))
    first_evidence = evidence_items[0] if evidence_items else {}
    customer_name = _nullable_str(arguments.get("counterparty_name"))
    evidence_customer_name = (
        _nullable_str(first_evidence.get("customer_name"))
        or _nullable_str(first_evidence.get("sender_name"))
        or _nullable_str(first_evidence.get("counterparty_name"))
    )
    receivable_ref = _nullable_str(arguments.get("receivable_ref"))
    matched_invoice_ids = _string_list(arguments.get("matched_invoice_ids"))
    evidence_invoice_id = _nullable_str(first_evidence.get("invoice_id"))
    evidence_invoice_number = _nullable_str(first_evidence.get("invoice_number"))
    collection_bank_ref = _nullable_str(arguments.get("collection_bank_ref"))
    evidence_bank_ref = _nullable_str(first_evidence.get("bank_reference"))
    approval_amount_minor = _int_value(arguments.get("amount_minor"))
    evidence_amount_minor = _evidence_amount_minor(first_evidence)
    risk_codes: list[str] = []

    if not customer_name and not evidence_customer_name:
        risk_codes.append("collection_customer_missing")
    elif (
        customer_name
        and evidence_customer_name
        and _normalized(customer_name) != _normalized(evidence_customer_name)
    ):
        risk_codes.append("collection_customer_mismatch")

    if (
        not receivable_ref
        and not matched_invoice_ids
        and not evidence_invoice_id
        and not evidence_invoice_number
    ):
        risk_codes.append("collection_receivable_reference_missing")
    elif (
        matched_invoice_ids
        and evidence_invoice_id
        and evidence_invoice_id not in matched_invoice_ids
    ):
        risk_codes.append("collection_receivable_reference_mismatch")

    if not evidence_items:
        risk_codes.append("collection_evidence_missing")
    if not collection_bank_ref and not evidence_bank_ref:
        risk_codes.append("collection_bank_reference_missing")
    amount_difference_minor = None
    if approval_amount_minor is not None and evidence_amount_minor is not None:
        amount_difference_minor = approval_amount_minor - evidence_amount_minor
        if amount_difference_minor != 0:
            risk_codes.append("collection_amount_difference")

    return {
        "status": "warn" if risk_codes else "pass",
        "risk_codes": risk_codes,
        "evidence_source_file_ids": _string_list(precheck.get("evidence_source_file_ids")),
        "evidence_items_count": len(evidence_items),
        "matched_fields": {
            "customer_name": customer_name,
            "evidence_customer_name": evidence_customer_name,
            "receivable_ref": receivable_ref,
            "matched_invoice_ids": matched_invoice_ids,
            "evidence_invoice_id": evidence_invoice_id,
            "evidence_invoice_number": evidence_invoice_number,
            "collection_bank_ref": collection_bank_ref,
            "evidence_bank_reference": evidence_bank_ref,
            "approval_amount_minor": approval_amount_minor,
            "evidence_amount_minor": evidence_amount_minor,
            "amount_difference_minor": amount_difference_minor,
        },
    }


def build_collection_receivable_precheck_rule_hit(
    *,
    ticket_id: str,
    precheck: Mapping[str, object],
) -> dict[str, object]:
    """把回款预审摘要转换成 approval_rule_hits payload。"""

    risk_codes = _string_list(precheck.get("risk_codes"))
    return {
        "rule_code": COLLECTION_RECEIVABLE_PRECHECK_RULE_CODE,
        "hit_result": "hit" if risk_codes else "pass",
        "reason": (
            "Collection receivable precheck found risks: " + ", ".join(risk_codes)
            if risk_codes
            else "Collection receivable precheck passed."
        ),
        "ticket_id": ticket_id,
        "snapshot_json": dict(precheck),
    }


def _evidence_amount_minor(item: Mapping[str, object]) -> int | None:
    return (
        _minor_from_value(item.get("received_amount_minor"))
        or _minor_from_decimal_amount(item.get("received_amount"))
        or _minor_from_value(item.get("amount_minor"))
        or _minor_from_decimal_amount(item.get("amount_ttc"))
    )


def _minor_from_value(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _minor_from_decimal_amount(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int((Decimal(str(value)) * Decimal("100")).quantize(Decimal("1")))
    except (InvalidOperation, ValueError):
        return None


def _normalized(value: str) -> str:
    return "".join(char for char in value.casefold() if char.isalnum())


def _mapping(value: object) -> dict[str, object] | None:
    return dict(value) if isinstance(value, Mapping) else None


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _nullable_str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _int_value(value: object) -> int | None:
    return value if isinstance(value, int) else None
