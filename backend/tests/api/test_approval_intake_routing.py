"""Main Chat 审批准备路由测试。

这些测试守护 20260422-03 的核心边界：
1. Main Chat 只能把报销 / 外部服务购买意图映射到 20260422-02 草稿 intake；
2. 聊天文本只能作为用途说明，不能成为金额、供应商、日期或付款事实；
3. provider 伪造的审批决策、正式提交或付款工具必须在 Main Chat 执行层 fail closed。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine

from keeya_api.application import approval_submission_intake, copilot_orchestrator
from keeya_api.application.approval_submit_card_mapper import (
    build_approval_submit_card_from_detail_response,
)
from keeya_api.application.copilot_chat import build_copilot_chat_reply
from keeya_api.application.copilot_chat_tools import build_main_chat_tool_executor
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra import recent_upload_index
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import companies, metadata, source_files

_REQUEST_SOURCE_BY_CHANNEL = {
    Channel.DESKTOP: RequestSource.CHAT,
    Channel.TEAM_BOT: RequestSource.BOT_CARD,
    Channel.SHARE: RequestSource.PAGE_ACTION,
    Channel.SYSTEM: RequestSource.SCHEDULER,
}


class _DraftResponse:
    """轻量模拟 20260422-02 service 返回，避免本测试关心草稿持久化细节。"""

    def __init__(
        self,
        *,
        source_file_id: str,
        approval_intent: str,
        ticket_overrides: dict[str, object] | None = None,
        workflow_context: dict[str, object] | None = None,
        message: str = "approval draft accepted",
    ) -> None:
        self._source_file_id = source_file_id
        self._approval_intent = approval_intent
        self._ticket_overrides = ticket_overrides or {}
        self._workflow_context = workflow_context or {}
        self._message = message

    def model_dump(self, *, mode: str = "json") -> dict[str, object]:
        assert mode == "json"
        ticket_type = {
            "external_service_purchase": "external_service_purchase",
            "customer_collection": "customer_collection",
        }.get(self._approval_intent, "expense")
        ticket = {
            "id": f"approval_{self._source_file_id}",
            "status": "draft",
            "current_node": "applicant_draft",
            "ticket_type": ticket_type,
            "source_doc_id": self._source_file_id,
            "ticket_version": 1,
        }
        ticket.update(self._ticket_overrides)
        workflow_context = {
            "approval_intent": self._approval_intent,
            "draft_missing_fields": [],
        }
        workflow_context.update(self._workflow_context)
        return {
            "accepted": True,
            "message": self._message,
            "ticket": ticket,
            "workflow_context": workflow_context,
        }


@pytest.fixture(autouse=True)
def clear_recent_upload_index_between_tests() -> Iterator[None]:
    """隔离 Main Chat 最近上传索引，避免无附件测试复用前序用例材料。"""
    recent_upload_index.clear()
    yield
    recent_upload_index.clear()


class _TicketModelDumpStub:
    """为 mapper 单元测试提供最小 ticket.model_dump 形态。"""

    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def model_dump(self, *, mode: str = "json") -> dict[str, object]:
        assert mode == "json"
        return dict(self._payload)


def _auth_context(
    *,
    role: AppRole = AppRole.FINANCE,
    channel: Channel = Channel.DESKTOP,
    allowed_actions: list[str] | None = None,
) -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=allowed_actions or ["task.view_self", "expense.submit"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=channel,
        session_id=parse_session_identifier(
            f"local:{channel.value}:finance-session",
            channel,
        ),
        request_source=_REQUEST_SOURCE_BY_CHANNEL[channel],
        share_scope=None,
    )


def _payload(
    message_text: str,
    *,
    filename: str = "invoce Maik Bollig-1.pdf",
    locale: str | None = None,
    mime_type: str = "application/pdf",
    message_id: str | None = "msg_user_1",
    run_id: str = "run_main_chat_approval_intake",
    source_file_id: str | None = "source_file_invoice_1",
    module_hint: str | None = None,
    auto_dispatched_job: dict[str, str] | None = None,
) -> dict[str, Any]:
    content: object = message_text
    if source_file_id is not None:
        metadata: dict[str, object] = {
            "filename": filename,
            "mime_type": mime_type,
            "source_file_id": source_file_id,
        }
        if auto_dispatched_job is not None:
            metadata["auto_dispatched_job"] = auto_dispatched_job
        content = [
            {"type": "text", "text": message_text},
            {
                "type": "document",
                "source": {
                    "type": "url",
                    "value": f"/source-files/{source_file_id}/download",
                    "mimeType": mime_type,
                },
                "metadata": metadata,
            },
        ]
    state: dict[str, object] = {}
    if module_hint is not None:
        state["module_hint"] = module_hint
    return {
        "threadId": "keeya-main-chat",
        "runId": run_id,
        **({"locale": locale} if locale is not None else {}),
        "messages": [
            {
                **({"id": message_id} if message_id is not None else {}),
                "role": "user",
                "content": content,
            }
        ],
        "tools": [],
        "context": [],
        "state": state,
        "forwardedProps": {},
    }


def test_main_chat_expense_claim_reply_uses_english_locale_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """英文 locale 下，审批准备摘要必须返回英文而不是中文。"""

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        # 中文注释：这个断言同时守住 locale 透传链路。
        # Main Chat 请求里已经有 `locale=en-US` 时，本地审批准备 adapter
        # 必须把它继续传给 draft intake，而不是静默丢失后退回硬编码中文。
        assert request.locale == "en-US"
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
            workflow_context={
                "locale": "en-US",
                "draft_missing_fields": [],
                "ocr_evidence_blocking_codes": [],
                "ocr_evidence_consumer_readiness": "ready",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_invoice_1",
                        "invoice_id": "invoice_confirmed_1",
                        "verification_status": "PASS",
                        "confirmation_status": "confirmed",
                        "evidence_status": "confirmed",
                        "display_status": "已识别",
                        "supplier_name": "A & MT Anlagen & Maschinen Technology",
                        "invoice_date": "2018-11-01",
                        "amount_ttc": 1800.0,
                        "currency": "EUR",
                        "warning_codes": [],
                        "blocking_codes": [],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("I want to get reimbursed", locale="en-US"),
    )

    assert reply.text == (
        "I put together an approval draft from the uploaded materials. "
        "Please review it before submitting."
    )


def test_main_chat_expense_claim_reply_defaults_to_english_when_locale_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批准备链路未收到 locale 时，必须回退英文，不能再回退中文。"""

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        assert request.locale == "en-US"
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
            workflow_context={
                "locale": "en-US",
                "draft_missing_fields": [],
                "ocr_evidence_blocking_codes": [],
                "ocr_evidence_consumer_readiness": "ready",
                "ocr_evidence_items": [],
            },
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("I want to get reimbursed", locale=None),
    )

    assert reply.text == (
        "I put together an approval draft from the uploaded materials. "
        "Please review it before submitting. "
        "The ticket is still a draft. Some evidence still needs confirmation, "
        "and the system has not submitted a formal approval."
    )


