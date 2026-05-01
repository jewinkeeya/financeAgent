from __future__ import annotations

from datetime import UTC, datetime

from keeya_api.application.approval_response_mapper import (
    to_approval_ticket_contract,
    to_notification_plans,
)


def test_approval_response_mapper_preserves_ticket_contract_shape() -> None:
    """
    测试说明：
    `approval.py` 拆分后，API 响应 schema 不能因为 helper 迁移而变形。
    这里直接覆盖 mapper 的默认值、类型归一化和 evidence 列表过滤。
    """

    ticket = to_approval_ticket_contract(
        {
            "ticket_id": "approval_ticket_1",
            "company_id": "company_demo",
            "ticket_type": "expense",
            "source_doc_id": "source_file_1",
            "status": "pending_finance",
            "current_node": "finance_review",
            "applicant_id": "user_employee_1",
            "amount_minor": "12050",
            "currency": "EUR",
            "source_channel": "team_bot",
            "evidence_source_file_ids": ["source_file_1", "", None, "source_file_2"],
        }
    )

    assert ticket.model_dump() == {
        "id": "approval_ticket_1",
        "company_id": "company_demo",
        "ticket_type": "expense",
        "source_doc_id": "source_file_1",
        "status": "pending_finance",
        "current_node": "finance_review",
        "applicant_id": "user_employee_1",
        "amount_minor": 12050,
        "currency": "EUR",
        "source_channel": "team_bot",
        "counterparty_name": None,
        "expected_date": None,
        "due_date": None,
        "external_reference": None,
        "evidence_source_file_ids": ["source_file_1", "source_file_2"],
        "matched_transaction_id": None,
        "reconciliation_status": None,
        "match_score": None,
        "match_source": None,
        "manual_payment_ref": None,
    }


def test_approval_notification_mapper_drops_incomplete_items() -> None:
    """
    测试说明：
    notification mapper 被拆出后仍要维持旧逻辑：完整项进入响应，半结构项丢弃。
    这能防止前端三端详情拿到缺 receiver/status 的通知计划后各自分叉处理。
    """

    sent_at = datetime(2026, 4, 19, 8, 0, tzinfo=UTC).isoformat().replace("+00:00", "Z")
    plans = to_notification_plans(
        [
            {
                "notification_id": "approval_notice_1",
                "ticket_id": "approval_ticket_1",
                "event_type": "approval.approved",
                "channel": "team_bot",
                "receiver": "user_employee_1",
                "status": "planned",
                "sent_at": sent_at,
                "summary": "Approval approved.",
            },
            {
                "notification_id": "approval_notice_2",
                "ticket_id": "approval_ticket_1",
                "event_type": "approval.rejected",
                "channel": "team_bot",
                "status": "planned",
                "sent_at": sent_at,
                "summary": "Receiver is missing.",
            },
        ]
    )

    assert len(plans) == 1
    assert plans[0].notification_id == "approval_notice_1"
    assert plans[0].receiver == "user_employee_1"
