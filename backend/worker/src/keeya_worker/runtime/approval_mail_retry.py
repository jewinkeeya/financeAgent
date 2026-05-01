from __future__ import annotations

import logging
from datetime import UTC, datetime

from keeya_api.application.approval_mail_delivery import retry_due_approval_email_notifications

logger = logging.getLogger(__name__)


def process_approval_mail_retry_tick(
    *,
    now: datetime | None = None,
    batch_size: int = 100,
) -> int:
    """执行一轮审批邮件失败重试。"""

    effective_now = now or datetime.now(UTC)
    # 审批邮件重试是周期能力，不是持久化业务 job executor：失败邮件已经落在
    # notification_logs 中，tick 只捞取到达 5 分钟/30 分钟退避窗口的记录并再试一次。
    # 发送失败最多只追加到第三次 attempt（首次 + 两次重试），不会阻塞审批主流程。
    processed_count = retry_due_approval_email_notifications(
        now=effective_now,
        batch_size=batch_size,
    )
    logger.info("approval_mail_retry_tick processed=%s", processed_count)
    return processed_count