def _seed_formal_source_filename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    source_file_id: str,
    original_filename: str,
    mime_type: str = "application/pdf",
) -> None:
    database_url = f"sqlite:///{tmp_path / 'approval-intake-source-files.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id="company_demo",
                storage_key=f"source_files/company_demo/{source_file_id}.pdf",
                original_filename=original_filename,
                mime_type=mime_type,
                file_size=1024,
                checksum=f"checksum-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_finance_1",
                created_at=now,
                updated_at=now,
            )
        )
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()


def test_main_chat_expense_claim_prepares_approval_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "actor_id": auth_context.actor_id,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
                "purpose_description": request.purpose_description,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销这张午餐发票"),
    )

    assert calls == [
        {
            "actor_id": "user_finance_1",
            "source_file_id": "source_file_invoice_1",
            "approval_intent": "expense",
            "purpose_description": "我要报销这张午餐发票",
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["approval_route"] == "expense_claim"
    assert reply.result["approval_intent"] == "expense"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False
    assert "I put together an approval draft from the uploaded materials" in reply.text
    assert "paid" not in reply.text.lower()
    assert "submitted approval" not in reply.text.lower()


def test_main_chat_approval_request_instance_uses_latest_user_message_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一用户消息重试应复用同一 approval request instance。"""
    calls: list[str | None] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        calls.append(request.approval_request_instance_id)
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    payload = _payload("我要报销这张午餐发票", message_id="msg_user_reuse_instance_1")
    build_copilot_chat_reply(auth_context=_auth_context(), request_payload=payload)
    build_copilot_chat_reply(auth_context=_auth_context(), request_payload=payload)

    assert calls == ["msg_user_reuse_instance_1", "msg_user_reuse_instance_1"]


def test_main_chat_approval_request_instance_falls_back_to_run_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧 payload 缺少 message id 时，runId 应作为稳定实例 fallback。"""
    calls: list[str | None] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        calls.append(request.approval_request_instance_id)
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload(
            "我要报销这张午餐发票",
            message_id=None,
            run_id="run_fallback_instance_1",
        ),
    )

    assert calls == ["run_fallback_instance_1"]
    assert reply.result["reply_kind"] == "approval_preparation_card"


def test_main_chat_owner_desktop_can_prepare_approval_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "role": auth_context.role.value,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    # owner 在 Desktop 主聊天应能发起审批准备卡；这是本次回归的核心场景。
    reply = build_copilot_chat_reply(
        auth_context=_auth_context(role=AppRole.OWNER),
        request_payload=_payload("我需要报销"),
    )

    assert calls == [
        {
            "role": "owner",
            "source_file_id": "source_file_invoice_1",
            "approval_intent": "expense",
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["approval_route"] == "expense_claim"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_main_chat_employee_desktop_can_prepare_approval_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "role": auth_context.role.value,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(role=AppRole.EMPLOYEE),
        request_payload=_payload("我需要报销"),
    )

    assert calls == [
        {
            "role": "employee",
            "source_file_id": "source_file_invoice_1",
            "approval_intent": "expense",
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["approval_route"] == "expense_claim"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


@pytest.mark.parametrize("channel", tuple(Channel))
def test_main_chat_any_channel_can_prepare_approval_draft(
    channel: Channel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "channel": auth_context.channel.value,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(role=AppRole.EMPLOYEE, channel=channel),
        request_payload=_payload("我需要报销"),
    )

    # 中文注释：审批草稿准备的可用性只由角色/allowed_actions 决定。
    # 不管是 desktop、team_bot、share 还是 system，channel 都只应该影响展示/记录，
    # 不应该把同样持有 `expense.submit` 的用户拦成 unsupported。
    assert calls == [
        {
            "channel": channel.value,
            "source_file_id": "source_file_invoice_1",
            "approval_intent": "expense",
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["approval_route"] == "expense_claim"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False
    assert "approval_intake_context_unsupported" not in reply.text


def test_main_chat_approval_intake_blocks_when_expense_submit_action_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(*_: object, **__: object) -> object:
        raise AssertionError("missing expense.submit must be blocked before draft service")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_if_called,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(
            role=AppRole.EMPLOYEE,
            allowed_actions=["task.view_self"],
        ),
        request_payload=_payload("我需要报销"),
    )

    assert reply.result["reply_kind"] == "approval_preparation_blocked"
    assert reply.result["reason_code"] == "approval_intake_submit_permission_required"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_main_chat_supplier_payment_maps_to_external_service_purchase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        _ = auth_context
        calls.append(str(request.approval_intent))
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("申请支付供应商云服务费"),
    )

    assert calls == ["external_service_purchase"]
    assert reply.result["approval_route"] == "service_purchase_request"
    assert reply.result["payment_executed"] is False
    assert "payment executed" not in reply.text.lower()


def test_ambiguous_payment_without_material_needs_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(*_: object, **__: object) -> object:
        raise AssertionError("draft service must not be called for ambiguous payment")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_if_called,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要付款", source_file_id=None),
    )

    assert reply.result["status"] == "needs_input"
    assert reply.result["reply_kind"] == "approval_preparation_needs_input"
    assert reply.result["reason_code"] == "approval_intake_source_file_required"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_expense_intent_without_material_mentions_missing_receipt_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 中文注释：这里守护截图里的真实回归场景。
    # 当用户已经明确说“我要报销”时，Main Chat 可以继续要求 source_file，
    # 但不能把回复写成“还需要明确报销或外部服务购买意图”，否则会把已识别
    # 的报销意图错误表述成“意图不清”。
    def fail_if_called(*_: object, **__: object) -> object:
        raise AssertionError("draft service must not be called when source_file is missing")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_if_called,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销", source_file_id=None),
    )

    assert reply.result["status"] == "needs_input"
    assert reply.result["reply_kind"] == "approval_preparation_needs_input"
    assert reply.result["reason_code"] == "approval_intake_source_file_required"
    assert "expense approval" in reply.text
    assert "registered evidence file" in reply.text
    assert "external service purchase" not in reply.text


def test_recent_upload_fallback_source_file_is_passed_to_draft_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.application import chat_attachment_context
    from keeya_api.infra import recent_upload_index

    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "actor_id": auth_context.actor_id,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        recent_upload_index,
        "list_recent",
        lambda **_: ["source_file_recent_1"],
    )
    monkeypatch.setattr(
        chat_attachment_context,
        "_filter_accessible_source_files",
        lambda **kwargs: list(kwargs["source_file_ids"]),
    )
    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要付款", source_file_id=None),
    )

    assert calls == [
        {
            "actor_id": "user_finance_1",
            "source_file_id": "source_file_recent_1",
            "approval_intent": "external_service_purchase",
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["source_file_id"] == "source_file_recent_1"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_approval_intake_returns_card_without_inline_ocr_processing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    processed_jobs: list[dict[str, str]] = []
    scheduled_jobs: list[dict[str, object]] = []
    auto_dispatched_job = {
        "job_id": "job_invoice_auto_1",
        "job_type": "invoice_ocr",
        "task_state": "queued",
    }

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "actor_id": auth_context.actor_id,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    def fake_process_auto_dispatched_ocr_job_once(
        auth_context: AuthContext,
        job: dict[str, str],
    ) -> object:
        _ = auth_context
        processed_jobs.append(dict(job))
        return None

    def fake_schedule_approval_intake_auto_dispatched_jobs(
        auth_context: AuthContext,
        *,
        fallback_source_file_id: str | None,
        fallback_job: dict[str, str] | None,
        request_source_file_ids: list[str],
    ) -> None:
        scheduled_jobs.append(
            {
                "actor_id": auth_context.actor_id,
                "fallback_job": fallback_job,
                "fallback_source_file_id": fallback_source_file_id,
                "request_source_file_ids": list(request_source_file_ids),
            }
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )
    monkeypatch.setattr(
        copilot_orchestrator,
        "_process_auto_dispatched_ocr_job_once",
        fake_process_auto_dispatched_ocr_job_once,
    )
    monkeypatch.setattr(
        copilot_orchestrator,
        "_schedule_approval_intake_auto_dispatched_jobs",
        fake_schedule_approval_intake_auto_dispatched_jobs,
        raising=False,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload(
            "我要报销这张发票",
            auto_dispatched_job=auto_dispatched_job,
        ),
    )

    assert processed_jobs == []
    assert scheduled_jobs == [
        {
            "actor_id": "user_finance_1",
            "fallback_job": auto_dispatched_job,
            "fallback_source_file_id": "source_file_invoice_1",
            "request_source_file_ids": ["source_file_invoice_1"],
        }
    ]
    assert calls == [
        {
            "actor_id": "user_finance_1",
            "source_file_id": "source_file_invoice_1",
            "approval_intent": "expense",
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["approval_route"] == "expense_claim"
    assert "auto_processed_ocr_job" not in reply.result
    assert "auto_processed_ocr_jobs" not in reply.result
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_approval_intake_binds_all_source_files_before_ocr_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """多凭证审批卡应先绑定全部附件，不等待本次附件里的 OCR job 完成。"""

    from keeya_api.application import chat_attachment_context

    calls: list[dict[str, object]] = []
    processed_jobs: list[dict[str, str]] = []
    scheduled_jobs: list[dict[str, object]] = []
    auto_dispatched_jobs = [
        {
            "job_id": "job_invoice_auto_1",
            "job_type": "invoice_ocr",
            "task_state": "queued",
        },
        {
            "job_id": "job_invoice_auto_2",
            "job_type": "invoice_ocr",
            "task_state": "queued",
        },
        {
            "job_id": "job_invoice_auto_3",
            "job_type": "invoice_ocr",
            "task_state": "queued",
        },
    ]
    source_file_ids = [
        "source_file_invoice_1",
        "source_file_invoice_2",
        "source_file_invoice_3",
    ]

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "actor_id": auth_context.actor_id,
                "source_file_id": request.source_file_id,
                "source_file_ids": list(request.source_file_ids),
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    def fake_process_auto_dispatched_ocr_job_once(
        auth_context: AuthContext,
        job: dict[str, str],
    ) -> object:
        _ = auth_context
        processed_jobs.append(dict(job))
        return None

    def fake_schedule_approval_intake_auto_dispatched_jobs(
        auth_context: AuthContext,
        *,
        fallback_source_file_id: str | None,
        fallback_job: dict[str, str] | None,
        request_source_file_ids: list[str],
    ) -> None:
        scheduled_jobs.append(
            {
                "actor_id": auth_context.actor_id,
                "fallback_job": fallback_job,
                "fallback_source_file_id": fallback_source_file_id,
                "request_source_file_ids": list(request_source_file_ids),
            }
        )

    def fake_load_active_auto_dispatched_jobs(
        *,
        company_id: str,
        source_file_ids: list[str],
    ) -> list[tuple[str, dict[str, str]]]:
        _ = company_id
        jobs_by_source_file_id = dict(zip(source_file_ids, auto_dispatched_jobs, strict=True))
        return [
            (source_file_id, jobs_by_source_file_id[source_file_id])
            for source_file_id in source_file_ids
            if source_file_id in jobs_by_source_file_id
        ]

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )
    monkeypatch.setattr(
        copilot_orchestrator,
        "_process_auto_dispatched_ocr_job_once",
        fake_process_auto_dispatched_ocr_job_once,
    )
    monkeypatch.setattr(
        copilot_orchestrator,
        "_schedule_approval_intake_auto_dispatched_jobs",
        fake_schedule_approval_intake_auto_dispatched_jobs,
        raising=False,
    )
    monkeypatch.setattr(
        chat_attachment_context,
        "load_active_auto_dispatched_jobs",
        fake_load_active_auto_dispatched_jobs,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload={
            **_payload("我要报销这三张发票"),
            "messages": [
                {
                    "id": "msg_user_1",
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "我要报销这三张发票"},
                        *[
                            {
                                "type": "document",
                                "source": {
                                    "type": "url",
                                    "value": f"/source-files/{source_file_id}/download",
                                    "mimeType": "application/pdf",
                                },
                                "metadata": {
                                    "auto_dispatched_job": job,
                                    "filename": f"voucher-{index}.pdf",
                                    "mime_type": "application/pdf",
                                    "source_file_id": source_file_id,
                                },
                            }
                            for index, (source_file_id, job) in enumerate(
                                zip(source_file_ids, auto_dispatched_jobs, strict=True),
                                start=1,
                            )
                        ],
                    ],
                }
            ],
        },
    )

    assert processed_jobs == []
    assert scheduled_jobs == [
        {
            "actor_id": "user_finance_1",
            "fallback_job": auto_dispatched_jobs[0],
            "fallback_source_file_id": "source_file_invoice_1",
            "request_source_file_ids": source_file_ids,
        }
    ]
    assert calls == [
        {
            "actor_id": "user_finance_1",
            "source_file_id": "source_file_invoice_1",
            "source_file_ids": source_file_ids,
        }
    ]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["source_file_ids"] == source_file_ids
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_approval_intake_background_scheduler_only_starts_invoice_ocr_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批卡先返回后，只允许后台推进 invoice OCR，不触碰银行流水 job。"""

    from keeya_api.application import chat_attachment_context

    invoice_job = {
        "job_id": "job_invoice_auto_1",
        "job_type": "invoice_ocr",
        "task_state": "queued",
    }
    duplicate_invoice_job = {
        "job_id": "job_invoice_auto_1",
        "job_type": "invoice_ocr",
        "task_state": "queued",
    }
    bank_job = {
        "job_id": "job_bank_auto_1",
        "job_type": "bank_statement_parse",
        "task_state": "queued",
    }
    scheduled_batches: list[list[tuple[str, dict[str, str]]]] = []

    def fake_load_active_auto_dispatched_jobs(
        *,
        company_id: str,
        source_file_ids: list[str],
    ) -> list[tuple[str, dict[str, str]]]:
        assert company_id == "company_demo"
        assert source_file_ids == [
            "source_file_invoice_1",
            "source_file_bank_1",
            "source_file_invoice_2",
        ]
        return [
            ("source_file_invoice_1", invoice_job),
            ("source_file_bank_1", bank_job),
            ("source_file_invoice_2", duplicate_invoice_job),
        ]

    def fake_start_background_ocr_processing(
        auth_context: AuthContext,
        jobs: list[tuple[str, dict[str, str]]],
    ) -> None:
        assert auth_context.actor_id == "user_finance_1"
        scheduled_batches.append(jobs)

    monkeypatch.setattr(
        chat_attachment_context,
        "load_active_auto_dispatched_jobs",
        fake_load_active_auto_dispatched_jobs,
    )
    monkeypatch.setattr(
        copilot_orchestrator,
        "_start_approval_intake_background_ocr_processing",
        fake_start_background_ocr_processing,
        raising=False,
    )

    copilot_orchestrator._schedule_approval_intake_auto_dispatched_jobs(
        _auth_context(),
        fallback_source_file_id="source_file_invoice_1",
        fallback_job=invoice_job,
        request_source_file_ids=[
            "source_file_invoice_1",
            "source_file_bank_1",
            "source_file_invoice_2",
        ],
    )

    assert scheduled_batches == [[("source_file_invoice_1", invoice_job)]]


def test_current_message_attachment_does_not_merge_stale_context_source_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新消息显式带附件时，审批卡只绑定当前消息的凭证。"""

    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "actor_id": auth_context.actor_id,
                "source_file_id": request.source_file_id,
                "source_file_ids": list(request.source_file_ids),
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    payload = _payload(
        "报销一下吧",
        source_file_id="source_file_current_invoice",
    )
    payload["context"] = [
        {
            "source_file_id": "source_file_previous_invoice",
            "source_file_ids": [
                "source_file_previous_invoice",
                "source_file_older_invoice",
            ],
        }
    ]

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=payload,
    )

    assert calls == [
        {
            "actor_id": "user_finance_1",
            "source_file_id": "source_file_current_invoice",
            "source_file_ids": ["source_file_current_invoice"],
        }
    ]
    assert reply.result["source_file_id"] == "source_file_current_invoice"
    assert reply.result["source_file_ids"] == ["source_file_current_invoice"]
    assert reply.result["reply_kind"] == "approval_preparation_card"


