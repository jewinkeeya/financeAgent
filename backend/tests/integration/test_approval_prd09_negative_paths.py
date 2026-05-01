"""审批 -> PRD09 -> posting 的负向与幂等集成矩阵。

中文说明：
本文件覆盖 draft 未提交、pending、rejected、跨租户、版本过期和重复
dedupe 六条场景。测试重点是 fail-closed：非 approved 状态不得进入 PRD09，
跨租户不得泄露或产生副作用，版本冲突不得推进审批，重复 replay 不得制造
重复 PRD09 job 或重复 journal。
"""

from __future__ import annotations

from tests.integration.conftest import (
    OTHER_COMPANY_ID,
    OTHER_FINANCE_HEADERS,
    ApprovalPostingIntegrationContext,
    approval_action_count,
    downstream_jobs,
    journal_counts,
)


def test_draft_not_submitted_is_blocked_from_prd09_and_posting(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """矩阵 #2 draft 未提交：草稿只属于申请人确认阶段，不得进入 PRD09/posting。"""

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_draft_invoice",
        invoice_id="invoice_e2e_draft",
    )
    ticket_id = ctx.create_draft(source_file_id="file_e2e_draft_invoice")

    intake = ctx.create_prd09_intake(ticket_id)
    assert intake.accepted is False
    assert intake.reason_code == "prd09_intake.approval_not_approved"
    assert downstream_jobs(ticket_id) == []

    prepare = ctx.prepare_posting(ticket_id)
    assert prepare.status_code != 200 or prepare.json()["prepared_events"] == []
    run = ctx.run_posting(ticket_id)
    assert run.status_code != 200
    assert journal_counts() == (0, 0)


def test_pending_approval_is_blocked_from_prd09_and_posting_side_effects(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """矩阵 #3 pending：已提交但未 approved 的审批单不能提前变成 PRD09 输入。"""

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_pending_invoice",
        invoice_id="invoice_e2e_pending",
    )
    ticket_id = ctx.create_draft(source_file_id="file_e2e_pending_invoice")
    submitted = ctx.submit_draft(ticket_id)
    assert submitted["ticket"]["status"] == "pending_department_head"

    intake = ctx.create_prd09_intake(ticket_id)
    assert intake.accepted is False
    assert intake.reason_code == "prd09_intake.approval_not_approved"
    assert downstream_jobs(ticket_id) == []

    run = ctx.run_posting(ticket_id)
    assert run.status_code != 200
    assert journal_counts() == (0, 0)


def test_rejected_approval_keeps_audit_but_never_enters_prd09_or_posting(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """矩阵 #4 rejected：驳回要保留审计日志，但不能进入下游消费口径。"""

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_rejected_invoice",
        invoice_id="invoice_e2e_rejected",
    )
    ticket_id = ctx.create_draft(source_file_id="file_e2e_rejected_invoice")
    ctx.submit_draft(ticket_id)
    rejected = ctx.reject_at_department(ticket_id)
    assert rejected["ticket"]["status"] == "rejected"

    intake = ctx.create_prd09_intake(ticket_id)
    assert intake.accepted is False
    assert intake.reason_code == "prd09_intake.approval_not_approved"
    assert downstream_jobs(ticket_id) == []
    assert approval_action_count(ticket_id) >= 1

    run = ctx.run_posting(ticket_id)
    assert run.status_code != 200
    assert journal_counts() == (0, 0)


def test_cross_tenant_prd09_and_posting_access_fails_closed(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """矩阵 #5 跨租户：company B 不得读取或消费 company A 的审批单。"""

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_cross_tenant_invoice",
        invoice_id="invoice_e2e_cross_tenant",
    )
    ticket_id = ctx.create_draft(source_file_id="file_e2e_cross_tenant_invoice")
    ctx.submit_draft(ticket_id)
    ctx.approve_expense_to_final(ticket_id)
    existing_company_jobs = downstream_jobs(ticket_id)

    wrong_company_intake = ctx.create_prd09_intake(ticket_id, company_id=OTHER_COMPANY_ID)
    assert wrong_company_intake.accepted is False
    assert wrong_company_intake.reason_code == "prd09_intake.approval_ticket_not_found"
    assert wrong_company_intake.downstream_job_ids == ()
    assert downstream_jobs(ticket_id) == existing_company_jobs

    wrong_company_prepare = ctx.prepare_posting(
        ticket_id,
        headers=OTHER_FINANCE_HEADERS,
        company_id=OTHER_COMPANY_ID,
    )
    assert wrong_company_prepare.status_code in {403, 404}
    assert journal_counts() == (0, 0)


def test_stale_ticket_version_submit_fails_without_downstream_side_effects(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """
    矩阵 #6 stale job_version：
    当前审批卡动作使用 `ticket_version` 做并发保护；过期版本必须 409，
    且不能产生 PRD09 job 或 journal side effect。
    """

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_stale_version_invoice",
        invoice_id="invoice_e2e_stale_version",
    )
    ticket_id = ctx.create_draft(source_file_id="file_e2e_stale_version_invoice")

    stale_response = ctx.client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers={"X-Keeya-Session-Id": "teams:chat:employee-session"},
        json={"ticket_version": 0},
    )

    assert stale_response.status_code == 409
    assert stale_response.json()["detail"]["reason_code"] == "approval_ticket_version_conflict"
    assert downstream_jobs(ticket_id) == []
    assert journal_counts() == (0, 0)


def test_duplicate_prd09_and_posting_replay_are_deduped(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """
    矩阵 #7 duplicate dedupe：
    approved 后重复 PRD09 intake 应返回同一个 downstream job；posting run replay
    应返回同一批 posted_entry_ids，不能重复写 journal。
    """

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_duplicate_invoice",
        invoice_id="invoice_e2e_duplicate",
    )
    ticket_id = ctx.create_draft(
        source_file_id="file_e2e_duplicate_invoice",
        approval_request_instance_id="duplicate-e2e",
    )
    ctx.submit_draft(ticket_id)
    ctx.approve_expense_to_final(ticket_id)

    first_intake = ctx.create_prd09_intake(ticket_id)
    second_intake = ctx.create_prd09_intake(ticket_id)
    assert first_intake.accepted is True
    assert second_intake.accepted is True
    assert first_intake.downstream_job_ids == second_intake.downstream_job_ids
    assert len(downstream_jobs(ticket_id)) == 1

    ctx.seed_posting_truth(ticket_id)
    first_run = ctx.run_posting(ticket_id)
    second_run = ctx.run_posting(ticket_id)
    assert first_run.status_code == 200
    assert second_run.status_code == 200
    assert first_run.json()["posted_entry_ids"] == second_run.json()["posted_entry_ids"]
    assert journal_counts() == (2, 4)
