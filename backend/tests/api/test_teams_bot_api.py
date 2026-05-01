"""Teams Bot webhook API 测试。

该模块验证 Teams Bot webhook 是否会把消息活动规范化成当前项目需要的最小行为：
更新 conversation reference，并对用户发出可见回复。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import create_app
from keeya_api.application.copilot_chat_runtime import CopilotChatReply
from keeya_api.application.source_file_dispatch_models import DispatchDecision, DispatchResult
from keeya_api.infra.approval_workflow_store import get_latest_workflow_context_snapshot
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.teams import approval_card_bridge, bot_runtime
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalDraftIntakeResponseContract,
    ApprovalTicketContract,
    ApprovalTicketDetailResponseContract,
    ApprovalWorkflowResponseContract,
)
from keeya_domain import Channel
from migrations.schema import (
    approval_rule_hits,
    approval_tickets,
    companies,
    metadata,
    source_files,
    teams_user_bindings,
    user_company_access,
    users,
)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"png-demo"
CSV_BYTES = b"date,description,amount\n2026-04-16,Cafe,-12.30\n"


def _seed_teams_bot_runtime_db(tmp_path: Path) -> str:
    """初始化 Teams Bot webhook 需要的最小数据库。"""

    database_url = f"sqlite:///{tmp_path / 'teams_bot_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert().values(
                id="user_employee_1",
                email="employee@example.com",
                name="Employee One",
            )
        )
        connection.execute(
            users.insert().values(
                id="user_employee_upload",
                email="employee-upload@example.com",
                name="Employee Upload",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="membership_company_demo_employee",
                company_id="company_demo",
                user_id="user_employee_1",
                role="sme_finance",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="membership_company_demo_employee_upload",
                company_id="company_demo",
                user_id="user_employee_upload",
                role="sme_employee",
            )
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_company_demo_employee",
                company_id="company_demo",
                user_id="user_employee_1",
                teams_user_id="teams-user-employee-1",
                binding_id="tenant-demo:object-employee-1",
                teams_tenant_id="tenant-demo",
                teams_object_id="object-employee-1",
                teams_conversation_id=None,
                teams_user_name="Employee One",
                conversation_reference=None,
                binding_status="active",
                matched_by="tid_oid",
            )
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_company_demo_employee_upload",
                company_id="company_demo",
                user_id="user_employee_upload",
                teams_user_id="teams-user-employee-upload",
                binding_id="tenant-demo:object-employee-upload",
                teams_tenant_id="tenant-demo",
                teams_object_id="object-employee-upload",
                teams_conversation_id=None,
                teams_user_name="Employee Upload",
                conversation_reference=None,
                binding_status="active",
                matched_by="tid_oid",
            )
        )

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def teams_bot_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个 Teams Bot webhook 测试准备隔离数据库。"""

    database_url = _seed_teams_bot_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    database_path = Path(database_url.removeprefix("sqlite:///"))
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(database_path.parent / "source_files"))
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://app.keeya.test")
    monkeypatch.setenv("KEEYA_TEAMS_BOT_ID", "bot-app-1")
    bot_runtime._activity_dedupe_cache.clear()
    reset_engine_cache()
    yield
    bot_runtime._activity_dedupe_cache.clear()
    reset_engine_cache()