@pytest.mark.parametrize(
    (
        "message_text",
        "ticket_overrides",
        "evidence_item",
        "blocking_codes",
        "expected_route",
        "expected_intent",
        "expected_card_status",
        "expected_display_status",
        "expected_submit_enabled",
    ),
    [
        (
            "我要报销这张发票",
            {
                "amount_minor": 82000,
                "currency": "EUR",
                "counterparty_name": "ACME SAS",
                "expected_date": "2019-08-05",
            },
            {
                "source_file_id": "source_file_invoice_1",
                "invoice_id": "invoice_confirmed_1",
                "verification_status": "PASS",
                "confirmation_status": "confirmed",
                "evidence_status": "confirmed",
                "supplier_name": "ACME SAS",
                "invoice_date": "2019-08-05",
                "amount_ttc": 820.0,
                "currency": "EUR",
                "voucher_type": "发票",
                "warning_codes": [],
                "blocking_codes": [],
            },
            [],
            "expense_claim",
            "expense",
            "recognized",
            "Recognized",
            True,
        ),
        (
            "我要报销这张发票",
            {},
            {
                "source_file_id": "source_file_invoice_1",
                "invoice_id": "invoice_warn_1",
                "verification_status": "WARN",
                "confirmation_status": "pending_review",
                "evidence_status": "pending_confirmation",
                "supplier_name": "ACME SAS",
                "invoice_date": "2019-08-05",
                "amount_ttc": 820.0,
                "currency": "EUR",
                "voucher_type": "发票",
                "warning_codes": [],
                "blocking_codes": ["ocr_evidence_pending_confirmation"],
            },
            ["ocr_evidence_pending_confirmation"],
            "expense_claim",
            "expense",
            "needs_review",
            "Review",
            False,
        ),
        (
            "申请支付供应商发票",
            {},
            {
                "source_file_id": "source_file_invoice_1",
                "invoice_id": "invoice_fail_1",
                "verification_status": "FAIL",
                "confirmation_status": "pending_upload",
                "evidence_status": "failed",
                "supplier_name": None,
                "invoice_date": None,
                "amount_ttc": None,
                "currency": None,
                "voucher_type": None,
                "warning_codes": [],
                "blocking_codes": ["ocr_evidence_failed"],
            },
            ["ocr_evidence_failed"],
            "service_purchase_request",
            "external_service_purchase",
            "needs_review",
            "Review",
            False,
        ),
        (
            "我要付款",
            {},
            {
                "source_file_id": "source_file_invoice_1",
                "invoice_id": None,
                "verification_status": None,
                "confirmation_status": None,
                "evidence_status": "missing_ocr_result",
                "supplier_name": None,
                "invoice_date": None,
                "amount_ttc": None,
                "currency": None,
                "voucher_type": None,
                "warning_codes": [],
                "blocking_codes": ["ocr_evidence_missing_ocr_result"],
            },
            ["ocr_evidence_missing_ocr_result"],
            "service_purchase_request",
            "external_service_purchase",
            "processing",
            "Processing",
            False,
        ),
    ],
)
def test_main_chat_approval_card_maps_all_ocr_evidence_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    message_text: str,
    ticket_overrides: dict[str, object],
    evidence_item: dict[str, object],
    blocking_codes: list[str],
    expected_route: str,
    expected_intent: str,
    expected_card_status: str,
    expected_display_status: str,
    expected_submit_enabled: bool,
) -> None:
    """Main Chat 审批卡必须由后端 evidence 状态驱动，不由 OCR 成功与否决定是否出现。"""

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        assert request.approval_intent == expected_intent
        readiness = "blocked" if blocking_codes else "ready"
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
            ticket_overrides=ticket_overrides,
            workflow_context={
                "draft_missing_fields": ["ocr_evidence"] if blocking_codes else [],
                "ocr_evidence_blocking_codes": blocking_codes,
                "ocr_evidence_consumer_readiness": readiness,
                "ocr_evidence_items": [evidence_item],
                "ocr_evidence_warnings": [],
                "purpose_description": request.purpose_description,
            },
            message="approval draft already submitted",
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload(message_text),
    )

    card = reply.result["approval_submit_card"]
    evidence_row = card["evidence_rows"][0]
    assert reply.result["reply_kind"] == "approval_preparation_card"
    assert reply.result["approval_route"] == expected_route
    assert reply.result["approval_intent"] == expected_intent
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False
    assert reply.result["prd09_side_effect"] is False
    # 中文注释：这段文案是 Main Chat 用户能直接看到的业务边界。
    # confirmed+recognized 凭证不应继续提示“可能需要复核”；非全 confirmed 时才提示
    # 部分凭证需要确认，但仍不承诺付款或正式审批已提交。
    if expected_card_status == "recognized":
        assert reply.text == (
            "I put together an approval draft from the uploaded materials. "
            "Please review it before submitting."
        )
        assert "复核" not in reply.text
        assert "still needs confirmation" not in reply.text
    else:
        assert reply.text == (
            "I put together an approval draft from the uploaded materials. "
            "Please review it before submitting. "
            "The ticket is still a draft. Some evidence still needs confirmation, "
            "and the system has not submitted a formal approval."
        )
    assert "payment executed" not in reply.text.lower()
    expected_ticket_type = (
        "external_service_purchase"
        if expected_intent == "external_service_purchase"
        else "expense"
    )
    assert card["ticket_type"] == expected_ticket_type
    assert evidence_row["card_status"] == expected_card_status
    assert evidence_row["display_status"] == expected_display_status
    assert evidence_row["blocking_codes"] == blocking_codes
    assert evidence_row["source_name"] == "invoce Maik Bollig-1.pdf"
    assert evidence_row["file_type"] == "pdf"
    assert evidence_row["mime_type"] == "application/pdf"
    assert evidence_row["voucher_type"] == evidence_item["voucher_type"]
    assert card["submit_action"]["enabled"] is expected_submit_enabled
    if expected_card_status == "processing":
        assert evidence_row["supplier_name"] is None
        assert evidence_row["invoice_date"] is None
        assert evidence_row["amount_ttc"] is None


