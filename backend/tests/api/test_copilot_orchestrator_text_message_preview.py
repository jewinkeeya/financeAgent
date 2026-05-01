"""主聊天 TEXT_MESSAGE_CONTENT 注入结构化 preview 的 SSE 测试。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.application import copilot_orchestrator
from keeya_api.application.chat_result_renderer import ResultPreview
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from migrations.schema import companies, user_company_access, metadata, sessions, users


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    monkeypatch.setenv("KEEYA_DATABASE_URL", _seed_runtime_db(tmp_path))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_invoice_pass_text_message_content_uses_preview_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview_payload = _invoice_preview_payload()
    _patch_processed_task(monkeypatch, job_type="invoice_ocr", verification_status="PASS")
    _patch_preview(monkeypatch, preview_payload, "L6 invoice summary without all fields.")

    events = _run_chat_with_attachment(
        message_text="Process invoice",
        source_file_id="source_file_invoice_1",
        job_id="job_invoice_ocr_1",
        job_type="invoice_ocr",
        mime_type="application/pdf",
    )

    assert [event["type"] for event in events] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    text = str(events[2]["delta"])
    assert "vendor: Maison Demo" in text
    assert "invoice_date: 2026-03-31" in text
    assert "amount_ht: 100.00" in text
    assert "amount_tva: 20.00" in text
    assert "amount_ttc: 120.00" in text
    assert "Job job_invoice_ocr_1 needs" not in text
    assert cast(dict[str, object], events[-1]["result"])["preview"] == preview_payload


def test_bank_pass_text_message_content_uses_preview_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview_payload = _bank_preview_payload()
    _patch_processed_task(
        monkeypatch,
        job_type="bank_statement_parse",
        verification_status="PASS",
    )
    _patch_preview(monkeypatch, preview_payload, "L6 bank summary without all fields.")

    events = _run_chat_with_attachment(
        message_text="Process bank statement",
        source_file_id="source_file_statement_1",
        job_id="job_bank_statement_1",
        job_type="bank_statement_parse",
        mime_type="text/csv",
    )

    text = str(events[2]["delta"])
    assert "period_start: 2026-03-01" in text
    assert "period_end: 2026-03-31" in text
    assert "row_count: 42" in text
    assert "total_debit: 1500.00" in text
    assert "total_credit: 2400.00" in text
    assert cast(dict[str, object], events[-1]["result"])["preview"] == preview_payload


def test_fail_text_message_content_omits_preview_business_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview_payload = {
        **_invoice_preview_payload(),
        "status": "failed",
        "verification_status": "FAIL",
        "reason_code": "AMOUNT_INCONSISTENCY_FAIL",
    }
    _patch_processed_task(monkeypatch, job_type="invoice_ocr", verification_status="FAIL")
    _patch_preview(monkeypatch, preview_payload, "L6 fail summary.")

    events = _run_chat_with_attachment(
        message_text="Process invoice",
        source_file_id="source_file_invoice_1",
        job_id="job_invoice_fail_1",
        job_type="invoice_ocr",
        mime_type="application/pdf",
    )

    text = str(events[2]["delta"])
    assert "未生成业务结果" in text
    assert "vendor:" not in text
    assert "amount_ttc:" not in text
    assert "Maison Demo" not in text
    assert cast(dict[str, object], events[-1]["result"])["preview"] == preview_payload


def test_non_voucher_fail_text_message_content_uses_product_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preview_payload = {
        **_invoice_preview_payload(),
        "status": "failed",
        "verification_status": "FAIL",
        "reason_code": "OCR_CORE_FIELDS_INSUFFICIENT",
        "primary_reason_code": "NON_VOUCHER_DOCUMENT",
        "business_result_generated": False,
        "required_action_type": "mark_invalid",
        "failure_reasons": [
            {"code": "OCR_CORE_FIELDS_INSUFFICIENT", "msg": "missing core fields"},
            {"code": "NON_VOUCHER_DOCUMENT", "msg": "withdrawal screenshot"},
        ],
    }
    _patch_processed_task(monkeypatch, job_type="invoice_ocr", verification_status="FAIL")
    _patch_preview(monkeypatch, preview_payload, "L6 fail summary.")

    events = _run_chat_with_attachment(
        message_text="Process invoice",
        source_file_id="source_file_invoice_1",
        job_id="job_invoice_non_voucher_1",
        job_type="invoice_ocr",
        mime_type="image/png",
    )

    text = str(events[2]["delta"])
    assert "不像可用的正式凭证" in text
    assert "未生成正式业务结果" in text
    assert "核心字段不足" not in text
    assert "vendor:" not in text
    assert "amount_ttc:" not in text
    assert "Maison Demo" not in text
    assert cast(dict[str, object], events[-1]["result"])["preview"] == preview_payload


def _patch_processed_task(
    monkeypatch: pytest.MonkeyPatch,
    *,
    job_type: str,
    verification_status: str,
) -> None:
    def fake_process_once(
        auth_context: AuthContext,
        job: dict[str, str],
    ) -> copilot_orchestrator._AutoProcessedOcrTask:
        return copilot_orchestrator._AutoProcessedOcrTask(
            auto_processing_status="processed",
            auto_processed=True,
            task_state="succeeded",
            verification_status=verification_status,
            required_action_type=None,
            business_ref_type="source_file",
            business_ref_id="source_file_1",
            current_job_item_id=None,
            action_token=None,
            action_expires_at=None,
            object_version="job_version_1",
            required_actor_role=None,
            error_code=None,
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


def _patch_preview(
    monkeypatch: pytest.MonkeyPatch,
    preview_payload: dict[str, object],
    summary_text: str,
) -> None:
    def fake_render(
        *,
        job_id: str,
        job_type: str,
        auth_context: AuthContext,
    ) -> ResultPreview:
        assert auth_context.company_id == "company_demo"
        return ResultPreview(payload=preview_payload, summary_text=summary_text)

    monkeypatch.setattr(copilot_orchestrator, "_render_preview", fake_render)


def _run_chat_with_attachment(
    *,
    message_text: str,
    source_file_id: str,
    job_id: str,
    job_type: str,
    mime_type: str,
) -> list[dict[str, Any]]:
    client = TestClient(create_app())
    response = client.post(
        "/copilotkit/agent/default/run",
        headers={
            "X-Keeya-Session-Id": "web:desktop:finance-session",
            "X-Keeya-Request-Source": "chat",
        },
        json={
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
        },
    )

    assert response.status_code == 200
    events: list[dict[str, Any]] = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            events.append(cast(dict[str, Any], json.loads(line.removeprefix("data: "))))
    return events


def _seed_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'copilot_orchestrator_text.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert().values(id="user_finance_1", email="finance@example.com")
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_finance_1",
                company_id="company_demo",
                user_id="user_finance_1",
                role="finance",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="web:desktop:finance-session",
                company_id="company_demo",
                actor_id="user_finance_1",
                channel="desktop",
            )
        )

    engine.dispose()
    return database_url


def _invoice_preview_payload() -> dict[str, object]:
    return {
        "status": "completed",
        "task_state": "succeeded",
        "verification_status": "PASS",
        "business_trustworthy": False,
        "vendor_name": "Maison Demo",
        "invoice_date": "2026-03-31",
        "amount_ht": "100.00",
        "amount_tva": "20.00",
        "amount_ttc": "120.00",
    }


def _bank_preview_payload() -> dict[str, object]:
    return {
        "status": "completed",
        "task_state": "succeeded",
        "verification_status": "PASS",
        "business_trustworthy": False,
        "period_start": "2026-03-01",
        "period_end": "2026-03-31",
        "row_count": 42,
        "total_debit": "1500.00",
        "total_credit": "2400.00",
    }
