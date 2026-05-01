from keeya_teams_bot.approval_draft_card_payload import parse_approval_draft_card_submission


def test_parse_approval_draft_card_submission_accepts_refresh_action() -> None:
    """刷新审批单动作也必须复用同一受控 schema，被 runtime 正确识别。"""

    submission = parse_approval_draft_card_submission(
        {
            "schema": "approval_draft_card_v1",
            "action_type": "approval.refresh_draft",
            "ticket_id": "approval_draft_1",
            "ticket_version": 7,
            "actor_id": "teams-user-1",
        }
    )

    assert submission is not None
    assert submission.action_type == "approval.refresh_draft"
    assert submission.ticket_id == "approval_draft_1"
    assert submission.ticket_version == 7
    assert submission.actor_id == "teams-user-1"
    assert submission.amount_minor is None
    assert submission.purpose_description is None