def test_canonical_approval_submit_card_maps_failed_evidence_to_review() -> None:
    """canonical detail 刷新后的 FAIL 凭证也必须保持 Review 三态文案。"""

    card = build_approval_submit_card_from_detail_response(
        SimpleNamespace(
            ticket=_TicketModelDumpStub(
                {
                    "id": "approval_draft_failed_detail_1",
                    "status": "draft",
                    "ticket_type": "expense",
                    "ticket_version": 3,
                }
            ),
            workflow_context={
                "draft_missing_fields": [],
                "ocr_evidence_blocking_codes": [],
                "ocr_evidence_consumer_readiness": "ready",
                "ocr_evidence_items": [
                    {
                        "blocking_codes": [],
                        "evidence_status": "failed",
                        "source_file_id": "file_invoice_failed_detail_1",
                        "warning_codes": ["ocr_evidence_failed"],
                    }
                ],
            },
        )
    )

    evidence_row = card["evidence_rows"][0]
    assert evidence_row["card_status"] == "needs_review"
    assert evidence_row["display_status"] == "Review"
    assert evidence_row["severity"] == "warning"


def test_main_chat_approval_card_preserves_french_locale_for_teams_consumers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批草稿卡一旦命中法语 locale，后续 Teams 发卡/回刷也必须拿到同一语言。"""

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        assert request.locale == "fr-FR"
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
            workflow_context={
                "locale": "fr-FR",
                "draft_missing_fields": ["ocr_evidence"],
                "ocr_evidence_blocking_codes": ["ocr_evidence_missing_ocr_result"],
                "ocr_evidence_consumer_readiness": "blocked",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_invoice_1",
                        "invoice_id": "invoice_processing_fr_1",
                        "verification_status": None,
                        "confirmation_status": None,
                        "evidence_status": "missing_ocr_result",
                        "warning_codes": [],
                        "blocking_codes": ["ocr_evidence_missing_ocr_result"],
                    }
                ],
                "ocr_evidence_warnings": [],
                "purpose_description": request.purpose_description,
            },
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销这张发票", locale="fr-FR"),
    )

    card = reply.result["approval_submit_card"]
    evidence_row = card["evidence_rows"][0]

    assert card["locale"] == "fr-FR"
    assert evidence_row["card_status"] == "processing"
    assert evidence_row["display_status"] == "En cours"


def test_main_chat_repeated_upload_existing_submitted_ticket_is_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重复上传已提交审批单里的凭证时，聊天卡只能展示既有审批状态。

    AI 编辑注释：这个用例刻意让 OCR evidence 全部 confirmed，避免旧逻辑因为
    “凭证已识别”直接返回 draft 成功文案和可提交按钮。真正要守住的边界是
    ticket.status 已经不是 draft 后，Main Chat 不能再暗示用户确认后提交。
    """

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.actor_id == "user_finance_1"
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
            ticket_overrides={
                "amount_minor": 18500,
                "currency": "EUR",
                "current_node": "finance_review",
                "status": "pending_finance",
                "ticket_version": 2,
            },
            workflow_context={
                "draft_missing_fields": [],
                "ocr_evidence_blocking_codes": [],
                "ocr_evidence_consumer_readiness": "ready",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_invoice_1",
                        "invoice_id": "invoice_confirmed_1",
                        "verification_status": "PASS",
                        "confirmation_status": "confirmed",
                        "evidence_status": "confirmed",
                        "supplier_name": "Maik Bollig Restaurant",
                        "invoice_date": "2018-10-16",
                        "amount_ttc": 185.0,
                        "currency": "EUR",
                        "warning_codes": [],
                        "blocking_codes": [],
                    }
                ],
                "ocr_evidence_warnings": [],
                "purpose_description": request.purpose_description,
            },
            message="approval draft already submitted",
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销一下"),
    )

    card = reply.result["approval_submit_card"]
    assert reply.text == (
        "This evidence is already linked to an approval that has already been submitted "
        "and is currently under finance review. "
        "The system did not create a new draft or resubmit it."
    )
    assert "still a draft" not in reply.text
    assert "Please review it before submitting" not in reply.text
    assert reply.result["formal_approval_submitted"] is False
    assert card["status"] == "pending_finance"
    assert card["current_node"] == "finance_review"
    assert card["duplicate_existing_approval"] is True
    assert card["submit_action"]["enabled"] is False
    assert card["formal_approval_submitted"] is True
    assert card["evidence_rows"][0]["card_status"] == "recognized"


