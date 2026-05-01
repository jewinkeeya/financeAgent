from __future__ import annotations

import pytest

from keeya_api.application.approval_state_machine import (
    APPROVAL_ACTION_EVENTS,
    APPROVAL_ACTION_STATES,
    ApprovalStateTransitionError,
    InvalidApprovalTransition,
    apply_approval_action_transition,
    apply_approval_transition,
)


def test_approval_state_machine_records_required_audit_fields() -> None:
    """审批状态机迁移必须稳定记录 reason_code、actor_id 与 channel。"""

    result = apply_approval_transition(
        current_state="pending",
        action="start_review",
        actor_id="user_finance_1",
        channel="team_bot",
        reason_code="finance_review_started",
    )

    assert result.from_state == "pending"
    assert result.to_state == "under_review"
    assert result.audit == {
        "from": "pending",
        "to": "under_review",
        "action": "start_review",
        "reason_code": "finance_review_started",
        "actor_id": "user_finance_1",
        "channel": "team_bot",
    }


@pytest.mark.parametrize(
    ("action", "to_state"),
    [
        ("approve", "approved"),
        ("reject", "rejected"),
        ("request_more_info", "needs_more_info"),
    ],
)
def test_approval_state_machine_under_review_terminal_transitions(
    action: str,
    to_state: str,
) -> None:
    """under_review 只能进入 approved/rejected/needs_more_info 三类决策态。"""

    result = apply_approval_transition(
        current_state="under_review",
        action=action,
        actor_id="user_finance_1",
        channel="team_bot",
        reason_code=f"approval_{action}",
        missing_items=["receipt", "amount", "evidence"] if action == "request_more_info" else None,
    )

    assert result.to_state == to_state


def test_request_more_info_requires_structured_missing_items() -> None:
    """退回补件必须至少能说明票据、金额和凭据三类缺口。"""

    with pytest.raises(ApprovalStateTransitionError) as exc_info:
        apply_approval_transition(
            current_state="under_review",
            action="request_more_info",
            actor_id="user_finance_1",
            channel="team_bot",
            reason_code="missing_material",
            missing_items=["receipt"],
        )

    assert exc_info.value.reason_code == "approval_missing_items_incomplete"


def test_needs_more_info_blocks_approve_until_supplement_completes() -> None:
    """补件态不能直接 approve，必须先通过 supplement_complete 回流 pending。"""

    with pytest.raises(ApprovalStateTransitionError) as exc_info:
        apply_approval_transition(
            current_state="needs_more_info",
            action="approve",
            actor_id="user_finance_1",
            channel="team_bot",
            reason_code="premature_approve",
        )

    assert exc_info.value.reason_code == "approval_transition_not_allowed"

    result = apply_approval_transition(
        current_state="needs_more_info",
        action="supplement_complete",
        actor_id="user_employee_1",
        channel="team_bot",
        reason_code="supplement_received",
    )

    assert result.to_state == "pending"


_EXPECTED_ACTION_MATRIX: dict[tuple[str, str], str | None] = {
    ("PENDING", "approve"): "APPROVED",
    ("PENDING", "reject"): "REJECTED",
    ("PENDING", "delegate"): "ESCALATED",
    ("PENDING", "timeout"): "EXPIRED",
    ("PENDING", "withdraw"): "WITHDRAWN",
    ("PENDING", "system_override"): "APPROVING",
    ("APPROVING", "approve"): "APPROVED",
    ("APPROVING", "reject"): "REJECTED",
    ("APPROVING", "delegate"): "ESCALATED",
    ("APPROVING", "timeout"): "EXPIRED",
    ("APPROVING", "withdraw"): "WITHDRAWN",
    ("APPROVING", "system_override"): "APPROVING",
    ("APPROVED", "approve"): None,
    ("APPROVED", "reject"): None,
    ("APPROVED", "delegate"): None,
    ("APPROVED", "timeout"): None,
    ("APPROVED", "withdraw"): None,
    ("APPROVED", "system_override"): "APPROVING",
    ("REJECTED", "approve"): None,
    ("REJECTED", "reject"): None,
    ("REJECTED", "delegate"): None,
    ("REJECTED", "timeout"): None,
    ("REJECTED", "withdraw"): None,
    ("REJECTED", "system_override"): "APPROVING",
    ("ESCALATED", "approve"): "APPROVED",
    ("ESCALATED", "reject"): "REJECTED",
    ("ESCALATED", "delegate"): None,
    ("ESCALATED", "timeout"): "EXPIRED",
    ("ESCALATED", "withdraw"): "WITHDRAWN",
    ("ESCALATED", "system_override"): "APPROVING",
    ("EXPIRED", "approve"): None,
    ("EXPIRED", "reject"): None,
    ("EXPIRED", "delegate"): None,
    ("EXPIRED", "timeout"): None,
    ("EXPIRED", "withdraw"): None,
    ("EXPIRED", "system_override"): "APPROVING",
    ("WITHDRAWN", "approve"): None,
    ("WITHDRAWN", "reject"): None,
    ("WITHDRAWN", "delegate"): None,
    ("WITHDRAWN", "timeout"): None,
    ("WITHDRAWN", "withdraw"): None,
    ("WITHDRAWN", "system_override"): "APPROVING",
}