def test_teams_bot_message_endpoint_updates_binding_and_sends_tasks_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已绑定成员发消息时，应更新会话引用并把 locale 一起带进 Main Chat。"""

    captured_runs: list[dict[str, Any]] = []
    stream_calls: list[tuple[str, dict[str, object]]] = []

    def fake_stream_copilot_chat_reply(**payload: object):
        captured_runs.append(dict(payload))
        yield "model "
        yield "reply"
        return CopilotChatReply(
            text="model reply",
            result={"reply_kind": "provider_text", "status": "ok"},
        )

    async def fake_start_bot_message_stream(**payload: object) -> object:
        stream_calls.append(("start", dict(payload)))
        return type("Handle", (), {"stream_id": "stream-1", "sequence": 1})()

    async def fake_continue_bot_message_stream(**payload: object) -> object:
        stream_calls.append(("continue", dict(payload)))
        return None

    async def fake_finish_bot_message_stream(**payload: object) -> object:
        stream_calls.append(("finish", dict(payload)))
        return None

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fake_stream_copilot_chat_reply,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.start_bot_message_stream",
        fake_start_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.continue_bot_message_stream",
        fake_continue_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.finish_bot_message_stream",
        fake_finish_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.load_company_settings",
        lambda *, connection, company_id: {"default_locale": "fr-FR"},
    )
    monkeypatch.setattr("keeya_api.teams.bot_runtime.TEAMS_STREAM_UPDATE_INTERVAL_SECONDS", 0)
    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>666</div>",
            "from": {
                "id": "teams-user-employee-1",
                "name": "Employee One",
                "aadObjectId": "object-employee-1",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-1"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert captured_runs
    auth_context = cast(AuthContext, captured_runs[0]["auth_context"])
    request_payload = cast(dict[str, Any], captured_runs[0]["request_payload"])
    messages = cast(list[dict[str, Any]], request_payload["messages"])
    assert auth_context.channel is Channel.TEAM_BOT
    assert request_payload["locale"] == "fr-FR"
    assert messages[0]["content"] == "666"
    assert stream_calls == [
        (
            "start",
            {
                "conversation_id": "conversation-employee-1",
                "service_url": "https://smba.trafficmanager.net/emea/",
                "text": "Keeya is thinking...",
                "bot_id": "bot-app-1",
                "tenant_id": "tenant-demo",
                "recipient_id": "teams-user-employee-1",
                "reply_to_id": "activity-1",
            },
        ),
        (
            "continue",
            {
                "conversation_id": "conversation-employee-1",
                "service_url": "https://smba.trafficmanager.net/emea/",
                "text": "model ",
                "bot_id": "bot-app-1",
                "tenant_id": "tenant-demo",
                "stream_id": "stream-1",
                "sequence": 2,
            },
        ),
        (
            "continue",
            {
                "conversation_id": "conversation-employee-1",
                "service_url": "https://smba.trafficmanager.net/emea/",
                "text": "model reply",
                "bot_id": "bot-app-1",
                "tenant_id": "tenant-demo",
                "stream_id": "stream-1",
                "sequence": 3,
            },
        ),
        (
            "finish",
            {
                "conversation_id": "conversation-employee-1",
                "service_url": "https://smba.trafficmanager.net/emea/",
                "text": "model reply",
                "bot_id": "bot-app-1",
                "tenant_id": "tenant-demo",
                "stream_id": "stream-1",
            },
        ),
    ]

    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_user_id == "teams-user-employee-1",
            )
        ).mappings().one()

    assert binding_row["teams_conversation_id"] == "conversation-employee-1"
    assert binding_row["conversation_reference"] == {
        "service_url": "https://smba.trafficmanager.net/emea/",
        "conversation_id": "conversation-employee-1",
        "bot_id": "bot-app-1",
    }


def test_teams_bot_message_endpoint_saves_file_attachment_and_dispatches_ocr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams personal bot 收到员工文件时，应先落 source_file，再进入既有 OCR 派单。"""

    sent_text_messages: list[dict[str, object]] = []
    dispatch_calls: list[dict[str, object]] = []

    class DownloadedAttachment:
        content = PNG_BYTES
        content_type = "application/octet-stream"

    async def fake_download_teams_attachment(**payload: object) -> object:
        assert payload["download_url"] == "https://tenant.sharepoint.com/receipt.png"
        assert payload["tenant_id"] == "tenant-demo"
        return DownloadedAttachment()

    def fake_dispatch(
        decision: DispatchDecision,
        auth_context: AuthContext,
        source_file_id: str,
    ) -> DispatchResult:
        dispatch_calls.append(
            {
                "decision": decision.dispatch_kind,
                "channel": auth_context.channel.value,
                "role": auth_context.role.value,
                "source_file_id": source_file_id,
            }
        )
        return DispatchResult(
            job_id="job-teams-upload-1",
            job_type="invoice_ocr",
            task_state="queued",
        )

    async def fake_send_bot_message(**payload: object) -> None:
        sent_text_messages.append(dict(payload))

    def fail_if_model_called(**_: object) -> None:
        raise AssertionError("file upload should not route through text chat streaming")

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.download_teams_attachment",
        fake_download_teams_attachment,
    )
    monkeypatch.setattr("keeya_api.teams.bot_runtime.source_file_dispatch.dispatch", fake_dispatch)
    monkeypatch.setattr("keeya_api.teams.bot_runtime.send_bot_message", fake_send_bot_message)
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fail_if_model_called,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-file-upload-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>Please process this receipt</div>",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "attachments": [
                {
                    "name": "receipt.png",
                    "contentType": "application/vnd.microsoft.teams.file.download.info",
                    "content": {
                        "downloadUrl": "https://tenant.sharepoint.com/receipt.png",
                        "fileType": "png",
                    },
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(dispatch_calls) == 1
    assert dispatch_calls[0]["decision"] == "invoice_ocr"
    assert dispatch_calls[0]["channel"] == "team_bot"
    assert dispatch_calls[0]["role"] == "employee"
    assert sent_text_messages
    assert sent_text_messages[0]["text"] == (
        "I saved 1 file from Teams and started OCR intake. "
        "Open Tasks to track the result: https://app.keeya.test/teams/tasks"
    )

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(source_files).where(
                    source_files.c.id == dispatch_calls[0]["source_file_id"]
                )
            )
            .mappings()
            .one()
        )

    assert row["company_id"] == "company_demo"
    assert row["source_channel"] == "team_bot"
    assert row["uploader_id"] == "user_employee_upload"
    assert row["mime_type"] == "image/png"
    assert row["file_size"] == len(PNG_BYTES)