def test_main_chat_approval_card_prefers_formal_source_filename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批卡凭证行文件名必须优先来自正式 source_files，而不是聊天 metadata。"""
    _seed_formal_source_filename(
        tmp_path,
        monkeypatch,
        source_file_id="source_file_invoice_1",
        original_filename="正式原始凭证.pdf",
    )

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        assert auth_context.company_id == "company_demo"
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
            ticket_overrides={
                "amount_minor": 18500,
                "currency": "EUR",
            },
            workflow_context={
                "ocr_evidence_consumer_readiness": "ready",
                "ocr_evidence_items": [
                    {
                        "source_file_id": "source_file_invoice_1",
                        "invoice_id": "invoice_confirmed_1",
                        "verification_status": "PASS",
                        "confirmation_status": "confirmed",
                        "evidence_status": "confirmed",
                        "invoice_date": "2018-10-16",
                        "amount_ttc": 185.0,
                        "currency": "EUR",
                        "warning_codes": [],
                        "blocking_codes": [],
                    }
                ],
                "purpose_description": request.purpose_description,
            },
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销", filename="聊天临时文件名.pdf"),
    )

    evidence_row = reply.result["approval_submit_card"]["evidence_rows"][0]
    assert evidence_row["source_name"] == "正式原始凭证.pdf"
    assert evidence_row["mime_type"] == "application/pdf"
    assert evidence_row["file_type"] == "pdf"


def test_ocr_not_ready_from_draft_service_is_not_fabricated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> object:
        _ = auth_context, request
        raise HTTPException(
            status_code=409,
            detail={
                "reason_code": "approval_draft_ocr_not_ready",
                "blocking_codes": ["ocr_evidence_pending_confirmation"],
            },
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销这张发票"),
    )

    assert reply.result["status"] == "blocked"
    assert reply.result["reply_kind"] == "approval_preparation_blocked"
    assert reply.result["reason_code"] == "approval_draft_ocr_not_ready"
    assert reply.result["blocking_codes"] == ["ocr_evidence_pending_confirmation"]
    assert "draft" not in str(reply.result.get("approval_draft", {})).lower()


def test_approval_intake_tool_executor_fails_closed_for_forged_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(
            {
                "actor_id": auth_context.actor_id,
                "source_file_id": request.source_file_id,
                "approval_intent": request.approval_intent,
            }
        )
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    executor = build_main_chat_tool_executor(
        auth_context=_auth_context(),
        request_payload=_payload(
            "申请支付供应商云服务费",
            module_hint="approval_intake",
        ),
    )

    prepared = executor(
        "prepare_approval_submission_card",
        {
            "approval_route": "service_purchase_request",
            "source_file_id": "source_file_invoice_1",
            "purpose_description": "申请支付供应商云服务费",
        },
    )
    forged = executor("approve_request", {"ticket": {"ticket_id": "approval_1"}})

    assert prepared["status"] == "success"
    assert calls == [
        {
            "actor_id": "user_finance_1",
            "source_file_id": "source_file_invoice_1",
            "approval_intent": "external_service_purchase",
        }
    ]
    assert forged == {
        "status": "rejected",
        "skill": "approval_intake",
        "action": "approve_request",
        "payload": {
            "reason_code": "main_chat_tool_not_allowed",
            "allowed_functions": ["prepare_approval_submission_card"],
        },
    }


def test_local_tool_rejects_mismatched_source_file_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(*_: object, **__: object) -> object:
        raise AssertionError("source_file mismatch must fail before draft service")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_if_called,
    )
    executor = build_main_chat_tool_executor(
        auth_context=_auth_context(),
        request_payload=_payload("我要报销这张发票", module_hint="approval_intake"),
    )

    result = executor(
        "prepare_approval_submission_card",
        {
            "approval_route": "expense_claim",
            "source_file_id": "other_source_file",
            "purpose_description": "我要报销这张发票",
        },
    )

    assert result["status"] == "rejected"
    assert result["payload"]["reason_code"] == "source_file_context_mismatch"


def test_local_tool_rejects_unbound_source_file_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(*_: object, **__: object) -> object:
        raise AssertionError("tool argument source_file_id is not trusted context")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_if_called,
    )
    executor = build_main_chat_tool_executor(
        auth_context=_auth_context(),
        request_payload=_payload(
            "准备审批",
            source_file_id=None,
            module_hint="approval_intake",
        ),
    )

    result = executor(
        "prepare_approval_submission_card",
        {
            "approval_route": "expense_claim",
            "source_file_id": "source_file_argument_only",
            "purpose_description": "准备审批",
        },
    )

    assert result["status"] == "rejected"
    assert result["payload"]["reason_code"] == "source_file_context_required"


# ---------------------------------------------------------------------------
# customer_collection 路由测试（task 20260428-03）
# ---------------------------------------------------------------------------


def test_detect_collection_route_from_chinese_keyword() -> None:
    """中文"回款"关键词应映射到 customer_collection_request 路由。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route("帮我提交一笔回款申请", has_source_file=False)

    assert route is not None
    assert route.approval_route == "customer_collection_request"
    assert route.service_approval_intent == "customer_collection"
    assert route.reason_code == "customer_collection_request_detected"