def test_approval_action_state_machine_declares_requested_full_matrix() -> None:
    """本地 approval action 矩阵必须精确覆盖 7 状态 x 6 事件。"""

    assert APPROVAL_ACTION_STATES == (
        "PENDING",
        "APPROVING",
        "APPROVED",
        "REJECTED",
        "ESCALATED",
        "EXPIRED",
        "WITHDRAWN",
    )
    assert APPROVAL_ACTION_EVENTS == (
        "approve",
        "reject",
        "delegate",
        "timeout",
        "withdraw",
        "system_override",
    )
    assert set(_EXPECTED_ACTION_MATRIX) == {
        (state, event) for state in APPROVAL_ACTION_STATES for event in APPROVAL_ACTION_EVENTS
    }


@pytest.mark.parametrize(
    ("state", "event", "expected_state"),
    [
        (state, event, _EXPECTED_ACTION_MATRIX[(state, event)])
        for state in (
            "PENDING",
            "APPROVING",
            "APPROVED",
            "REJECTED",
            "ESCALATED",
            "EXPIRED",
            "WITHDRAWN",
        )
        for event in (
            "approve",
            "reject",
            "delegate",
            "timeout",
            "withdraw",
            "system_override",
        )
    ],
)
def test_approval_action_state_machine_full_matrix_transitions(
    state: str,
    event: str,
    expected_state: str | None,
) -> None:
    """每一个 state x event 单元都必须显式成功或抛结构化非法迁移。"""

    if expected_state is None:
        with pytest.raises(InvalidApprovalTransition) as exc_info:
            apply_approval_action_transition(
                current_state=state,
                event=event,
                actor_id="user_finance_1",
                channel="team_bot",
                reason_code=f"matrix_{state.lower()}_{event}",
            )
        assert exc_info.value.reason_code == "approval_transition_not_allowed"
        assert exc_info.value.details == {"from_state": state, "event": event}
        return

    result = apply_approval_action_transition(
        current_state=state.lower(),
        event=event,
        actor_id="user_finance_1",
        channel="team_bot",
        reason_code=f"matrix_{state.lower()}_{event}",
    )

    assert result.from_state == state
    assert result.to_state == expected_state
    assert result.event == event
    assert result.audit == {
        "from": state,
        "to": expected_state,
        "event": event,
        "reason_code": f"matrix_{state.lower()}_{event}",
        "actor_id": "user_finance_1",
        "channel": "team_bot",
    }


def test_approval_action_state_machine_rejects_unknown_state_and_event() -> None:
    """未知状态或事件必须 fail closed，不能被归一成有效迁移。"""

    with pytest.raises(InvalidApprovalTransition) as state_error:
        apply_approval_action_transition(
            current_state="pending_owner",
            event="approve",
            actor_id="user_finance_1",
            channel="team_bot",
            reason_code="bad_state",
        )
    assert state_error.value.reason_code == "approval_state_unknown"

    with pytest.raises(InvalidApprovalTransition) as event_error:
        apply_approval_action_transition(
            current_state="PENDING",
            event="request_more_info",
            actor_id="user_finance_1",
            channel="team_bot",
            reason_code="bad_event",
        )
    assert event_error.value.reason_code == "approval_event_unknown"
