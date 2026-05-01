"""审批通知发送日志存储。"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.engine import Connection

from keeya_contracts.shared import ApprovalNotificationPlanContract
from migrations.schema import approval_notify_log


def record_approval_notify_log(
    connection: Connection,
    *,
    company_id: str,
    notification: ApprovalNotificationPlanContract,
    status: str,
    error_message: str | None = None,
) -> None:
    """记录审批通知投递结果。"""

    # 旧环境可能尚未执行 schema 初始化；写日志前用 checkfirst 补表，不反向影响审批主事务。
    approval_notify_log.create(connection, checkfirst=True)
    connection.execute(
        approval_notify_log.insert().values(
            id=f"approval_notify:{uuid4()}",
            company_id=company_id,
            ticket_id=notification.ticket_id,
            notify_type=notification.event_type,
            channel=notification.channel,
            receiver=notification.receiver,
            status=status,
            sent_at=_parse_sent_at(notification.sent_at),
            retry_count=notification.retry_count,
            error_message=error_message,
            created_at=datetime.now(UTC),
        )
    )


def _parse_sent_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