def test_detect_collection_route_from_english_keyword() -> None:
    """英文 'customer collection' 关键词应映射到 customer_collection_request 路由。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route(
        "Please help me file a customer collection", has_source_file=True
    )

    assert route is not None
    assert route.approval_route == "customer_collection_request"
    assert route.service_approval_intent == "customer_collection"


def test_detect_collection_route_from_shouquan_keyword() -> None:
    """中文"收款"关键词也应路由到 customer_collection_request（从 out-of-scope 移出）。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route("提交收款确认审批", has_source_file=False)

    assert route is not None
    assert route.approval_route == "customer_collection_request"
    assert route.service_approval_intent == "customer_collection"


def test_detect_revenue_recognition_returns_reserved_blocked_route() -> None:
    """收入确认仍不开放审批，但必须显式返回 reserved 路由以阻止 OCR fallback。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route("销售收入确认", has_source_file=False)
    assert route is not None
    assert route.approval_route == "revenue_recognition_reserved"
    assert route.service_approval_intent is None
    assert route.reason_code == "revenue_recognition_future_reserved"

    english_route = detect_approval_intake_route("revenue recognition", has_source_file=False)
    assert english_route is not None
    assert english_route.approval_route == "revenue_recognition_reserved"
    assert english_route.service_approval_intent is None
    assert english_route.reason_code == "revenue_recognition_future_reserved"


def test_expense_route_zero_regression() -> None:
    """加入 collection 路由后，报销关键词仍正确映射到 expense_claim（零回归）。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route("我要报销这张午餐发票", has_source_file=True)

    assert route is not None
    assert route.approval_route == "expense_claim"
    assert route.service_approval_intent == "expense"


