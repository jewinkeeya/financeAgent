from __future__ import annotations

from html import escape

from keeya_contracts.shared import ApprovalNotificationPlanContract


def build_approval_mail_subject(item: ApprovalNotificationPlanContract) -> str:
    """构造审批邮件主题，保持服务商切换时的统一标题格式。"""

    title = event_title(item.event_type, item.locale)
    prefix = "Notification d'approbation" if _is_french(item.locale) else "Approval notification"
    return f"[{prefix}][{title}] {item.ticket_id}"


def build_approval_mail_body(item: ApprovalNotificationPlanContract) -> str:
    """构造审批邮件 HTML 正文。

    正文覆盖 PRD11.9 的最小通知字段，但不复制凭证全文。
    """

    summary = escape(item.summary)
    ticket_id = escape(item.ticket_id)
    ticket_type = escape(_ticket_type_label(item.ticket_type, item.locale))
    amount = escape(_format_amount(item.amount_minor, item.currency))
    current_status = escape(item.current_status or item.status)
    handler = escape(item.handler_id or "system")
    handled_at = escape(item.handled_at or item.sent_at)
    next_action = escape(_next_action_label(item.next_action, item.locale))
    receiver = escape(item.receiver)
    transfer_hint = ""
    if item.event_type == "approval.approved" and item.ticket_type == "external_service_purchase":
        if _is_french(item.locale):
            transfer_hint = (
                "<p><strong>Étape suivante :</strong> "
                "Veuillez effectuer le virement selon la politique de l'entreprise.</p>"
            )
        else:
            transfer_hint = (
                "<p><strong>Next step:</strong> "
                "Please complete the fund transfer according to company policy.</p>"
            )
    title = (
        "Notification d'approbation Keeya"
        if _is_french(item.locale)
        else "Keeya approval notification"
    )
    return (
        f"<h3>{title}</h3>"
        f"<p><strong>Ticket ID:</strong> {ticket_id}</p>"
        f"<p><strong>Request type:</strong> {ticket_type}</p>"
        f"<p><strong>Amount:</strong> {amount}</p>"
        f"<p><strong>Current status:</strong> {current_status}</p>"
        f"<p><strong>Handler:</strong> {handler}</p>"
        f"<p><strong>Handled at:</strong> {handled_at}</p>"
        f"<p><strong>Next action:</strong> {next_action}</p>"
        f"<p><strong>Receiver:</strong> {receiver}</p>"
        f"<p><strong>Summary:</strong> {summary}</p>"
        f"{transfer_hint}"
    )


def event_title(event_type: str, locale: str | None = None) -> str:
    if _is_french(locale):
        if event_type == "approval.approved":
            return "Approuvé"
        if event_type == "approval.rejected":
            return "Rejeté"
        if event_type == "approval.pending_supplemental":
            return "Pièces complémentaires requises"
        if event_type in {
            "approval.pending_department_head",
            "approval.pending_finance",
            "approval.pending_owner",
        }:
            return "Action requise"
        return "Mise à jour"
    if event_type == "approval.approved":
        return "Approved"
    if event_type == "approval.rejected":
        return "Rejected"
    if event_type == "approval.pending_supplemental":
        return "Supplement required"
    if event_type in {
        "approval.pending_department_head",
        "approval.pending_finance",
        "approval.pending_owner",
    }:
        return "Action required"
    return "Status update"


def _format_amount(amount_minor: int | None, currency: str | None) -> str:
    if amount_minor is None:
        return "N/A"
    return f"{amount_minor / 100:.2f} {currency or 'EUR'}"


def _ticket_type_label(ticket_type: str | None, locale: str | None) -> str:
    if ticket_type == "external_service_purchase":
        return "Achat de service externe" if _is_french(locale) else "External service purchase"
    return "Remboursement" if _is_french(locale) else "Expense reimbursement"


def _next_action_label(next_action: str | None, locale: str | None) -> str:
    labels = {
        "complete_fund_transfer": (
            "Effectuer le virement selon la politique de l'entreprise"
            if _is_french(locale)
            else "Complete the fund transfer according to company policy"
        ),
        "provide_supplemental_material": (
            "Fournir les pièces complémentaires"
            if _is_french(locale)
            else "Provide supplemental material"
        ),
        "review_rejection": "Examiner le rejet" if _is_french(locale) else "Review rejection",
        "review_approval_request": (
            "Examiner la demande d'approbation"
            if _is_french(locale)
            else "Review the approval request"
        ),
    }
    fallback = "Consulter le statut" if _is_french(locale) else "Review status"
    return labels.get(next_action or "", fallback)


def _is_french(locale: str | None) -> bool:
    return isinstance(locale, str) and locale.lower().startswith("fr")
