"""审批 OCR 证据联动的 application helper。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection

from keeya_api.infra.approval_workflow_store import (
    ApprovalEvidenceCrossCompanyError,
    build_ocr_evidence_precheck_rule_hit,
    resolve_approval_ocr_evidence,
)
from keeya_api.infra.database import get_engine
from keeya_contracts.auth import AuthContext


def prepare_approval_evidence_precheck(
    *,
    auth_context: AuthContext,
    source_doc_id: object,
    evidence_source_file_ids: object,
    action: str,
    ticket_type: str | None = None,
) -> dict[str, object]:
    """执行审批入口 OCR 证据预审。"""
    try:
        with get_engine().begin() as connection:
            precheck = resolve_approval_ocr_evidence(
                connection,
                company_id=auth_context.company_id,
                source_doc_id=source_doc_id,
                evidence_source_file_ids=evidence_source_file_ids,
                ticket_type=ticket_type,
            )
    except ApprovalEvidenceCrossCompanyError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    # precheck 只表达资料齐备性和证据可消费性，不承载审批决策。
    # 审批状态推进仍由 approval workflow 处理，OCR confirm 不会直接 approve/reject。
    precheck["action"] = action
    return precheck


def resolve_detail_evidence_context(
    *,
    connection: Connection,
    auth_context: AuthContext,
    ticket: Mapping[str, object],
) -> dict[str, object]:
    """读取审批详情的实时 OCR 证据上下文。"""
    try:
        precheck = resolve_approval_ocr_evidence(
            connection,
            company_id=auth_context.company_id,
            source_doc_id=ticket.get("source_doc_id"),
            evidence_source_file_ids=ticket.get("evidence_source_file_ids"),
            ticket_type=_nullable_str(ticket.get("ticket_type")),
        )
    except ApprovalEvidenceCrossCompanyError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc
    return {
        "ocr_evidence_items": _mapping_list(precheck.get("ocr_evidence_items")),
        "ocr_evidence_warnings": _string_list(precheck.get("ocr_evidence_warnings")),
    }


def append_evidence_precheck_rule_hit(
    payload: Mapping[str, object],
    *,
    precheck: Mapping[str, object],
    auth_context: AuthContext,
    action: str,
) -> dict[str, object]:
    """把 OCR 证据 precheck 快照追加到 workflow payload。"""
    mutable_payload = dict(payload)
    ticket_payload = _mapping(mutable_payload.get("ticket"))
    if ticket_payload is None:
        return mutable_payload
    ticket_id = _nullable_str(ticket_payload.get("ticket_id"))
    if ticket_id is None:
        return mutable_payload
    # rule_hit 是提交/补件当时的审计快照，不是当前证据真相；
    # 当前真相在详情、对账和分类读取时重新解析 confirmed OCR 结果。
    rule_hits = _mapping_list(mutable_payload.get("rule_hits"))
    rule_hits.append(
        build_ocr_evidence_precheck_rule_hit(
            ticket_id=ticket_id,
            precheck=precheck,
            actor_id=auth_context.actor_id,
            action=action,
        )
    )
    mutable_payload["rule_hits"] = rule_hits
    return mutable_payload


def build_application_action_log(
    *,
    ticket: Mapping[str, object],
    auth_context: AuthContext,
    action: str,
    comment: str,
) -> dict[str, object]:
    """构建 application 层短路动作日志。"""
    return {
        "node_code": _nullable_str(ticket.get("current_node")) or "unknown",
        "approver_id": auth_context.actor_id,
        "action": action,
        "comment": comment,
        "acted_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


def merge_string_values(current_values: object, incoming_values: object) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in [*_string_list(current_values), *_string_list(incoming_values)]:
        if value in seen:
            continue
        seen.add(value)
        output.append(value)
    return output


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, Mapping):
        return {str(key): item for key, item in value.items()}
    return None


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    return [
        {str(key): item_value for key, item_value in item.items()}
        for item in value
        if isinstance(item, Mapping)
    ]


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return str(value)


def _string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, Sequence):
        output: list[str] = []
        for item in value:
            if item is None:
                continue
            normalized = str(item).strip()
            if normalized:
                output.append(normalized)
        return output
    return []
