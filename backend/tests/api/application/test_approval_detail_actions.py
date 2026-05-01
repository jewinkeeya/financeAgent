from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from keeya_api.application.approval_detail_actions import build_detail_action_context
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole


def _auth(
    *,
    role: AppRole,
    allowed_actions: list[str],
    actor_id: str = "user_actor_1",
) -> AuthContext:
    return cast(
        AuthContext,
        SimpleNamespace(
            actor_id=actor_id,
            allowed_actions=allowed_actions,
            role=role,
            user_id=actor_id,
        ),
    )


def test_finance_pending_node_exposes_decision_actions_in_canonical_order() -> None:
    """
    测试说明：
    后端 detail actions 必须和审批状态机当前节点一致，前端只消费这个集合。
    """

    context = build_detail_action_context(
        ticket={"status": "pending_finance", "current_node": "finance_review"},
        auth_context=_auth(
            role=AppRole.FINANCE,
            allowed_actions=["approval.approve", "approval.return", "approval.reject"],
        ),
    )

    assert context["available_actions"] == [
        "approval.approve",
        "approval.request_more_info",
        "approval.reject",
    ]


def test_department_head_pending_node_exposes_decision_actions() -> None:
    """
    测试说明：
    部门负责人节点必须使用 pending_department_head 状态暴露审批动作。
    """

    context = build_detail_action_context(
        ticket={"status": "pending_department_head", "current_node": "department_review"},
        auth_context=_auth(
            role=AppRole.DEPARTMENT_HEAD,
            allowed_actions=["approval.approve", "approval.return", "approval.reject"],
        ),
    )

    assert context["available_actions"] == [
        "approval.approve",
        "approval.request_more_info",
        "approval.reject",
    ]


def test_department_head_node_with_finance_status_hides_decision_actions() -> None:
    """
    测试说明：
    pending_finance 不能和 department_review 混用，错配时不暴露任何审批动作。
    """

    context = build_detail_action_context(
        ticket={"status": "pending_finance", "current_node": "department_review"},
        auth_context=_auth(
            role=AppRole.DEPARTMENT_HEAD,
            allowed_actions=["approval.approve", "approval.return", "approval.reject"],
        ),
    )

    assert context["available_actions"] == []
    assert context["action_token_valid"] is False


def test_pending_supplemental_hides_decision_actions() -> None:
    """
    测试说明：
    补件中状态必须阻断后续 approve/reject/request_more_info 展示。
    """

    context = build_detail_action_context(
        ticket={"status": "pending_supplemental", "current_node": "applicant_supplement"},
        auth_context=_auth(
            role=AppRole.FINANCE,
            allowed_actions=["approval.approve", "approval.return", "approval.reject"],
        ),
    )

    assert context["available_actions"] == []
    assert context["action_token_valid"] is False


def test_pending_supplemental_exposes_close_for_applicant() -> None:
    """退回申请人后，详情页只向申请人暴露关闭入口，不暴露审批决策。"""

    context = build_detail_action_context(
        ticket={
            "applicant_id": "user_employee_1",
            "current_node": "applicant_supplement",
            "status": "pending_supplemental",
        },
        auth_context=_auth(
            actor_id="user_employee_1",
            allowed_actions=["expense.supplement"],
            role=AppRole.EMPLOYEE,
        ),
    )

    assert context["available_actions"] == ["approval.close"]
    assert context["action_token_valid"] is True


def test_owner_node_does_not_expose_request_more_info() -> None:
    """
    测试说明：
    owner_review 节点只允许 owner approve/reject；补件退回仍由 finance 节点处理。
    """

    context = build_detail_action_context(
        ticket={"status": "pending_owner", "current_node": "owner_review"},
        auth_context=_auth(
            role=AppRole.OWNER,
            allowed_actions=["approval.approve", "approval.return", "approval.reject"],
        ),
    )

    assert context["available_actions"] == ["approval.approve", "approval.reject"]


def test_terminal_status_exposes_only_backend_close_when_allowed() -> None:
    """
    测试说明：
    terminal 审批单不再展示决策动作；close 也必须由后端权限判断。
    """

    context = build_detail_action_context(
        ticket={"status": "approved", "current_node": None},
        auth_context=_auth(
            role=AppRole.FINANCE,
            allowed_actions=[
                "approval.approve",
                "approval.return",
                "approval.reject",
                "approval.close",
            ],
        ),
    )

    assert context["available_actions"] == ["approval.close"]
