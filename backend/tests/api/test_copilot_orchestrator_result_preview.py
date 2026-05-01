"""主聊天自动任务结果 preview 的 SSE 回放契约测试。"""

from __future__ import annotations

from typing import cast

import pytest

from keeya_api.application import copilot_orchestrator
from keeya_api.application.chat_result_renderer import ResultPreview
from keeya_api.application.copilot_chat import build_copilot_chat_reply
from keeya_api.auth.policy import parse_session_identifier
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    VerificationStatus,
)


def test_orchestrator_embeds_invoice_preview_in_result_and_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_processed_task(monkeypatch, job_type="invoice_ocr")

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_runtime_payload(
            message_text="Process invoice",
            source_file_id="source_file_invoice_1",
            job_id="job_invoice_ocr_1",
            job_type="invoice_ocr",
            mime_type="application/pdf",
        ),
    )

    preview = cast(dict[str, object], reply.result["preview"])
    assert preview["business_trustworthy"] is False
    assert preview["vendor_name"] == "Aliyun France"
    assert preview["amount_ht"] == "100.00"
    assert preview["amount_tva"] == "20.00"
    assert preview["amount_ttc"] == "120.00"
    assert preview["invoice_date"] == "2026-03-31"
    assert "vendor=Aliyun France" in reply.text
    assert "HT=100.00" in reply.text
    assert "TVA=20.00" in reply.text
    assert "TTC=120.00" in reply.text
    assert "invoice_date=2026-03-31" in reply.text


def test_orchestrator_embeds_bank_preview_in_result_and_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_processed_task(monkeypatch, job_type="bank_statement_parse")

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_runtime_payload(
            message_text="Process bank statement",
            source_file_id="source_file_statement_1",
            job_id="job_bank_statement_1",
            job_type="bank_statement_parse",
            mime_type="text/csv",
        ),
    )

    preview = cast(dict[str, object], reply.result["preview"])
    assert preview["business_trustworthy"] is False
    assert preview["period_start"] == "2026-03-01"
    assert preview["period_end"] == "2026-03-31"
    assert preview["row_count"] == 42
    assert preview["total_debit"] == "1500.00"
    assert preview["total_credit"] == "2400.00"
    assert "period=2026-03-01..2026-03-31" in reply.text
    assert "row_count=42" in reply.text
    assert "total_debit=1500.00" in reply.text
    assert "total_credit=2400.00" in reply.text


def test_orchestrator_keeps_in_progress_preview_non_blocking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_processed_task(monkeypatch, job_type="invoice_ocr", task_state="running")

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_runtime_payload(
            message_text="Process invoice",
            source_file_id="source_file_invoice_1",
            job_id="job_invoice_running_1",
            job_type="invoice_ocr",
            mime_type="application/pdf",
        ),
    )

    assert reply.result["status"] == "accepted"
    assert reply.result["preview"] == {
        "status": "in_progress",
        "task_state": "running",
        "verification_status": "pending",
        "business_trustworthy": False,
    }


def test_orchestrator_embeds_non_voucher_failure_preview_without_business_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview_payload = {
        "status": "failed",
        "task_state": "requires_user_action",
        "verification_status": "FAIL",
        "business_trustworthy": False,
        "business_result_generated": False,
        "primary_reason_code": "NON_VOUCHER_DOCUMENT",
        "required_action_type": "mark_invalid",
        "failure_reasons": [
            {"code": "NON_VOUCHER_DOCUMENT", "msg": "withdrawal screenshot"},
            {"code": "OCR_CORE_FIELDS_INSUFFICIENT", "msg": "missing core fields"},
        ],
    }
    _patch_processed_task(
        monkeypatch,
        job_type="invoice_ocr",
        task_state="requires_user_action",
        verification_status="FAIL",
        preview_payload=preview_payload,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_runtime_payload(
            message_text="Process invoice",
            source_file_id="source_file_invoice_1",
            job_id="job_invoice_non_voucher_1",
            job_type="invoice_ocr",
            mime_type="image/png",
        ),
    )

    preview = cast(dict[str, object], reply.result["preview"])
    assert reply.result["status"] == "action_required"
    assert preview["business_result_generated"] is False
    assert preview["primary_reason_code"] == "NON_VOUCHER_DOCUMENT"
    assert preview["required_action_type"] == "mark_invalid"
    assert "result_ref_id" not in preview
    assert "vendor_name" not in preview
    assert "amount_ttc" not in preview
    assert "不像可用的正式凭证" in reply.text
    assert "未生成正式业务结果" in reply.text


