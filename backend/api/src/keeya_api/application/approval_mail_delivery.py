"""审批邮件通知 facade。

这个文件只保留审批主流程需要的发送入口和旧测试兼容别名；配置读取、服务商
发送、模板构造、收件人解析已经拆到同目录的 focused modules。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from keeya_api.application.approval_mail_delivery_config import (
    load_aliyun_mail_config,
    load_local_mail_config,
    load_smtp_mail_config,
    read_string_from_config,
)
from keeya_api.application.approval_mail_delivery_recipients import load_receiver_email_map
from keeya_api.application.approval_mail_delivery_sender import (
    AliyunDmMailSenderService,
    MailSenderService,
    SmtpMailSenderService,
    SwitchableMailSenderService,
)
from keeya_api.application.approval_mail_delivery_template import (
    build_approval_mail_body,
    build_approval_mail_subject,
)
from keeya_api.infra.approval_notification_log_store import (
    ApprovalEmailRetryCandidate,
    ApprovalNotificationDeliveryDecision,
    list_due_approval_email_retry_candidates,
    prepare_approval_notification_delivery,
    record_approval_notification_delivery_result,
)
from keeya_api.infra.approval_notify_log_store import record_approval_notify_log
from keeya_api.infra.database import get_engine
from keeya_contracts.shared import ApprovalNotificationPlanContract

logger = logging.getLogger(__name__)

__all__ = [
    "AliyunDmMailSenderService",
    "MailSenderService",
    "SmtpMailSenderService",
    "SwitchableMailSenderService",
    "dispatch_approval_email_notifications",
    "retry_due_approval_email_notifications",
    "send_approval_email_notifications",
]


def dispatch_approval_email_notifications(
    *,
    company_id: str,
    ticket_id: str,
    notifications: Sequence[ApprovalNotificationPlanContract],
) -> None:
    """以不阻塞审批流程的方式调度邮件通知。"""

    # 邮件发送属于“可降级副作用”，必须放在审批事务提交后执行：
    # 1) 先保证审批主状态、日志和规则命中成功落库；
    # 2) 发送失败只记录日志并等待后续 retry tick，不反向回滚审批业务结果。
    # 如果产品未来要求“邮件失败阻塞审批流程”，不能只在这里 raise：应把邮件投递
    # 设计成审批状态机里的强一致步骤，例如先写 mandatory notification outbox 并保持
    # 审批单在待通知状态，待同步发送或 worker 确认 sent 后再提交终态；失败则回滚或
    # 保持待通知状态供人工处理。否则会出现审批已落库但 API 因邮件失败返回错误的半成功。
    try:
        send_approval_email_notifications(
            company_id=company_id,
            notifications=notifications,
        )
    except Exception:
        logger.exception(
            "审批邮件通知调度失败但不阻塞审批流程：company_id=%s, ticket_id=%s",
            company_id,
            ticket_id,
        )


def retry_due_approval_email_notifications(
    *,
    batch_size: int = 100,
    sender: MailSenderService | None = None,
    now: datetime | None = None,
) -> int:
    """重试已经到期的审批邮件失败记录。"""

    effective_now = now or datetime.now(UTC)
    with get_engine().begin() as connection:
        candidates = list_due_approval_email_retry_candidates(
            connection,
            now=effective_now,
            batch_size=batch_size,
        )
    if not candidates:
        return 0

    resolved_sender = sender or SwitchableMailSenderService()
    processed_count = 0
    for company_id in sorted({candidate.company_id for candidate in candidates}):
        company_candidates = [
            candidate for candidate in candidates if candidate.company_id == company_id
        ]
        receiver_ids = sorted({candidate.receiver for candidate in company_candidates})
        try:
            receiver_email_map = load_receiver_email_map(
                company_id=company_id,
                receiver_ids=receiver_ids,
            )
        except Exception:
            logger.exception(
                "审批邮件重试收件人解析失败：company_id=%s，审批流程保持已提交状态",
                company_id,
            )
            for candidate in company_candidates:
                _record_retry_candidate_failure(
                    candidate=candidate,
                    error_code="receiver_lookup_failed",
                    now=effective_now,
                )
                processed_count += 1
            continue

        for candidate in company_candidates:
            plan = _notification_from_retry_candidate(candidate, effective_now)
            decision = _delivery_decision_from_retry_candidate(candidate)
            to_address = receiver_email_map.get(candidate.receiver)
            if to_address is None:
                _record_notify_log(company_id, plan, "skipped", "missing receiver email")
                _record_email_delivery_failure(
                    decision=decision,
                    error_code="receiver_email_missing",
                    now=effective_now,
                )
                processed_count += 1
                continue
            try:
                sent = resolved_sender.send(
                    to_address=to_address,
                    subject=build_approval_mail_subject(plan),
                    html_body=build_approval_mail_body(plan),
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "审批邮件重试发送失败：company_id=%s, receiver=%s",
                    company_id,
                    candidate.receiver,
                )
                _record_notify_log(company_id, plan, "failed", str(exc))
                _record_email_delivery_failure(
                    decision=decision,
                    error_code="mail_sender_exception",
                    now=effective_now,
                )
                processed_count += 1
                continue

            _record_email_delivery_result(
                decision=decision,
                sent=sent,
                error_code=None if sent else "mail_send_failed",
                now=effective_now,
            )
            _record_notify_log(
                company_id,
                plan,
                "sent" if sent else "failed",
                None if sent else "sender returned false",
            )
            processed_count += 1
    return processed_count


def send_approval_email_notifications(
    *,
    company_id: str,
    notifications: Sequence[ApprovalNotificationPlanContract],
    sender: MailSenderService | None = None,
    now: datetime | None = None,
) -> None:
    """发送审批通知中的邮件计划。

    中文说明：
    邮件发送坚持 fail-soft 语义，只处理 `channel == "email"` 的通知计划。
    收件人解析失败或第三方发送失败仅记录日志，不反向阻断已经完成的审批状态推进。
    """

    email_notifications = [item for item in notifications if item.channel == "email"]
    if not email_notifications:
        return

    receiver_ids = sorted(
        {
            item.receiver.strip()
            for item in email_notifications
            if isinstance(item.receiver, str) and item.receiver.strip()
        }
    )
    if not receiver_ids:
        logger.warning("审批邮件发送跳过：通知计划未提供有效 receiver，company_id=%s", company_id)
        for item in email_notifications:
            _record_notify_log(company_id, item, "skipped", "missing receiver")
        return

    try:
        receiver_email_map = load_receiver_email_map(
            company_id=company_id,
            receiver_ids=receiver_ids,
        )
    except Exception:
        logger.exception(
            "审批邮件收件人解析失败：company_id=%s，审批流程保持已提交状态",
            company_id,
        )
        for item in email_notifications:
            _record_notify_log(company_id, item, "failed", "receiver lookup failed")
        return
    if not receiver_email_map:
        logger.warning("审批邮件发送跳过：未解析到任何收件邮箱，company_id=%s", company_id)

    resolved_sender = sender or SwitchableMailSenderService()
    for item in email_notifications:
        receiver_id = item.receiver.strip() if isinstance(item.receiver, str) else ""
        if not receiver_id:
            _record_notify_log(company_id, item, "skipped", "missing receiver")
            continue
        try:
            delivery_decision = _prepare_email_delivery_decision(
                company_id=company_id,
                item=item,
                receiver_id=receiver_id,
                now=now,
            )
        except Exception:
            logger.exception(
                "审批邮件投递决策写入失败：company_id=%s, receiver=%s，审批流程保持已提交状态",
                company_id,
                receiver_id,
            )
            _record_notify_log(company_id, item, "failed", "delivery decision failed")
            continue
        if delivery_decision is None or not delivery_decision.should_send:
            continue
        to_address = receiver_email_map.get(receiver_id)
        if to_address is None:
            logger.warning(
                "审批邮件发送跳过：receiver 未配置邮箱或不在公司成员中，company_id=%s, receiver=%s",
                company_id,
                receiver_id,
            )
            _record_notify_log(company_id, item, "skipped", "missing receiver email")
            _record_email_delivery_failure(
                decision=delivery_decision,
                error_code="receiver_email_missing",
                now=now,
            )
            continue

        try:
            sent = resolved_sender.send(
                to_address=to_address,
                subject=build_approval_mail_subject(item),
                html_body=build_approval_mail_body(item),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "审批邮件发送失败：company_id=%s, receiver=%s",
                company_id,
                receiver_id,
            )
            _record_notify_log(company_id, item, "failed", str(exc))
            _record_email_delivery_failure(
                decision=delivery_decision,
                error_code="mail_sender_exception",
                now=now,
            )
            continue

        _record_email_delivery_result(
            decision=delivery_decision,
            sent=sent,
            error_code=None if sent else "mail_send_failed",
            now=now,
        )
        _record_notify_log(
            company_id,
            item,
            "sent" if sent else "failed",
            None if sent else "sender returned false",
        )


def _record_notify_log(
    company_id: str,
    item: ApprovalNotificationPlanContract,
    status_value: str,
    error_message: str | None,
) -> None:
    # 中文注释：远程版本已经有独立 approval_notify_log；本地可重试投递日志保留在
    # notification_logs。这里兼容写入轻量结果表，避免旧测试和审计查询断层。
    try:
        with get_engine().begin() as connection:
            record_approval_notify_log(
                connection,
                company_id=company_id,
                notification=item,
                status=status_value,
                error_message=error_message,
            )
    except Exception:
        logger.exception(
            "审批通知日志写入失败：company_id=%s, ticket_id=%s",
            company_id,
            item.ticket_id,
        )


def _prepare_email_delivery_decision(
    *,
    company_id: str,
    item: ApprovalNotificationPlanContract,
    receiver_id: str,
    now: datetime | None,
):
    # 中文注释：审批结果通知发送前先落队列态日志，确保后续 sender 失败、
    # receiver 缺失或进程恢复时，都能用同一 dedupe_key 追踪与重试。
    with get_engine().begin() as connection:
        return prepare_approval_notification_delivery(
            connection,
            company_id=company_id,
            ticket_id=item.ticket_id,
            event_type=item.event_type,
            channel="email",
            receiver=receiver_id,
            summary=item.summary,
            source_channel="approval_service",
            notification_id=item.notification_id,
            created_at=now,
        )


def _record_email_delivery_result(
    *,
    decision,
    sent: bool,
    error_code: str | None,
    now: datetime | None,
) -> None:
    # 中文注释：投递结果与审批事务解耦，失败只进入 notification_logs，并由
    # `approval_notification_log_store` 的退避窗口控制后续最多两次重试。
    # 不反向改变审批单状态，也不让用户动作因为外部邮件通道失败而回滚。
    with get_engine().begin() as connection:
        record_approval_notification_delivery_result(
            connection,
            decision=decision,
            sent=sent,
            error_code=error_code,
            created_at=now,
        )


def _record_email_delivery_failure(
    *,
    decision,
    error_code: str,
    now: datetime | None,
) -> None:
    _record_email_delivery_result(
        decision=decision,
        sent=False,
        error_code=error_code,
        now=now,
    )


def _record_retry_candidate_failure(
    *,
    candidate: ApprovalEmailRetryCandidate,
    error_code: str,
    now: datetime,
) -> None:
    _record_email_delivery_failure(
        decision=_delivery_decision_from_retry_candidate(candidate),
        error_code=error_code,
        now=now,
    )


def _delivery_decision_from_retry_candidate(
    candidate: ApprovalEmailRetryCandidate,
) -> ApprovalNotificationDeliveryDecision:
    return ApprovalNotificationDeliveryDecision(
        notification_id=candidate.notification_id,
        dedupe_key=candidate.dedupe_key,
        should_send=True,
        latest_status="failed",
        retry_count=max(candidate.latest_attempt - 1, 0),
    )


def _notification_from_retry_candidate(
    candidate: ApprovalEmailRetryCandidate,
    now: datetime,
) -> ApprovalNotificationPlanContract:
    return ApprovalNotificationPlanContract(
        notification_id=candidate.notification_id,
        ticket_id=candidate.ticket_id,
        event_type=candidate.event_type,
        channel="email",
        receiver=candidate.receiver,
        status="queued",
        retry_count=max(candidate.latest_attempt - 1, 0),
        sent_at=_isoformat_z(now),
        summary=candidate.summary,
        ticket_type=candidate.ticket_type,
        amount_minor=candidate.amount_minor,
        currency=candidate.currency or "EUR",
        current_status=candidate.current_status,
        next_action=_next_action_for_event(candidate.event_type),
    )


def _next_action_for_event(event_type: str) -> str:
    if event_type == "approval.pending_supplemental":
        return "submit_supplemental_material"
    if event_type == "approval.rejected":
        return "review_rejection"
    if event_type in {
        "approval.pending_department_head",
        "approval.pending_finance",
        "approval.pending_owner",
    }:
        return "review_approval_request"
    return "review_approval_status"


def _isoformat_z(value: datetime) -> str:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# 旧单元测试和人工 smoke 会直接读取这些 private 名称。这里保留薄别名，
# 避免拆分邮件模块时扩大调用方改动面。
_load_local_mail_config = load_local_mail_config
_read_string_from_config = read_string_from_config
_load_aliyun_mail_config = load_aliyun_mail_config
_load_smtp_mail_config = load_smtp_mail_config
_build_approval_mail_subject = build_approval_mail_subject
_build_approval_mail_body = build_approval_mail_body