@pytest.mark.parametrize(
    "message",
    (
        "Je veux me faire rembourser ce reçu",
        "Prépare une note de frais avec le justificatif joint",
        "J'ai avancé cette dépense professionnelle",
        "Le justificatif joint correspond à une avance personnelle",
    ),
)
def test_detect_expense_route_from_french_keywords(message: str) -> None:
    """法语报销自然表达必须进入 expense_claim，而不是掉回普通 OCR 或闲聊。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route(message, has_source_file=True)

    assert route is not None
    assert route.approval_route == "expense_claim"
    assert route.service_approval_intent == "expense"
    assert route.reason_code == "expense_claim_detected"


@pytest.mark.parametrize(
    "message",
    (
        "Demande l'approbation de paiement pour le service cloud fournisseur",
        "Cette facture cloud est un achat de service externe",
        "Prépare l'approbation pour cet abonnement logiciel du prestataire",
        "Cette facture de prestation externalisée doit être validée",
    ),
)
def test_detect_service_purchase_route_from_french_keywords(message: str) -> None:
    """法语供应商服务购买表达必须进入 service_purchase_request。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route(message, has_source_file=True)

    assert route is not None
    assert route.approval_route == "service_purchase_request"
    assert route.service_approval_intent == "external_service_purchase"


def test_detect_collection_route_from_french_keywords_zero_regression() -> None:
    """补齐法语报销/服务购买时，既有法语回款关键词不能被误分流。"""
    from keeya_api.application.approval_intake_routing import detect_approval_intake_route

    route = detect_approval_intake_route("Paiement reçu du client", has_source_file=True)

    assert route is not None
    assert route.approval_route == "customer_collection_request"
    assert route.service_approval_intent == "customer_collection"