def _patch_processed_task(
    monkeypatch: pytest.MonkeyPatch,
    *,
    job_type: str,
    task_state: str = "succeeded",
    verification_status: str | None = None,
    preview_payload: dict[str, object] | None = None,
) -> None:
    def fake_process_once(
        auth_context: AuthContext,
        job: dict[str, str],
    ) -> copilot_orchestrator._AutoProcessedOcrTask:
        return copilot_orchestrator._AutoProcessedOcrTask(
            auto_processing_status="processed",
            auto_processed=True,
            task_state=task_state,
            verification_status=(
                verification_status
                or (
                    VerificationStatus.PASS.value
                    if task_state == "succeeded"
                    else VerificationStatus.PENDING.value
                )
            ),
            required_action_type=None,
            business_ref_type="source_file",
            business_ref_id="source_file_invoice_1",
            current_job_item_id=None,
            action_token=None,
            action_expires_at=None,
            object_version="job_version_1",
            required_actor_role=None,
            error_code=None,
        )

    def fake_render(
        *,
        job_id: str,
        job_type: str,
        auth_context: AuthContext,
    ) -> ResultPreview:
        assert auth_context.company_id == "company_demo"
        if preview_payload is not None:
            return ResultPreview(payload=preview_payload, summary_text=None)
        if task_state != "succeeded":
            return ResultPreview(
                payload={
                    "status": "in_progress",
                    "task_state": task_state,
                    "verification_status": "pending",
                    "business_trustworthy": False,
                },
                summary_text=None,
            )
        if job_type == "bank_statement_parse":
            return ResultPreview(
                payload={
                    "status": "completed",
                    "task_state": "succeeded",
                    "verification_status": "PASS",
                    "business_trustworthy": False,
                    "period_start": "2026-03-01",
                    "period_end": "2026-03-31",
                    "row_count": 42,
                    "total_debit": "1500.00",
                    "total_credit": "2400.00",
                },
                summary_text=(
                    "Preview: period=2026-03-01..2026-03-31, row_count=42, "
                    "total_debit=1500.00, total_credit=2400.00."
                ),
            )
        return ResultPreview(
            payload={
                "status": "completed",
                "task_state": "succeeded",
                "verification_status": "PASS",
                "business_trustworthy": False,
                "vendor_name": "Aliyun France",
                "amount_ht": "100.00",
                "amount_tva": "20.00",
                "amount_ttc": "120.00",
                "invoice_date": "2026-03-31",
            },
            summary_text=(
                "Preview: vendor=Aliyun France, HT=100.00, TVA=20.00, "
                "TTC=120.00, invoice_date=2026-03-31."
            ),
        )

    if job_type == "bank_statement_parse":
        monkeypatch.setattr(
            copilot_orchestrator,
            "_process_auto_dispatched_bank_statement_job_once",
            fake_process_once,
        )
    else:
        monkeypatch.setattr(
            copilot_orchestrator,
            "_process_auto_dispatched_ocr_job_once",
            fake_process_once,
        )
    monkeypatch.setattr(copilot_orchestrator, "_render_preview", fake_render)


def _runtime_payload(
    *,
    message_text: str,
    source_file_id: str,
    job_id: str,
    job_type: str,
    mime_type: str,
) -> dict[str, object]:
    return {
        "threadId": "keeya-main-chat",
        "runId": "run_main_chat_1",
        "messages": [
            {
                "id": "msg_user_1",
                "role": "user",
                "content": [
                    {"type": "text", "text": message_text},
                    {
                        "type": "document",
                        "source": {
                            "type": "url",
                            "value": f"/source-files/{source_file_id}/download",
                            "mimeType": mime_type,
                        },
                        "metadata": {
                            "source_file_id": source_file_id,
                            "auto_dispatched_job": {
                                "job_id": job_id,
                                "job_type": job_type,
                                "task_state": "queued",
                            },
                        },
                    },
                ],
            }
        ],
        "tools": [],
        "context": [],
        "state": {},
        "forwardedProps": {},
    }


def _auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self", "ocr.confirm"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("test:desktop:copilot", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