def test_teams_bot_message_endpoint_routes_attachment_approval_intent_to_adaptive_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """附件审批卡若 Teams 没给 locale，也应回退到公司默认语言。"""

    sent_text_messages: list[dict[str, object]] = []
    dispatch_calls: list[dict[str, object]] = []
    scheduled_deliveries: list[dict[str, object]] = []
    call_order: list[str] = []

    class DownloadedAttachment:
        content = PNG_BYTES
        content_type = "application/octet-stream"

    async def fake_download_teams_attachment(**payload: object) -> object:
        assert payload["download_url"] == "https://tenant.sharepoint.com/receipt.png"
        assert payload["tenant_id"] == "tenant-demo"
        return DownloadedAttachment()

    def fake_dispatch(
        decision: DispatchDecision,
        auth_context: AuthContext,
        source_file_id: str,
    ) -> DispatchResult:
        dispatch_calls.append(
            {
                "decision": decision.dispatch_kind,
                "channel": auth_context.channel.value,
                "role": auth_context.role.value,
                "source_file_id": source_file_id,
            }
        )
        return DispatchResult(
            job_id="job-teams-upload-1",
            job_type="invoice_ocr",
            task_state="queued",
        )

    async def fake_send_bot_message(**payload: object) -> None:
        call_order.append("send_bot_message")
        sent_text_messages.append(dict(payload))

    def fake_schedule_attachment_approval_card_delivery(**payload: object) -> None:
        call_order.append("schedule_delivery")
        scheduled_deliveries.append(dict(payload))

    def fake_load_company_settings(**_: object) -> dict[str, object]:
        return {"default_locale": "fr-FR"}

    def fail_if_model_called(**_: object) -> None:
        raise AssertionError("attachment approval flow should not route through provider streaming")

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.download_teams_attachment",
        fake_download_teams_attachment,
    )
    monkeypatch.setattr("keeya_api.teams.bot_runtime.source_file_dispatch.dispatch", fake_dispatch)
    monkeypatch.setattr("keeya_api.teams.bot_runtime.send_bot_message", fake_send_bot_message)
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.load_company_settings",
        fake_load_company_settings,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime._schedule_attachment_approval_card_delivery",
        fake_schedule_attachment_approval_card_delivery,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fail_if_model_called,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-approval-upload-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>根据这个凭证进行报销</div>",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "attachments": [
                {
                    "name": "receipt.png",
                    "contentType": "application/vnd.microsoft.teams.file.download.info",
                    "content": {
                        "downloadUrl": "https://tenant.sharepoint.com/receipt.png",
                        "fileType": "png",
                    },
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(dispatch_calls) == 1
    assert dispatch_calls[0]["decision"] == "invoice_ocr"
    assert dispatch_calls[0]["channel"] == "team_bot"
    assert dispatch_calls[0]["role"] == "employee"
    assert len(sent_text_messages) == 1
    assert sent_text_messages[0]["text"] == (
        "Votre demande de remboursement a été reçue. "
        "Je génère la carte d'approbation."
    )
    assert len(scheduled_deliveries) == 1
    assert call_order == ["send_bot_message", "schedule_delivery"]

    request_payload = cast(dict[str, Any], scheduled_deliveries[0]["request_payload"])
    assert request_payload["locale"] == "fr-FR"
    messages = cast(list[dict[str, Any]], request_payload["messages"])
    content = cast(list[dict[str, Any]], messages[0]["content"])
    document_part = next(
        part for part in content if isinstance(part, dict) and part.get("type") == "document"
    )
    assert document_part["metadata"]["source_file_id"] == dispatch_calls[0]["source_file_id"]
    assert document_part["metadata"]["auto_dispatched_job"] == {
        "job_id": "job-teams-upload-1",
        "job_type": "invoice_ocr",
        "task_state": "queued",
    }


def test_teams_bot_message_endpoint_saves_approval_draft_from_card_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 草稿卡保存动作必须调用既有 save draft 服务并返回最新可编辑卡片。"""

    sent_card_messages: list[dict[str, object]] = []
    save_calls: list[dict[str, object]] = []

    def fake_save_approval_draft(
        *,
        auth_context: AuthContext,
        ticket_id: str,
        request: object,
    ) -> ApprovalDraftIntakeResponseContract:
        save_calls.append(
            {
                "actor_id": auth_context.actor_id,
                "ticket_id": ticket_id,
                "request": request,
            }
        )
        return ApprovalDraftIntakeResponseContract(
            accepted=True,
            message="approval draft saved",
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="draft",
                current_node="applicant_draft",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
            workflow_context={
                "purpose_description": "我要报销",
                "draft_missing_fields": [],
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_1",
                        "source_name": "invoice_sample_pdfcrowd_2024 1.pdf",
                        "file_type": "pdf",
                        "mime_type": "application/pdf",
                        "evidence_status": "confirmed",
                        "supplier_name": "商户 待补充",
                        "invoice_date": None,
                        "amount_ttc": "1800.00",
                        "currency": "EUR",
                        "voucher_type": "receipt",
                    }
                ],
                "ocr_evidence_warnings": [],
                "ocr_evidence_blocking_codes": [],
                "ocr_evidence_consumer_readiness": "ready",
            },
        )

    async def fake_send_bot_card_message(**payload: object) -> None:
        sent_card_messages.append(dict(payload))

    def fail_if_chat_called(**_: object) -> None:
        raise AssertionError("approval draft card submit should not route through text chat")

    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.save_approval_draft",
        fake_save_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.send_bot_card_message",
        fake_send_bot_card_message,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fail_if_chat_called,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-draft-save-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.draft_save",
                "ticket_id": "approval_draft_1",
                "ticket_version": 1,
                "actor_id": "teams-user-employee-upload",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        },
    )

    assert response.status_code == 200
    assert len(save_calls) == 1
    assert save_calls[0]["actor_id"] == "user_employee_upload"
    request = cast(Any, save_calls[0]["request"])
    assert request.ticket_version == 1
    assert request.amount_minor == 180000
    assert request.purpose_description == "我要报销"
    dumped_card = json.dumps(sent_card_messages[0]["card"], ensure_ascii=False)
    assert "提交审批" in dumped_card
    assert "1800.00" in dumped_card
    assert "我要报销" in dumped_card


def test_teams_bot_message_endpoint_refreshes_approval_draft_from_card_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 草稿卡刷新动作必须用服务端最新详情覆盖卡片上的未保存编辑。"""

    sent_card_messages: list[dict[str, object]] = []
    update_calls: list[dict[str, object]] = []
    locale_backfill_calls: list[dict[str, object]] = []

    def fail_save_approval_draft(**_: object) -> ApprovalDraftIntakeResponseContract:
        raise AssertionError("refresh action must not save the draft")

    def fail_submit_approval_draft(**_: object) -> ApprovalWorkflowResponseContract:
        raise AssertionError("refresh action must not submit the draft")

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        assert auth_context.actor_id == "user_employee_upload"
        assert ticket_id == "approval_draft_1"
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="draft",
                current_node="applicant_draft",
                applicant_id="user_employee_upload",
                amount_minor=2260,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=5,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "purpose_description": "服务端最新用途",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_1",
                        "source_name": "Rekins_469660 Portugal.pdf",
                        "file_type": "pdf",
                        "mime_type": "application/pdf",
                        "evidence_status": "confirmed",
                        "supplier_name": "商户 待补充",
                        "invoice_date": "2019-08-14",
                        "amount_ttc": "22.60",
                        "currency": "EUR",
                        "voucher_type": "receipt",
                    }
                ],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    async def fake_update_existing_ticket_teams_card(**payload: object) -> str | None:
        update_calls.append(dict(payload))
        return "activity-card-1"

    async def fake_send_bot_card_message(**payload: object) -> None:
        sent_card_messages.append(dict(payload))

    def fake_backfill_ticket_locale_from_turn(**payload: object) -> None:
        locale_backfill_calls.append(dict(payload))

    def fail_if_chat_called(**_: object) -> None:
        raise AssertionError("approval draft card refresh should not route through text chat")

    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.save_approval_draft",
        fail_save_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.submit_approval_draft",
        fail_submit_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.update_existing_ticket_teams_card",
        fake_update_existing_ticket_teams_card,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.send_bot_card_message",
        fake_send_bot_card_message,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime._backfill_ticket_locale_from_turn",
        fake_backfill_ticket_locale_from_turn,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fail_if_chat_called,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-draft-refresh-1",
            "locale": "fr-FR",
            "replyToId": "activity-card-original-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.refresh_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 1,
                "actor_id": "teams-user-employee-upload",
                # 中文注释：这里故意放入未保存的本地编辑值，断言刷新后卡片内容必须
                # 完全回到服务端 canonical detail，而不是继续回显本地脏数据。
                "approval_draft_amount_display": "9999.99",
                "approval_draft_purpose_description": "本地未保存",
            },
        },
    )

    assert response.status_code == 200
    assert locale_backfill_calls == [
        {
            "company_id": "company_demo",
            "ticket_id": "approval_draft_1",
            "turn_locale": "fr-FR",
        }
    ]
    assert len(update_calls) == 1
    assert update_calls[0]["ticket_id"] == "approval_draft_1"
    assert update_calls[0]["summary"] == "已刷新到最新审批单状态。"
    dumped_card = json.dumps(update_calls[0]["card"], ensure_ascii=False)
    assert "服务端最新用途" in dumped_card
    assert "本地未保存" not in dumped_card
    assert "22.60" in dumped_card
    assert "9999.99" not in dumped_card
    assert "提交审批" in dumped_card
    assert "刷新审批单" in dumped_card
    assert '"ticket_version": 5' in dumped_card
    assert sent_card_messages == []