def test_main_chat_revenue_recognition_with_file_blocks_without_ocr_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """收入确认上传材料时应解释 Future Reserved，不应静默渲染 invoice OCR 输出。"""

    def fail_draft_service(*_: object, **__: object) -> object:
        raise AssertionError("revenue recognition must not create an approval draft")

    def fail_ocr_fallback(*_: object, **__: object) -> object:
        raise AssertionError("revenue recognition must not fall back to OCR task output")

    def fail_background_ocr(*_: object, **__: object) -> object:
        raise AssertionError("reserved revenue recognition must not start approval OCR background")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_draft_service,
    )
    monkeypatch.setattr(copilot_orchestrator, "_handle_ocr_intent", fail_ocr_fallback)
    monkeypatch.setattr(
        copilot_orchestrator,
        "_schedule_approval_intake_auto_dispatched_jobs",
        fail_background_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload(
            "销售收入确认",
            source_file_id="source_file_invoice_1",
            auto_dispatched_job={
                "job_id": "invoice_ocr_revenue_reserved_1",
                "job_type": "invoice_ocr",
            },
        ),
    )

    assert reply.result["status"] == "blocked"
    assert reply.result["reply_kind"] == "approval_preparation_blocked"
    assert reply.result["approval_route"] == "revenue_recognition_reserved"
    assert reply.result["reason_code"] == "revenue_recognition_future_reserved"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["business_result_generated"] is False
    assert "Revenue recognition approval" in reply.text
    assert "customer collection approval" in reply.text
    assert "task 输出" not in reply.text
    assert "preview:" not in reply.text


def test_main_chat_collection_route_calls_draft_service_with_collection_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Main Chat 回款意图应以 customer_collection intent 调用草稿服务。"""
    calls: list[str] = []

    def fake_create_approval_draft_from_ocr(
        *,
        auth_context: AuthContext,
        request: object,
    ) -> _DraftResponse:
        calls.append(str(request.approval_intent))
        return _DraftResponse(
            source_file_id=str(request.source_file_id),
            approval_intent=str(request.approval_intent),
        )

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fake_create_approval_draft_from_ocr,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("帮我提交一笔回款申请"),
    )

    assert calls == ["customer_collection"]
    assert reply.result["approval_route"] == "customer_collection_request"
    assert reply.result["approval_intent"] == "customer_collection"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False


def test_collection_without_source_file_returns_needs_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回款意图但无凭证文件时，应返回 needs_input 要求上传凭证。"""

    def fail_if_called(*_: object, **__: object) -> object:
        raise AssertionError("draft service must not be called without source_file")

    monkeypatch.setattr(
        approval_submission_intake,
        "create_approval_draft_from_ocr",
        fail_if_called,
    )

    reply = build_copilot_chat_reply(
        auth_context=_auth_context(),
        request_payload=_payload("帮我提交一笔回款申请", source_file_id=None),
    )

    assert reply.result["status"] == "needs_input"
    assert reply.result["reply_kind"] == "approval_preparation_needs_input"
    assert reply.result["formal_approval_submitted"] is False
    assert reply.result["payment_executed"] is False
