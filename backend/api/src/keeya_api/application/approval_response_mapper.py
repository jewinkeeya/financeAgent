"""审批应用层响应映射辅助函数。

本模块只承接 `approval.py` 原先的 DTO/contract 转换逻辑，不读取数据库、
不调用状态机，也不决定权限。拆出来的目的，是让主应用服务继续专注流程编排，
并让 mapper 可以被独立测试，避免三端详情消费的响应 schema 在重构时漂移。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import cast

from sqlalchemy.engine import RowMapping

from keeya_contracts.shared import (
    ApprovalActionLogContract,
    ApprovalNotificationPlanContract,
    ApprovalRuleHitContract,
    ApprovalStateTransitionContract,
    ApprovalTicketContract,
)


def to_approval_ticket_contract(ticket: Mapping[str, object]) -> ApprovalTicketContract:
    """把内部 ticket 字典转换为对外契约对象。

    中文说明：
    这里集中保留旧 `approval.py` 的默认值和类型归一化规则。审批详情的 Web、
    Desktop 与 Teams 入口都依赖同一套后端响应，因此 mapper 不允许根据调用端
    生成不同 shape。
    """

    return ApprovalTicketContract.model_validate(
        {
            "id": nullable_str(ticket.get("ticket_id")) or "",
            "company_id": nullable_str(ticket.get("company_id")) or "",
            "ticket_type": nullable_str(ticket.get("ticket_type")) or "expense",
            "source_doc_id": nullable_str(ticket.get("source_doc_id")) or "",
            "status": nullable_str(ticket.get("status")) or "draft",
            "current_node": nullable_str(ticket.get("current_node")),
            "applicant_id": nullable_str(ticket.get("applicant_id")),
            "amount_minor": int_arg(ticket.get("amount_minor")) or 0,
            "currency": nullable_str(ticket.get("currency")) or "EUR",
            "source_channel": nullable_str(ticket.get("source_channel")) or "desktop",
            "counterparty_name": nullable_str(ticket.get("counterparty_name")),
            "expected_date": nullable_str(ticket.get("expected_date")),
            "due_date": nullable_str(ticket.get("due_date")),
            "external_reference": nullable_str(ticket.get("external_reference")),
            "evidence_source_file_ids": (
                string_list(ticket.get("evidence_source_file_ids")) or None
            ),
            "matched_transaction_id": nullable_str(ticket.get("matched_transaction_id")),
            "reconciliation_status": nullable_str(ticket.get("reconciliation_status")),
            "match_score": int_arg(ticket.get("match_score")),
            "match_source": nullable_str(ticket.get("match_source")),
            "manual_payment_ref": nullable_str(ticket.get("manual_payment_ref")),
            # ticket_version 用于审批页面提交前版本校验；缺失时回退到 1。
            "ticket_version": int_arg(ticket.get("ticket_version")) or 1,
        }
    )


def to_action_log_contract(row: RowMapping | Mapping[str, object]) -> ApprovalActionLogContract:
    """把动作日志行映射为契约对象。"""

    return ApprovalActionLogContract.model_validate(
        {
            "id": str(row["id"]),
            "company_id": str(row["company_id"]),
            "ticket_id": str(row["ticket_id"]),
            "node_code": str(row["node_code"]),
            "approver_id": nullable_str(row.get("approver_id")),
            "action": str(row["action"]),
            "comment": nullable_str(row.get("comment")),
            "acted_at": datetime_to_iso(row.get("acted_at")),
        }
    )


def to_rule_hit_contract(row: RowMapping | Mapping[str, object]) -> ApprovalRuleHitContract:
    """把规则命中行映射为契约对象。"""

    snapshot_json = row.get("snapshot_json")
    return ApprovalRuleHitContract.model_validate(
        {
            "id": str(row["id"]),
            "company_id": str(row["company_id"]),
            "ticket_id": str(row["ticket_id"]),
            "rule_code": str(row["rule_code"]),
            "hit_result": str(row["hit_result"]),
            "reason": nullable_str(row.get("reason")),
            "snapshot_json": dict(snapshot_json) if isinstance(snapshot_json, Mapping) else {},
        }
    )


def to_state_transition_contract(
    payload: Mapping[str, object] | None,
) -> ApprovalStateTransitionContract | None:
    """把状态迁移字典映射为契约对象；没有有效 to_status 时返回 None。"""

    if payload is None:
        return None
    to_status = nullable_str(payload.get("to_status"))
    if not to_status:
        return None
    return ApprovalStateTransitionContract(
        from_status=nullable_str(payload.get("from_status")),
        to_status=to_status,
        from_node=nullable_str(payload.get("from_node")),
        to_node=nullable_str(payload.get("to_node")),
    )


def to_notification_plans(payload: object) -> list[ApprovalNotificationPlanContract]:
    """把通知计划列表转换为契约对象列表。

    中文说明：
    旧实现对 notification plan 做整项完整性校验；拆分后继续维持这个规则。
    任一必需字段缺失都丢弃该项，避免前端三端分别处理半结构通知数据。
    """

    notifications = mapping_list(payload)
    items: list[ApprovalNotificationPlanContract] = []
    for item in notifications:
        notification_id = nullable_str(item.get("notification_id"))
        ticket_id = nullable_str(item.get("ticket_id"))
        event_type = nullable_str(item.get("event_type"))
        channel = nullable_str(item.get("channel"))
        receiver = nullable_str(item.get("receiver"))
        status_value = nullable_str(item.get("status"))
        sent_at = nullable_str(item.get("sent_at"))
        summary = nullable_str(item.get("summary"))
        required_values = (
            notification_id,
            ticket_id,
            event_type,
            channel,
            receiver,
            status_value,
            sent_at,
            summary,
        )
        if any(value is None for value in required_values):
            continue
        assert notification_id is not None
        assert ticket_id is not None
        assert event_type is not None
        assert channel is not None
        assert receiver is not None
        assert status_value is not None
        assert sent_at is not None
        assert summary is not None
        items.append(
            ApprovalNotificationPlanContract(
                notification_id=notification_id,
                ticket_id=ticket_id,
                event_type=event_type,
                channel=channel,
                receiver=receiver,
                status=status_value,
                retry_count=int_arg(item.get("retry_count")) or 0,
                sent_at=sent_at,
                summary=summary,
                ticket_type=nullable_str(item.get("ticket_type")),
                amount_minor=int_arg(item.get("amount_minor")),
                currency=nullable_str(item.get("currency")),
                current_status=nullable_str(item.get("current_status")),
                handler_id=nullable_str(item.get("handler_id")),
                handled_at=nullable_str(item.get("handled_at")),
                next_action=nullable_str(item.get("next_action")),
                locale=nullable_str(item.get("locale")),
            )
        )
    return items


def mapping(value: object) -> Mapping[str, object] | None:
    """安全读取 Mapping 值。"""

    if isinstance(value, Mapping):
        return cast(Mapping[str, object], value)
    return None


def mapping_list(value: object) -> list[Mapping[str, object]]:
    """安全读取 Mapping 列表，仅保留元素为 Mapping 的项。"""

    # 中文说明：Python 的 str 也是 Sequence，必须先排除，避免把 "abc"
    # 当成集合拆成字符并误判为结构化 payload。
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    output: list[Mapping[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            output.append(cast(Mapping[str, object], item))
    return output


def nullable_str(value: object) -> str | None:
    """把任意值归一化为可空字符串。"""

    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return str(value)


def int_arg(value: object) -> int | None:
    """把任意值归一化为整数；无法转换时返回 None。"""

    # 中文说明：bool 是 int 的子类，但审批金额/分数字段里 bool 没有业务语义。
    # 旧逻辑保留 bool->0/1 的兼容转换，避免历史测试和 fixture 受拆分影响。
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return int(float(stripped))
        except ValueError:
            return None
    return None


def string_list(value: object) -> list[str]:
    """把任意值归一化为过滤空项后的字符串列表。"""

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
            if isinstance(item, str):
                normalized = item.strip()
                if normalized:
                    output.append(normalized)
            else:
                output.append(str(item))
        return output
    return []


def datetime_to_iso(value: object) -> str:
    """把时间值转换为 ISO UTC 字符串，缺失时使用当前 UTC 时间。"""

    if isinstance(value, datetime):
        iso = value.astimezone(UTC).isoformat()
        return iso.replace("+00:00", "Z")
    normalized = nullable_str(value)
    if normalized is None:
        return datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return normalized