def test_teams_bot_message_endpoint_submits_approval_draft_from_card_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 草稿卡提交动作必须复用 submit draft 服务，并切到已提交详情入口状态。"""

    sent_card_messages: list[dict[str, object]] = []
    submit_calls: list[dict[str, object]] = []

    def fake_submit_approval_draft(
        *,
        auth_context: AuthContext,
        ticket_id: str,
        request: object,
    ) -> ApprovalWorkflowResponseContract:
        submit_calls.append(
            {
                "actor_id": auth_context.actor_id,
                "ticket_id": ticket_id,
                "request": request,
            }
        )
        return ApprovalWorkflowResponseContract(
            message="approval workflow handled",
            result_status="ok",
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
        )

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        assert auth_context.actor_id == "user_employee_upload"
        assert ticket_id == "approval_draft_1"
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "purpose_description": "我要报销",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_1",
                        "source_name": "上传凭证",
                        "file_type": "pdf",
                        "mime_type": "application/pdf",
                        "evidence_status": "missing_ocr_result",
                        "supplier_name": "商户 待补充",
                        "invoice_date": None,
                        "amount_ttc": "1800.00",
                        "currency": "EUR",
                        "voucher_type": "receipt",
                    }
                ],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    async def fake_send_bot_card_message(**payload: object) -> None:
        sent_card_messages.append(dict(payload))

    def fail_if_chat_called(**_: object) -> None:
        raise AssertionError("approval draft card submit should not route through text chat")

    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.submit_approval_draft",
        fake_submit_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.send_bot_card_message",
        fake_send_bot_card_message,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fail_if_chat_called,
    )
    monkeypatch.setenv("KEEYA_TEAMS_APP_ID", "app-123")

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-draft-submit-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 1,
                "actor_id": "teams-user-employee-upload",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        },
    )

    assert response.status_code == 200
    assert len(submit_calls) == 1
    request = cast(Any, submit_calls[0]["request"])
    assert request.ticket_version == 1
    assert request.amount_minor == 180000
    assert request.purpose_description == "我要报销"
    dumped_card = json.dumps(sent_card_messages[0]["card"], ensure_ascii=False)
    assert "查看审批详情" in dumped_card
    assert "已提交" in dumped_card
    assert "提交审批" not in dumped_card
    assert "teams.microsoft.com/l/entity/app-123/keeya-approvals" in dumped_card
    assert "%22subEntityId%22%3A%22approval_draft_1%22" in dumped_card
    assert "/app/approvals/approval_draft_1" not in dumped_card


def test_teams_bot_message_endpoint_updates_existing_approval_card_on_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """提交审批时若已有 Teams activity metadata，应优先更新原卡而不是发新卡。"""

    sent_card_messages: list[dict[str, object]] = []
    update_calls: list[dict[str, object]] = []

    def fake_submit_approval_draft(
        *,
        auth_context: AuthContext,
        ticket_id: str,
        request: object,
    ) -> ApprovalWorkflowResponseContract:
        return ApprovalWorkflowResponseContract(
            message="approval workflow handled",
            result_status="ok",
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
        )

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "locale": "fr-FR",
                "purpose_description": "Déjeuner client",
                "ocr_evidence_items": [],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    async def fake_update_existing_ticket_teams_card(**payload: object) -> str | None:
        update_calls.append(dict(payload))
        return "activity-card-1"

    async def fake_send_bot_card_message(**payload: object) -> None:
        sent_card_messages.append(dict(payload))

    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.submit_approval_draft",
        fake_submit_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.update_existing_ticket_teams_card",
        fake_update_existing_ticket_teams_card,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.send_bot_card_message",
        fake_send_bot_card_message,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-draft-submit-update-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 1,
                "actor_id": "teams-user-employee-upload",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        },
    )

    assert response.status_code == 200
    assert len(update_calls) == 1
    assert update_calls[0]["company_id"] == "company_demo"
    assert update_calls[0]["ticket_id"] == "approval_draft_1"
    assert update_calls[0]["summary"] == "审批单已提交，后端已受理本次审批流。"
    dumped_card = json.dumps(update_calls[0]["card"], ensure_ascii=False)
    assert "查看审批详情" in dumped_card
    assert sent_card_messages == []


def test_teams_bot_message_endpoint_marks_department_head_status_as_submitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """部门负责人节点同样属于正式审批流，Teams 卡片不能回退成待提交。"""

    sent_card_messages: list[dict[str, object]] = []

    def fake_submit_approval_draft(
        *,
        auth_context: AuthContext,
        ticket_id: str,
        request: object,
    ) -> ApprovalWorkflowResponseContract:
        return ApprovalWorkflowResponseContract(
            message="approval workflow handled",
            result_status="ok",
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_department_head",
                current_node="department_head_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
        )

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_department_head",
                current_node="department_head_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "locale": "fr-FR",
                "purpose_description": "Déjeuner client",
                "ocr_evidence_items": [],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.submit_approval_draft",
        fake_submit_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )
    async def fake_send_bot_card_message(**payload: object) -> None:
        sent_card_messages.append(dict(payload))

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.send_bot_card_message",
        fake_send_bot_card_message,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-draft-submit-department-head-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 1,
                "actor_id": "teams-user-employee-upload",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        },
    )

    assert response.status_code == 200
    dumped_card = json.dumps(sent_card_messages[0]["card"], ensure_ascii=False)
    assert "查看审批详情" in dumped_card
    assert "已提交" in dumped_card
    assert "待提交" not in dumped_card
    assert "提交审批" not in dumped_card


def test_teams_bot_message_endpoint_uses_reply_to_id_to_update_original_card_on_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """提交审批时若 workflow context 里没有定位信息，应优先用 replyToId 更新原卡。"""

    sent_card_messages: list[dict[str, object]] = []
    update_calls: list[dict[str, object]] = []
    recorded_deliveries: list[dict[str, object]] = []

    def fake_submit_approval_draft(
        *,
        auth_context: AuthContext,
        ticket_id: str,
        request: object,
    ) -> ApprovalWorkflowResponseContract:
        return ApprovalWorkflowResponseContract(
            message="approval workflow handled",
            result_status="ok",
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
        )

    def fake_get_expense_approval_detail(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "locale": "fr-FR",
                "purpose_description": "Déjeuner client",
                "ocr_evidence_items": [],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    async def fake_update_existing_ticket_teams_card(**_: object) -> str | None:
        return None

    async def fake_update_bot_card_message(**payload: object) -> str | None:
        update_calls.append(dict(payload))
        return "activity-card-original-1"

    async def fake_send_bot_card_message(**payload: object) -> None:
        sent_card_messages.append(dict(payload))

    def fake_record_ticket_teams_card_delivery(**payload: object) -> None:
        recorded_deliveries.append(dict(payload))

    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.submit_approval_draft",
        fake_submit_approval_draft,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_draft_cards.get_expense_approval_detail",
        fake_get_expense_approval_detail,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.update_existing_ticket_teams_card",
        fake_update_existing_ticket_teams_card,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.update_bot_card_message",
        fake_update_bot_card_message,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.send_bot_card_message",
        fake_send_bot_card_message,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.record_ticket_teams_card_delivery",
        fake_record_ticket_teams_card_delivery,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-draft-submit-update-2",
            "replyToId": "activity-card-original-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "value": {
                "schema": "approval_draft_card_v1",
                "action_type": "approval.submit_draft",
                "ticket_id": "approval_draft_1",
                "ticket_version": 1,
                "actor_id": "teams-user-employee-upload",
                "approval_draft_amount_display": "1800.00",
                "approval_draft_purpose_description": "我要报销",
            },
        },
    )

    assert response.status_code == 200
    assert len(update_calls) == 1
    assert update_calls[0]["activity_id"] == "activity-card-original-1"
    assert update_calls[0]["summary"] == "审批单已提交，后端已受理本次审批流。"
    dumped_card = json.dumps(update_calls[0]["card"], ensure_ascii=False)
    assert "已提交" in dumped_card
    assert "查看审批详情" in dumped_card
    assert "提交审批" not in dumped_card
    assert sent_card_messages == []
    assert recorded_deliveries == [
        {
            "company_id": "company_demo",
            "ticket_id": "approval_draft_1",
            "delivery_payload": {
                "conversation_id": "conversation-employee-upload",
                "service_url": "https://smba.trafficmanager.net/emea/",
                "tenant_id": "tenant-demo",
                "recipient_id": "teams-user-employee-upload",
                "bot_id": "bot-app-1",
                "activity_id": "activity-card-original-1",
                "actor_teams_user_id": "teams-user-employee-upload",
                "applicant_display_name": "Employee Upload",
            },
        }
    ]


def test_record_ticket_teams_card_delivery_persists_workflow_context_patch() -> None:
    """Teams 卡片 delivery metadata 应追加到 workflow_context，而不是覆盖原草稿上下文。"""

    engine = get_engine()
    with engine.begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id="approval_draft_1",
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="draft",
                current_node="applicant_draft",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=1,
            )
        )
        connection.execute(
            approval_rule_hits.insert().values(
                id="rule_hit:seed_workflow_context",
                company_id="company_demo",
                ticket_id="approval_draft_1",
                rule_code="workflow_context_snapshot",
                hit_result="context",
                reason="seed workflow context",
                snapshot_json={
                    "purpose_description": "我要报销",
                    "ocr_evidence_items": [],
                },
                created_at=datetime.now(UTC),
            )
        )

    approval_card_bridge.record_ticket_teams_card_delivery(
        company_id="company_demo",
        ticket_id="approval_draft_1",
        delivery_payload={
            "conversation_id": "conversation-employee-upload",
            "service_url": "https://smba.trafficmanager.net/emea/",
            "activity_id": "activity-card-1",
            "actor_teams_user_id": "teams-user-employee-upload",
            "recipient_id": "teams-user-employee-upload",
            "tenant_id": "tenant-demo",
            "bot_id": "bot-app-1",
            "applicant_display_name": "Employee Upload",
        },
    )

    delivery_payload = approval_card_bridge.load_ticket_teams_card_delivery(
        company_id="company_demo",
        ticket_id="approval_draft_1",
    )

    with engine.begin() as connection:
        workflow_context = get_latest_workflow_context_snapshot(
            connection,
            company_id="company_demo",
            ticket_id="approval_draft_1",
        )

    assert delivery_payload == {
        "conversation_id": "conversation-employee-upload",
        "service_url": "https://smba.trafficmanager.net/emea/",
        "activity_id": "activity-card-1",
        "actor_teams_user_id": "teams-user-employee-upload",
        "tenant_id": "tenant-demo",
        "recipient_id": "teams-user-employee-upload",
        "bot_id": "bot-app-1",
        "applicant_display_name": "Employee Upload",
    }
    assert workflow_context is not None
    assert workflow_context["purpose_description"] == "我要报销"
    assert workflow_context["team_bot_card_delivery"] == delivery_payload


def test_refresh_team_bot_approval_cards_for_source_file_updates_submitted_ticket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OCR 自动回刷必须覆盖已提交未关闭的 Teams 审批单，而不只限于 draft。"""

    engine = get_engine()
    with engine.begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id="approval_submitted_1",
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            )
        )

    approval_card_bridge.record_ticket_teams_card_delivery(
        company_id="company_demo",
        ticket_id="approval_submitted_1",
        delivery_payload={
            "conversation_id": "conversation-employee-upload",
            "service_url": "https://smba.trafficmanager.net/emea/",
            "activity_id": "activity-card-submitted-1",
            "actor_teams_user_id": "teams-user-employee-upload",
            "recipient_id": "teams-user-employee-upload",
            "tenant_id": "tenant-demo",
            "bot_id": "bot-app-1",
            "applicant_display_name": "Employee Upload",
        },
    )

    refresh_calls: list[dict[str, object]] = []

    def fake_load_latest_approval_detail_for_card(
        *,
        auth_context: AuthContext,
        ticket_id: str,
    ) -> ApprovalTicketDetailResponseContract:
        refresh_calls.append(
            {
                "actor_id": auth_context.actor_id,
                "ticket_id": ticket_id,
            }
        )
        return ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_file_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_employee_upload",
                amount_minor=180000,
                currency="EUR",
                source_channel="team_bot",
                ticket_version=2,
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "locale": "fr-FR",
                "purpose_description": "Déjeuner client",
                "ocr_evidence_items": [],
                "available_actions": [],
                "action_token_valid": False,
            },
        )

    async def fake_update_existing_ticket_teams_card(**payload: object) -> str | None:
        refresh_calls.append(
            {
                "summary": payload["summary"],
                "ticket_id": payload["ticket_id"],
                "card_dump": json.dumps(payload["card"], ensure_ascii=False),
            }
        )
        return "activity-card-submitted-1"

    monkeypatch.setattr(
        "keeya_api.teams.approval_card_bridge.load_latest_approval_detail_for_card",
        fake_load_latest_approval_detail_for_card,
    )
    monkeypatch.setattr(
        "keeya_api.teams.approval_card_bridge.update_existing_ticket_teams_card",
        fake_update_existing_ticket_teams_card,
    )

    approval_card_bridge.refresh_team_bot_approval_cards_for_source_file(
        company_id="company_demo",
        source_file_id="source_file_1",
    )

    assert refresh_calls[0] == {
        "actor_id": "user_employee_upload",
        "ticket_id": "approval_submitted_1",
    }
    assert refresh_calls[1]["ticket_id"] == "approval_submitted_1"
    assert refresh_calls[1]["summary"] == (
        "L'approbation a été soumise et suit maintenant le workflow."
    )
    assert "Voir le détail de l'approbation" in refresh_calls[1]["card_dump"]
    assert "Actualiser l'approbation" in refresh_calls[1]["card_dump"]
    assert "提交审批" not in refresh_calls[1]["card_dump"]


