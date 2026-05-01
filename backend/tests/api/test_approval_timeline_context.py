from keeya_api.application.approval_timeline_context import build_timeline_actor_labels


def test_build_timeline_actor_labels_maps_applicant_and_reviewers_by_step() -> None:
    # 中文注释：审批时间线需要把“谁提交、谁审批”投影成 step -> actor 的稳定结构，
    # 这样前端才能在不改共享 contract 的前提下展示人名，而不是继续只剩时间点。
    labels = build_timeline_actor_labels(
        ticket={
            "status": "pending_finance",
            "applicant_id": "user_applicant_1",
        },
        action_logs=[
            {
                "node_code": "department_review",
                "action": "approval.submit",
                "approver_id": "user_applicant_1",
            },
            {
                "node_code": "department_review",
                "action": "approval.approve",
                "approver_id": "user_department_head_1",
            },
        ],
        applicant_label="Alice Applicant",
        user_labels_by_id={
            "user_applicant_1": "Alice Applicant",
            "user_department_head_1": "Daniel Department",
        },
    )

    assert labels == {
        "submitted": "Alice Applicant",
        "department_review": "Daniel Department",
    }


def test_build_timeline_actor_labels_keeps_terminal_actor_on_finished_step() -> None:
    # 中文注释：终态 finished 不是一个抽象终点，必须能追到最后执行动作的人，
    # 否则 approved / rejected / closed 之后的审计追溯会只剩状态，没有 actor。
    labels = build_timeline_actor_labels(
        ticket={
            "status": "approved",
            "applicant_id": "user_applicant_1",
        },
        action_logs=[
            {
                "node_code": "finance_review",
                "action": "approval.approve",
                "approver_id": "user_finance_1",
            }
        ],
        applicant_label="Alice Applicant",
        user_labels_by_id={"user_finance_1": "Fiona Finance"},
    )

    assert labels["submitted"] == "Alice Applicant"
    assert labels["finance_review"] == "Fiona Finance"
    assert labels["finished"] == "Fiona Finance"
