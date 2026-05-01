"""审批状态变化后的 Teams 卡片同步入口。"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from keeya_api.infra.approval_notification_log_store import (
    ApprovalNotificationDeliveryDecision,
    prepare_approval_notification_delivery,
    record_approval_notification_delivery_result,
)
from keeya_api.infra.approval_workflow_store import get_approval_ticket_row
from keeya_api.infra.database import get_engine

logger = logging.getLogger(__name__)

_RESULT_EVENT_TYPES = {
    "approved": "approval.approved",
    "closed": "approval.approved",
    "rejected": "approval.rejected",
    "pending_supplemental": "approval.pending_supplemental",
}


def refresh_team_bot_approval_card_for_ticket(
    *,
    company_id: str,
    ticket_id: str,
) -> None:
    """在审批 application 层安全触发 Teams 原卡刷新。

    中文注释：
    审批主流程的成功落库不能被 Teams transport 故障反向阻断。这里把桥接调用封成
    fail-soft facade：审批通过/驳回/补件等正式状态变化后尽力回刷原卡；如果
    Teams update/send 失败，只记录日志，不回滚已经提交的审批状态与审计留痕。
    """

    delivery_decision = _prepare_team_bot_result_delivery(
        company_id=company_id,
        ticket_id=ticket_id,
    )
    if delivery_decision is not None and not delivery_decision.should_send:
        return

    try:
        # 中文注释：
        # `approval -> bridge -> draft_cards -> approval_submission_intake -> approval`
        # 会形成模块导入环。这里延迟到真正需要刷新 Teams 卡时再导入 bridge，
        # 保持 application 层的同步入口稳定，同时避免启动阶段因循环依赖失败。
        from keeya_api.teams.approval_card_bridge import (
            refresh_team_bot_approval_card_for_ticket as _refresh_team_bot_approval_card_for_ticket,
        )

        _refresh_team_bot_approval_card_for_ticket(
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if delivery_decision is not None:
            _record_team_bot_result_delivery(
                decision=delivery_decision,
                sent=True,
                error_code=None,
            )
    except Exception:
        if delivery_decision is not None:
            _record_team_bot_result_delivery(
                decision=delivery_decision,
                sent=False,
                error_code="team_bot_refresh_failed",
            )
        logger.warning(
            "approval_team_bot_card_refresh_failed",
            extra={
                "company_id": company_id,
                "ticket_id": ticket_id,
            },
            exc_info=True,
        )


def _prepare_team_bot_result_delivery(
    *,
    company_id: str,
    ticket_id: str,
) -> ApprovalNotificationDeliveryDecision | None:
    # 中文注释：Teams 卡刷新在审批流中也用于普通待审状态同步；只有结果状态才属于
    # PRD 11.9 的“结果通知”，因此这里只为 Teams 来源的补件/驳回/通过写通知日志。
    with get_engine().begin() as connection:
        ticket_row = get_approval_ticket_row(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
        )
        if ticket_row is None:
            return None
        if _string_or_none(ticket_row.get("source_channel")) != "team_bot":
            return None
        event_type = _result_event_type(ticket_row)
        receiver = _string_or_none(ticket_row.get("applicant_id"))
        if event_type is None or receiver is None:
            return None
        return prepare_approval_notification_delivery(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
            event_type=event_type,
            channel="team_bot",
            receiver=receiver,
            summary=_team_bot_result_summary(ticket_row, event_type=event_type),
            source_channel="team_bot",
        )


def _record_team_bot_result_delivery(
    *,
    decision: ApprovalNotificationDeliveryDecision,
    sent: bool,
    error_code: str | None,
) -> None:
    # 中文注释：Teams transport 是审批状态提交后的可降级副作用；成功或失败都只写入
    # 投递日志，不改变 approval ticket 的 canonical 状态。
    with get_engine().begin() as connection:
        record_approval_notification_delivery_result(
            connection,
            decision=decision,
            sent=sent,
            error_code=error_code,
        )


def _result_event_type(ticket_row: Mapping[str, object]) -> str | None:
    status = _string_or_none(ticket_row.get("status"))
    if status is None:
        return None
    return _RESULT_EVENT_TYPES.get(status)


def _team_bot_result_summary(ticket_row: Mapping[str, object], *, event_type: str) -> str:
    ticket_type = _string_or_none(ticket_row.get("ticket_type")) or "approval"
    ticket_id = _string_or_none(ticket_row.get("id")) or "unknown"
    return f"{ticket_type} {event_type} notification for {ticket_id}"


def _string_or_none(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