def test_teams_bot_message_endpoint_skips_employee_csv_bank_statement_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工 Teams 上传 CSV/OFX 流水时，只保存文件，不创建银行流水任务。"""

    sent_messages: list[dict[str, object]] = []
    dispatch_calls: list[dict[str, object]] = []

    class DownloadedAttachment:
        content = CSV_BYTES
        content_type = "application/octet-stream"

    async def fake_download_teams_attachment(**payload: object) -> object:
        assert payload["download_url"] == "https://tenant.sharepoint.com/statement.csv"
        assert payload["tenant_id"] == "tenant-demo"
        return DownloadedAttachment()

    def fake_dispatch(
        decision: DispatchDecision,
        auth_context: AuthContext,
        source_file_id: str,
    ) -> DispatchResult:
        dispatch_calls.append(
            {
                "decision": decision.dispatch_kind,
                "job_type": decision.job_type,
                "channel": auth_context.channel.value,
                "role": auth_context.role.value,
                "source_file_id": source_file_id,
            }
        )
        return DispatchResult(skipped_reason_code="bank_statement_forbidden")

    async def fake_send_bot_message(**payload: object) -> None:
        sent_messages.append(dict(payload))

    def fail_if_model_called(**_: object):
        raise AssertionError("file upload should not route through text chat streaming")

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.download_teams_attachment",
        fake_download_teams_attachment,
    )
    monkeypatch.setattr("keeya_api.teams.bot_runtime.source_file_dispatch.dispatch", fake_dispatch)
    monkeypatch.setattr("keeya_api.teams.bot_runtime.send_bot_message", fake_send_bot_message)
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fail_if_model_called,
    )

    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-statement-upload-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>Please import this statement</div>",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-statement-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "attachments": [
                {
                    "name": "statement.csv",
                    "contentType": "application/vnd.microsoft.teams.file.download.info",
                    "content": {
                        "downloadUrl": "https://tenant.sharepoint.com/statement.csv",
                        "fileType": "csv",
                    },
                }
            ],
        },
    )

    assert response.status_code == 200
    assert len(dispatch_calls) == 1
    assert dispatch_calls[0]["decision"] == "bank_statement_parse"
    assert dispatch_calls[0]["job_type"] == "bank_statement_parse"
    assert dispatch_calls[0]["channel"] == "team_bot"
    assert dispatch_calls[0]["role"] == "employee"
    assert sent_messages
    assert "started OCR intake" not in str(sent_messages[0]["text"])
    assert sent_messages[0]["text"] == (
        "I saved the Teams file, but bank statement intake is only available "
        "to finance or owner accounts."
    )

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(source_files).where(
                    source_files.c.id == dispatch_calls[0]["source_file_id"]
                )
            )
            .mappings()
            .one()
        )

    assert row["company_id"] == "company_demo"
    assert row["source_channel"] == "team_bot"
    assert row["mime_type"] == "text/csv"
    assert row["file_size"] == len(CSV_BYTES)


@pytest.mark.parametrize(
    ("results", "expected_text"),
    [
        (
            [
                bot_runtime._AttachmentIntakeResult(
                    attachment_name="receipt-a.png",
                    source_file_id="source-file-a",
                    job_id="job-a",
                    task_state="queued",
                    status="accepted",
                ),
                bot_runtime._AttachmentIntakeResult(
                    attachment_name="receipt-b.png",
                    source_file_id="source-file-b",
                    job_id=None,
                    task_state=None,
                    status="stored",
                    reason_code="attachment_dispatch_failed",
                ),
            ],
            "I saved 2 of 2 files from Teams. OCR intake started for 1. "
            "Open Tasks to track the results: https://app.keeya.test/teams/tasks",
        ),
        (
            [
                bot_runtime._AttachmentIntakeResult(
                    attachment_name="receipt-a.png",
                    source_file_id="source-file-a",
                    job_id=None,
                    task_state=None,
                    status="stored",
                    reason_code="attachment_dispatch_failed",
                )
            ],
            "I saved the Teams file, but OCR intake did not start. "
            "Please upload it again from Tasks: https://app.keeya.test/teams/tasks",
        ),
        (
            [
                bot_runtime._AttachmentIntakeResult(
                    attachment_name="statement.csv",
                    source_file_id="source-file-a",
                    job_id=None,
                    task_state=None,
                    status="stored",
                    reason_code="bank_statement_forbidden",
                )
            ],
            "I saved the Teams file, but bank statement intake is only available "
            "to finance or owner accounts.",
        ),
        (
            [
                bot_runtime._AttachmentIntakeResult(
                    attachment_name="receipt-a.png",
                    source_file_id=None,
                    job_id=None,
                    task_state=None,
                    status="failed",
                    reason_code="attachment_download_failed",
                )
            ],
            "I could not save the Teams file for OCR intake. "
            "Please upload a PDF, JPG, PNG, or HEIC file under 10 MB.",
        ),
    ],
)
def test_attachment_upload_reply_uses_text_for_non_action_upload_states(
    results: list[bot_runtime._AttachmentIntakeResult],
    expected_text: str,
) -> None:
    """上传受理状态只是提示/追踪，不是需要用户直接操作的 Teams 卡片。"""

    reply = bot_runtime._build_attachment_upload_reply(results)

    assert reply == expected_text


def test_teams_bot_message_endpoint_returns_text_for_unsupported_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不支持的附件是提示类回复，应保持文本，不渲染成 Teams 操作卡片。"""

    sent_text_messages: list[dict[str, object]] = []

    async def fake_send_bot_message(**payload: object) -> None:
        sent_text_messages.append(dict(payload))

    monkeypatch.setattr("keeya_api.teams.bot_runtime.send_bot_message", fake_send_bot_message)
    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-unsupported-attachment",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>Please process this file</div>",
            "from": {
                "id": "teams-user-employee-upload",
                "name": "Employee Upload",
                "aadObjectId": "object-employee-upload",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-employee-upload"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
            "attachments": [
                {
                    "name": "notes.txt",
                    "contentType": "text/plain",
                    "content": "plain text is not an OCR intake file",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert sent_text_messages
    assert sent_text_messages[0]["text"] == (
        "I can only process PDF, JPG, PNG, or HEIC files from Teams. "
        "Please upload one of those formats under 10 MB."
    )


def test_teams_bot_message_endpoint_dedupes_retried_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bot Framework 重试同一 activity 时，后端不能重复调用模型或重复发消息。"""

    captured_runs: list[dict[str, Any]] = []
    stream_starts: list[dict[str, object]] = []

    def fake_stream_copilot_chat_reply(**payload: object):
        captured_runs.append(dict(payload))
        yield "model reply"
        return CopilotChatReply(
            text="model reply",
            result={"reply_kind": "provider_text", "status": "ok"},
        )

    async def fake_start_bot_message_stream(**payload: object) -> object:
        stream_starts.append(dict(payload))
        return type("Handle", (), {"stream_id": "stream-1", "sequence": 1})()

    async def fake_continue_bot_message_stream(**_: object) -> None:
        return None

    async def fake_finish_bot_message_stream(**_: object) -> None:
        return None

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fake_stream_copilot_chat_reply,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.start_bot_message_stream",
        fake_start_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.continue_bot_message_stream",
        fake_continue_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.finish_bot_message_stream",
        fake_finish_bot_message_stream,
    )
    client = TestClient(create_app())
    payload = {
        "type": "message",
        "id": "activity-retry-1",
        "serviceUrl": "https://smba.trafficmanager.net/emea/",
        "channelId": "msteams",
        "text": "<div>666</div>",
        "from": {
            "id": "teams-user-employee-1",
            "name": "Employee One",
            "aadObjectId": "object-employee-1",
        },
        "recipient": {"id": "bot-app-1", "name": "Keeya"},
        "conversation": {"id": "conversation-employee-1"},
        "channelData": {"tenant": {"id": "tenant-demo"}},
    }

    first_response = client.post("/teams/bot/messages", json=payload)
    retry_response = client.post("/teams/bot/messages", json=payload)

    assert first_response.status_code == 200
    assert retry_response.status_code == 200
    assert len(captured_runs) == 1
    assert len(stream_starts) == 1


def test_teams_bot_message_endpoint_dedupes_same_message_with_new_activity_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 用新 activity id 重投同一用户文本时，也不能重复进入模型链路。"""

    captured_runs: list[dict[str, Any]] = []
    stream_starts: list[dict[str, object]] = []

    def fake_stream_copilot_chat_reply(**payload: object):
        captured_runs.append(dict(payload))
        yield "model reply"
        return CopilotChatReply(
            text="model reply",
            result={"reply_kind": "provider_text", "status": "ok"},
        )

    async def fake_start_bot_message_stream(**payload: object) -> object:
        stream_starts.append(dict(payload))
        return type("Handle", (), {"stream_id": "stream-1", "sequence": 1})()

    async def fake_continue_bot_message_stream(**_: object) -> None:
        return None

    async def fake_finish_bot_message_stream(**_: object) -> None:
        return None

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fake_stream_copilot_chat_reply,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.start_bot_message_stream",
        fake_start_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.continue_bot_message_stream",
        fake_continue_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.finish_bot_message_stream",
        fake_finish_bot_message_stream,
    )
    client = TestClient(create_app())
    payload = {
        "type": "message",
        "id": "activity-retry-1",
        "serviceUrl": "https://smba.trafficmanager.net/emea/",
        "channelId": "msteams",
        "text": "<div>666</div>",
        "from": {
            "id": "teams-user-employee-1",
            "name": "Employee One",
            "aadObjectId": "object-employee-1",
        },
        "recipient": {"id": "bot-app-1", "name": "Keeya"},
        "conversation": {"id": "conversation-employee-1"},
        "channelData": {"tenant": {"id": "tenant-demo"}},
    }

    first_response = client.post("/teams/bot/messages", json=payload)
    retry_payload = {**payload, "id": "activity-retry-2"}
    retry_response = client.post("/teams/bot/messages", json=retry_payload)

    assert first_response.status_code == 200
    assert retry_response.status_code == 200
    assert len(captured_runs) == 1
    assert len(stream_starts) == 1


def test_teams_bot_message_endpoint_ignores_bot_originated_echo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Connector 把 bot 自己的发言回推回来时，后端不能当用户消息再回复一轮。"""

    captured_runs: list[dict[str, Any]] = []
    sent_messages: list[dict[str, object]] = []

    def fake_stream_copilot_chat_reply(**payload: object):
        captured_runs.append(dict(payload))
        yield "model reply"
        return CopilotChatReply(
            text="model reply",
            result={"reply_kind": "provider_text", "status": "ok"},
        )

    async def fake_send_bot_message(**payload: object) -> None:
        sent_messages.append(dict(payload))

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fake_stream_copilot_chat_reply,
    )
    monkeypatch.setattr("keeya_api.teams.bot_runtime.send_bot_message", fake_send_bot_message)
    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-bot-echo-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>model reply</div>",
            "from": {
                "id": "28:bot-app-1",
                "name": "Keeya",
                "aadObjectId": "bot-app-1",
            },
            "recipient": {"id": "teams-user-employee-1", "name": "Employee One"},
            "conversation": {"id": "conversation-employee-1"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
        },
    )

    assert response.status_code == 200
    assert captured_runs == []
    assert sent_messages == []


def test_teams_bot_message_endpoint_keeps_stable_binding_identity_for_long_channel_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 Teams opaque id 过长时，不应覆盖稳定绑定身份或写爆 varchar 字段。"""

    sent_messages: list[dict[str, object]] = []
    long_channel_user_id = "29:" + ("u" * 180)
    long_conversation_id = "a:" + ("c" * 180)

    def fake_stream_copilot_chat_reply(**_: object):
        yield "ok"
        return CopilotChatReply(text="ok", result={"reply_kind": "provider_text"})

    async def fake_start_bot_message_stream(**payload: object) -> object:
        sent_messages.append(dict(payload))
        return type("Handle", (), {"stream_id": "stream-1", "sequence": 1})()

    async def fake_continue_bot_message_stream(**_: object) -> None:
        return None

    async def fake_finish_bot_message_stream(**_: object) -> None:
        return None

    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.stream_copilot_chat_reply",
        fake_stream_copilot_chat_reply,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.start_bot_message_stream",
        fake_start_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.continue_bot_message_stream",
        fake_continue_bot_message_stream,
    )
    monkeypatch.setattr(
        "keeya_api.teams.bot_runtime.finish_bot_message_stream",
        fake_finish_bot_message_stream,
    )
    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-long-channel-ids",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "hi keeya",
            "from": {
                "id": long_channel_user_id,
                "name": "Employee One",
                "aadObjectId": "object-employee-1",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": long_conversation_id},
            "channelData": {"tenant": {"id": "tenant-demo"}},
        },
    )

    assert response.status_code == 200
    assert sent_messages[0]["recipient_id"] == long_channel_user_id

    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_object_id == "object-employee-1",
            )
        ).mappings().one()

    assert binding_row["teams_user_id"] == "teams-user-employee-1"
    assert binding_row["teams_conversation_id"] is None
    assert binding_row["conversation_reference"] == {
        "service_url": "https://smba.trafficmanager.net/emea/",
        "conversation_id": long_conversation_id,
        "bot_id": "bot-app-1",
    }


