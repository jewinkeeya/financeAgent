"""审批 approved 后进入 PRD09 与 posting 的正向集成矩阵。

中文说明：
本文件覆盖 merge-plan 中的 happy path 与 pending -> approved 转换两条主链路。
审批状态通过现有 HTTP API 推进；PRD09 使用既有
`create_approved_approval_prd09_intake` helper；posting 只走
`/api/posting/prepare` 与 `/api/posting/run`。测试不会直接 seed
`journal_entries` / `journal_lines`，以确保 journal 证据来自正式 posting path。
"""

from __future__ import annotations

from tests.integration.conftest import (
    ApprovalPostingIntegrationContext,
    downstream_jobs,
    journal_counts,
    ocr_task_evidence,
)


def test_happy_path_approval_prd09_intake_and_posting_run_writes_journal(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """
    矩阵 #1 happy：
    fake invoice OCR PASS -> draft -> submit -> department/finance approved ->
    approval-scoped PRD09 intake -> posting prepare/run。

    中文风险边界：
    fixture 只 seed OCR confirmed evidence 与 posting 前置真相；最终正式分录必须
    由 `/api/posting/run` 生成。若这里出现 journal 预置行，说明测试绕过了
    posting 真实路径，应视为回归。
    """

    ctx = approval_posting_e2e
    ctx.seed_uploaded_invoice_source_file(source_file_id="file_e2e_happy_invoice")
    ocr_job_id = ctx.run_fake_invoice_ocr("file_e2e_happy_invoice")
    assert ocr_task_evidence(ocr_job_id) == {
        "task_state": "succeeded",
        "verification_status": "PASS",
        "check_statuses": ["PASS"],
    }
    ticket_id = ctx.create_draft(source_file_id="file_e2e_happy_invoice")

    assert journal_counts() == (0, 0)
    assert downstream_jobs(ticket_id) == []

    submitted = ctx.submit_draft(ticket_id)
    assert submitted["ticket"]["status"] == "pending_department_head"
    approved = ctx.approve_expense_to_final(ticket_id)
    assert approved["ticket"]["status"] == "approved"

    intake = ctx.create_prd09_intake(ticket_id)
    assert intake.accepted is True
    downstream = downstream_jobs(ticket_id)
    assert len(downstream) == 1
    assert set(intake.downstream_job_ids) == {str(downstream[0]["id"])}

    ctx.seed_posting_truth(ticket_id)
    prepared = ctx.prepare_posting(ticket_id)
    assert prepared.status_code == 200
    prepared_payload = prepared.json()
    assert prepared_payload["posting_status"] == "pending_posting"
    assert [event["event_type"] for event in prepared_payload["prepared_events"]] == [
        "expense_recognition",
        "supplier_settlement",
    ]
    assert prepared_payload["skipped_reason_codes"] == []

    posted = ctx.run_posting(ticket_id)
    assert posted.status_code == 200
    posted_payload = posted.json()
    assert posted_payload["posting_status"] == "posted"
    assert len(posted_payload["posted_entry_ids"]) == 2
    assert journal_counts() == (2, 4)


def test_pending_ticket_blocks_prd09_then_approved_ticket_becomes_posting_ready(
    approval_posting_e2e: ApprovalPostingIntegrationContext,
) -> None:
    """
    矩阵 #8 pending -> approved：
    同一张审批单在 pending 阶段必须被 PRD09 approved guard 阻断；通过部门与
    财务审批进入 approved 后，才允许生成 approval-scoped intake，并在补齐
    分类/清账前置真相后进入 posting ready/run。
    """

    ctx = approval_posting_e2e
    ctx.seed_confirmed_invoice(
        source_file_id="file_e2e_pending_then_approved_invoice",
        invoice_id="invoice_e2e_pending_then_approved",
    )
    ticket_id = ctx.create_draft(source_file_id="file_e2e_pending_then_approved_invoice")
    submitted = ctx.submit_draft(ticket_id)
    assert submitted["ticket"]["status"] == "pending_department_head"

    pending_intake = ctx.create_prd09_intake(ticket_id)
    assert pending_intake.accepted is False
    assert pending_intake.reason_code == "prd09_intake.approval_not_approved"
    assert downstream_jobs(ticket_id) == []

    approved = ctx.approve_expense_to_final(ticket_id)
    assert approved["ticket"]["status"] == "approved"
    approved_intake = ctx.create_prd09_intake(ticket_id)
    assert approved_intake.accepted is True
    assert len(downstream_jobs(ticket_id)) == 1

    ctx.seed_posting_truth(ticket_id)
    prepared = ctx.prepare_posting(ticket_id)
    assert prepared.status_code == 200
    assert prepared.json()["skipped_reason_codes"] == []

    posted = ctx.run_posting(ticket_id)
    assert posted.status_code == 200
    assert posted.json()["posting_status"] == "posted"