def test_teams_bot_message_endpoint_returns_link_help_when_binding_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未命中绑定时也要回复可操作提示，而不是静默丢弃消息。"""

    sent_messages: list[dict[str, object]] = []

    async def fake_send_bot_message(**payload: object) -> None:
        sent_messages.append(dict(payload))

    monkeypatch.setattr("keeya_api.teams.bot_runtime.send_bot_message", fake_send_bot_message)
    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-2",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "hello",
            "from": {
                "id": "teams-user-unbound-1",
                "name": "Unbound User",
                "aadObjectId": "object-unbound-1",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-unbound-1"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
        },
    )

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert sent_messages[0]["text"] == (
        "Keeya received your message, but this Teams account is not linked yet. "
        "Ask your admin to finish Teams sync, then open Tasks: https://app.keeya.test/teams/tasks"
    )


def test_teams_bot_message_endpoint_logs_receive_and_transport_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Teams webhook 到达后端时，应在控制台留下入站与发送失败诊断日志。"""

    caplog.set_level(logging.INFO, logger="keeya_api.routers.teams_bot")
    client = TestClient(create_app())

    response = client.post(
        "/teams/bot/messages",
        json={
            "type": "message",
            "id": "activity-diagnostic-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "diagnostic text should not be logged",
            "from": {
                "id": "teams-user-unbound-diagnostic",
                "name": "Unbound User",
                "aadObjectId": "object-unbound-diagnostic",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": "conversation-diagnostic-1"},
            "channelData": {"tenant": {"id": "tenant-demo"}},
        },
    )

    assert response.status_code == 503
    assert "teams_bot_webhook_received" in caplog.text
    assert "teams_bot_webhook_transport_failed" in caplog.text
    assert "activity-diagnostic-1" in caplog.text
    assert "conversation-diagnostic-1" in caplog.text
    assert "diagnostic text should not be logged" not in caplog.text
