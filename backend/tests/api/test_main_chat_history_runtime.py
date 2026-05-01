"""Main Chat 聊天记录持久化与回放测试。

这组测试守护三件事：
1. `/copilotkit/agent/default/run` 完成后会把当前主聊天消息持久化到后端；
2. `/copilotkit/agent/default/history/recent` 会按当前用户 + 当前入口平台返回最近主聊天记录；
3. `web` 与 `desktop` 两个入口虽然共享 `desktop` channel 权限语义，但聊天记录必须物理隔离。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

from keeya_api.app import create_app
from keeya_api.application import chat_history as chat_history_app
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.chat_history_store import append_chat_message, ensure_chat_session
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
from migrations.schema import (
    approval_tickets,
    chat_messages,
    companies,
    metadata,
    sessions,
    user_company_access,
    users,
)

CLIENT_PLATFORM_HEADER = "X-Keeya-Client-Platform"


def _seed_runtime_db(tmp_path: Path) -> str:
    """初始化聊天记录 runtime 需要的最小认证数据库。"""

    database_url = f"sqlite:///{tmp_path / 'main_chat_history_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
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


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[str]:
    """为每个测试准备隔离数据库。"""

    database_url = _seed_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield database_url
    reset_engine_cache()


def test_run_persists_main_chat_messages_and_recent_history_is_queryable(
    runtime_db: str,
) -> None:
    """主聊天 run 完成后，最近历史接口必须能回放同一平台的完整消息序列。"""

    client = TestClient(create_app())

    run_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(client_platform="web"),
        json=_runtime_payload("Summarize my dashboard."),
    )

    assert run_response.status_code == 200

    history_response = client.get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="web"),
    )

    assert history_response.status_code == 200
    payload = cast(dict[str, Any], history_response.json())
    assert payload["thread_id"] == "keeya-main-chat"
    assert payload["client_platform"] == "web"
    assert payload["entry_point"] == "main_chat"
    assert [message["role"] for message in payload["messages"]] == ["user", "assistant"]
    assert payload["messages"][0]["content"] == "Summarize my dashboard."
    assert payload["messages"][1]["metadata"]["keeya_run_result"]["status"]

    engine = create_engine(runtime_db)
    with engine.begin() as connection:
        session_count = connection.execute(
            text("SELECT COUNT(*) FROM chat_sessions WHERE client_platform = 'web'")
        ).scalar_one()
        message_count = connection.execute(
            text("SELECT COUNT(*) FROM chat_messages WHERE client_platform = 'web'")
        ).scalar_one()
    engine.dispose()

    assert session_count == 1
    assert message_count == 2


def test_recent_history_keeps_web_and_desktop_records_isolated() -> None:
    """相同用户在 web 与 desktop 入口的主聊天记录必须互相隔离。"""

    client = TestClient(create_app())

    web_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(client_platform="web"),
        json=_runtime_payload("Web side message"),
    )
    desktop_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(client_platform="desktop"),
        json=_runtime_payload("Desktop side message"),
    )

    assert web_response.status_code == 200
    assert desktop_response.status_code == 200

    web_history = client.get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="web"),
    )
    desktop_history = client.get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="desktop"),
    )

    assert web_history.status_code == 200
    assert desktop_history.status_code == 200
    assert web_history.json()["messages"][0]["content"] == "Web side message"
    assert desktop_history.json()["messages"][0]["content"] == "Desktop side message"


def test_recent_history_supports_paged_backfill_for_main_chat() -> None:
    """最近历史接口首屏只返回一页，前端可继续用 before_sequence_no 回拉更早消息。"""

    client = TestClient(create_app())

    for index in range(3):
        run_response = client.post(
            "/copilotkit/agent/default/run",
            headers=_auth_headers(client_platform="web"),
            json=_runtime_payload(f"Paged message {index + 1}"),
        )
        assert run_response.status_code == 200

    first_page = client.get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="web"),
        params={"limit": 2},
    )

    assert first_page.status_code == 200
    first_payload = cast(dict[str, Any], first_page.json())
    assert [message["role"] for message in first_payload["messages"]] == ["user", "assistant"]
    assert first_payload["messages"][0]["content"] == "Paged message 3"
    assert "Paged message 3" in str(first_payload["messages"][1]["content"])
    assert first_payload["has_more"] is True
    assert isinstance(first_payload["next_before_sequence_no"], int)

    second_page = client.get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="web"),
        params={
            "limit": 2,
            "before_sequence_no": first_payload["next_before_sequence_no"],
        },
    )

    assert second_page.status_code == 200
    second_payload = cast(dict[str, Any], second_page.json())
    assert [message["role"] for message in second_payload["messages"]] == ["user", "assistant"]
    assert second_payload["messages"][0]["content"] == "Paged message 2"
    assert "Paged message 2" in str(second_payload["messages"][1]["content"])
    assert second_payload["has_more"] is True
    assert isinstance(second_payload["next_before_sequence_no"], int)


def test_recent_history_default_page_size_is_five_messages() -> None:
    """未显式传 limit 时，首屏最近历史默认只返回 5 条消息，避免首页一次性灌回过长记录。"""

    client = TestClient(create_app())

    for index in range(3):
        run_response = client.post(
            "/copilotkit/agent/default/run",
            headers=_auth_headers(client_platform="web"),
            json=_runtime_payload(f"Default page message {index + 1}"),
        )
        assert run_response.status_code == 200

    history_response = client.get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="web"),
    )

    assert history_response.status_code == 200
    payload = cast(dict[str, Any], history_response.json())
    assert len(payload["messages"]) == 5
    assert payload["messages"][0]["role"] == "assistant"
    assert "Default page message 1" in str(payload["messages"][0]["content"])
    assert payload["messages"][1]["content"] == "Default page message 2"
    assert payload["messages"][-1]["role"] == "assistant"
    assert payload["has_more"] is True
    assert isinstance(payload["next_before_sequence_no"], int)


def test_archive_main_chat_run_strips_attachment_source_value_from_history_payload(
    runtime_db: str,
) -> None:
    """Main Chat 历史只保留附件引用信息，不能把上传文件内容复制进聊天归档。"""

    large_base64 = "a" * 4_800_000

    chat_history_app.archive_main_chat_run(
        auth_context=_auth_context(),
        request_payload={
            "messages": [
                {
                    "id": "msg_user_with_file",
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "给我报销一下"},
                        {
                            "metadata": {
                                "filename": "InterGaz 08.pdf",
                                "mime_type": "application/pdf",
                                "size": 3_612_009,
                                "source_file_id": "source_file_perf_1",
                            },
                            "source": {
                                "mimeType": "application/pdf",
                                "type": "base64",
                                "value": large_base64,
                            },
                            "type": "document",
                        },
                    ],
                }
            ],
        },
        agent_id="default",
        thread_id="keeya-main-chat",
        client_platform="web",
        assistant_message_id="assistant_attachment_history_1",
        final_reply_text="已创建审批草稿。",
        final_reply_result={"reply_kind": "text", "status": "completed"},
    )

    engine = create_engine(runtime_db)
    with engine.begin() as connection:
        row = connection.execute(
            select(chat_messages.c.content_json, chat_messages.c.payload_json).where(
                chat_messages.c.message_role == "user"
            )
        ).mappings().one()
    engine.dispose()

    archived_content = row["payload_json"]["content"]
    archived_file_part = archived_content[1]
    assert archived_file_part["source"]["value"] == ""
    assert archived_file_part["source"]["type"] == "data"
    assert archived_file_part["metadata"]["source_file_id"] == "source_file_perf_1"
    assert archived_file_part["metadata"]["filename"] == "InterGaz 08.pdf"
    assert large_base64 not in json.dumps(row["payload_json"], ensure_ascii=False)
    assert large_base64 not in json.dumps(row["content_json"], ensure_ascii=False)


def test_append_chat_message_sanitizes_attachment_at_storage_boundary(
    runtime_db: str,
) -> None:
    """底层归档入口必须兜底瘦身，不能只依赖 Main Chat 上游提前 sanitize。"""

    large_base64 = "z" * 1_500_000
    raw_content = [
        {"type": "text", "text": "Archive this reimbursement evidence."},
        {
            "metadata": {
                "filename": "expense-proof.pdf",
                "mime_type": "application/pdf",
                "source_file_id": "source_file_storage_guard_1",
            },
            "source": {
                "mimeType": "application/pdf",
                "type": "base64",
                "value": large_base64,
            },
            "type": "document",
        },
    ]

    engine = create_engine(runtime_db)
    with engine.begin() as connection:
        chat_session = ensure_chat_session(
            connection=connection,
            company_id="company_demo",
            user_id="user_finance_1",
            agent_id="default",
            thread_id="keeya-main-chat",
            channel="desktop",
            client_platform="web",
            entry_point="main_chat",
            session_ref="web:desktop:finance-session",
        )
        append_chat_message(
            connection=connection,
            chat_session_id=str(chat_session["id"]),
            company_id="company_demo",
            user_id="user_finance_1",
            agent_id="default",
            thread_id="keeya-main-chat",
            channel="desktop",
            client_platform="web",
            entry_point="main_chat",
            message_role="user",
            content=raw_content,
            metadata=None,
            payload={
                "content": raw_content,
                "id": "raw_storage_boundary_user_message",
                "role": "user",
            },
        )
        row = connection.execute(
            select(chat_messages.c.content_json, chat_messages.c.payload_json).where(
                chat_messages.c.message_role == "user"
            )
        ).mappings().one()
    engine.dispose()

    payload_file_part = row["payload_json"]["content"][1]
    content_file_part = row["content_json"][1]
    assert payload_file_part["source"] == {
        "mimeType": "application/pdf",
        "type": "data",
        "value": "",
    }
    assert content_file_part["source"]["value"] == ""
    assert payload_file_part["metadata"]["filename"] == "expense-proof.pdf"
    assert payload_file_part["metadata"]["source_file_id"] == "source_file_storage_guard_1"
    assert large_base64 not in json.dumps(row["payload_json"], ensure_ascii=False)
    assert large_base64 not in json.dumps(row["content_json"], ensure_ascii=False)


def test_restore_archived_message_normalizes_legacy_archived_attachment_source() -> None:
    """历史回放必须把早期 archived source 修正为 AG-UI 可解析的 data source。"""

    restored_message = chat_history_app._restore_archived_message(
        {
            "content": [
                {"text": "我要报销", "type": "text"},
                {
                    "metadata": {
                        "filename": "receipt.pdf",
                        "mime_type": "application/pdf",
                        "source_file_id": "source_file_legacy_1",
                    },
                    "source": {
                        "mimeType": "application/pdf",
                        "type": "archived",
                        "value": "",
                    },
                    "type": "document",
                },
            ],
            "id": "chat_message_legacy_attachment_1",
            "role": "user",
        }
    )

    restored_content = cast(list[dict[str, Any]], restored_message["content"])
    restored_file_part = restored_content[1]
    assert restored_file_part["source"] == {
        "mimeType": "application/pdf",
        "type": "data",
        "value": "",
    }


def test_approval_card_history_persists_ref_and_returns_hydration(
    runtime_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批卡历史回放必须携带业务引用，并在读取时返回 canonical hydration 结果。"""

    def fake_load_approval_card_hydration_batch(
        *,
        auth_context: AuthContext,
        approval_refs: dict[str, dict[str, object]],
    ) -> dict[str, dict[str, object]]:
        assert auth_context.company_id == "company_demo"
        assert tuple(approval_refs.keys()) == ("approval_draft_history_1",)
        return {
            "approval_draft_history_1": {
                "status": "ticket_snapshot",
                "source": "approval_detail",
                "business_ref_type": "approval_ticket",
                "business_ref_id": "approval_draft_history_1",
                "live_ticket": {
                    "current_node": "finance_review",
                    "id": "approval_draft_history_1",
                    "status": "pending_finance",
                    "ticket_id": "approval_draft_history_1",
                    "ticket_version": 2,
                },
            }
        }

    monkeypatch.setattr(
        chat_history_app,
        "_load_approval_card_hydration_batch",
        fake_load_approval_card_hydration_batch,
        raising=False,
    )

    chat_history_app.archive_main_chat_run(
        auth_context=_auth_context(),
        request_payload=_runtime_payload("帮我生成报销审批单"),
        agent_id="default",
        thread_id="keeya-main-chat",
        client_platform="web",
        assistant_message_id="assistant-approval-history-1",
        final_reply_text="已生成报销审批草稿。",
        final_reply_result={
            "status": "completed",
            "reply_kind": "approval_preparation_card",
            "approval_submit_card": {
                "amount_minor": 180000,
                "currency": "EUR",
                "purpose_description": "archived approval snapshot",
                "status": "draft",
                "submit_action": {
                    "enabled": True,
                    "ticket_id": "approval_draft_history_1",
                    "ticket_version": 1,
                    "type": "approval.submit_draft",
                },
                "ticket_id": "approval_draft_history_1",
                "ticket_type": "expense",
                "ticket_version": 1,
            },
        },
    )

    engine = create_engine(runtime_db)
    with engine.begin() as connection:
        assistant_row = connection.execute(
            select(chat_messages.c.metadata_json, chat_messages.c.payload_json).where(
                chat_messages.c.message_role == "assistant"
            )
        ).mappings().one()
    engine.dispose()

    metadata_result = assistant_row["metadata_json"]["keeya_run_result"]
    payload_result = assistant_row["payload_json"]["metadata"]["keeya_run_result"]
    for archived_result in (metadata_result, payload_result):
        assert archived_result["business_ref_type"] == "approval_ticket"
        assert archived_result["business_ref_id"] == "approval_draft_history_1"
        assert archived_result["approval_card_ref"]["business_ref_id"] == "approval_draft_history_1"

    history_response = TestClient(create_app()).get(
        "/copilotkit/agent/default/history/recent",
        headers=_auth_headers(client_platform="web"),
    )

    assert history_response.status_code == 200
    history_payload = cast(dict[str, Any], history_response.json())
    assistant_message = history_payload["messages"][1]
    hydrated_result = assistant_message["metadata"]["keeya_run_result"]
    assert hydrated_result["approval_card_ref"]["business_ref_id"] == "approval_draft_history_1"
    assert hydrated_result["approval_card_hydration"]["status"] == "ticket_snapshot"
    assert (
        hydrated_result["approval_card_hydration"]["live_ticket"]["status"]
        == "pending_finance"
    )


def test_legacy_approval_card_history_without_ref_is_hydrated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧历史消息即使没有显式 ref，也要能从 approval_submit_card.ticket_id 回源刷新。"""

    def fake_load_approval_card_hydration(
        *,
        auth_context: AuthContext,
        approval_ref: dict[str, object],
    ) -> dict[str, object]:
        assert auth_context.company_id == "company_demo"
        return {
            "status": "fresh",
            "source": "approval_detail",
            "business_ref_type": "approval_ticket",
            "business_ref_id": approval_ref["business_ref_id"],
            "live_detail": {
                "ticket": {
                    "id": approval_ref["business_ref_id"],
                    "status": "pending_finance",
                    "ticket_version": 2,
                },
                "action_logs": [],
                "rule_hits": [],
                "workflow_context": {},
            },
        }

    monkeypatch.setattr(
        chat_history_app,
        "_load_approval_card_hydration",
        fake_load_approval_card_hydration,
    )

    hydrated_message = chat_history_app._hydrate_archived_message_business_refs(
        auth_context=_auth_context(),
        message={
            "id": "legacy-assistant-approval",
            "role": "assistant",
            "content": "旧审批卡快照",
            "metadata": {
                "keeya_run_result": {
                    "reply_kind": "approval_preparation_card",
                    "approval_submit_card": {
                        "status": "draft",
                        "ticket_id": "approval_legacy_1",
                        "ticket_type": "expense",
                        "ticket_version": 1,
                    },
                },
            },
        },
    )

    metadata = cast(dict[str, Any], hydrated_message["metadata"])
    hydrated_result = cast(dict[str, Any], metadata["keeya_run_result"])
    assert metadata["approval_card_ref"]["business_ref_id"] == "approval_legacy_1"
    assert hydrated_result["approval_card_ref"]["business_ref_id"] == "approval_legacy_1"
    assert hydrated_result["approval_card_hydration"]["status"] == "fresh"


def test_history_hydration_ignores_non_approval_business_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """source_file 等非审批业务引用不能被误当作 approval_ticket 回源。"""

    calls: list[str] = []
    monkeypatch.setattr(
        chat_history_app,
        "_load_approval_card_hydration",
        lambda **kwargs: calls.append("called") or {"status": "fresh"},
    )

    chat_history_app.archive_main_chat_run(
        auth_context=_auth_context(),
        request_payload=_runtime_payload("Process the attached finance file."),
        agent_id="default",
        thread_id="keeya-main-chat",
        client_platform="web",
        assistant_message_id="assistant-source-file-ref-1",
        final_reply_text="OCR 解析字段",
        final_reply_result={
            "business_ref_id": "2925afee-fa9a-42b9-85e5-6b9596491f67",
            "business_ref_type": "source_file",
            "reply_kind": "ocr_result",
            "status": "completed",
        },
    )

    history = chat_history_app.load_recent_main_chat_history(
        auth_context=_auth_context(),
        agent_id="default",
        client_platform="web",
        limit=20,
    )

    assert len(history["messages"]) == 2
    assert calls == []


def test_history_hydration_reuses_result_for_duplicate_approval_ticket_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一历史页内重复审批卡应复用一次 hydration 结果，避免 N+1 详情读取。"""

    for sequence in range(2):
        chat_history_app.archive_main_chat_run(
            auth_context=_auth_context(),
            request_payload=_runtime_payload(f"帮我生成报销审批单 {sequence}"),
            agent_id="default",
            thread_id="keeya-main-chat",
            client_platform="web",
            assistant_message_id=f"assistant-approval-duplicate-{sequence}",
            final_reply_text="已生成报销审批草稿。",
            final_reply_result={
                "approval_submit_card": {
                    "status": "draft",
                    "ticket_id": "approval_duplicate_1",
                    "ticket_type": "expense",
                    "ticket_version": 1,
                },
                "reply_kind": "approval_preparation_card",
                "status": "completed",
            },
        )

    batch_calls: list[tuple[str, ...]] = []

    def fake_batch_hydration(
        *,
        auth_context: AuthContext,
        approval_refs: dict[str, dict[str, object]],
    ) -> dict[str, dict[str, object]]:
        batch_calls.append(tuple(approval_refs.keys()))
        return {
            ticket_id: {"reason_code": "approval_ticket_not_found", "status": "unavailable"}
            for ticket_id in approval_refs
        }

    monkeypatch.setattr(
        chat_history_app,
        "_load_approval_card_hydration_batch",
        fake_batch_hydration,
    )

    chat_history_app.load_recent_main_chat_history(
        auth_context=_auth_context(),
        agent_id="default",
        client_platform="web",
        limit=20,
    )

    assert batch_calls == [("approval_duplicate_1",)]


def test_history_hydration_batches_distinct_approval_ticket_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一历史页里的多个审批引用必须批量读取，避免每张卡单独查询审批主表。"""

    for ticket_id in ("approval_batch_1", "approval_batch_2"):
        chat_history_app.archive_main_chat_run(
            auth_context=_auth_context(),
            request_payload=_runtime_payload(f"帮我生成报销审批单 {ticket_id}"),
            agent_id="default",
            thread_id="keeya-main-chat",
            client_platform="web",
            assistant_message_id=f"assistant-{ticket_id}",
            final_reply_text="已生成报销审批草稿。",
            final_reply_result={
                "approval_submit_card": {
                    "status": "draft",
                    "ticket_id": ticket_id,
                    "ticket_type": "expense",
                    "ticket_version": 1,
                },
                "reply_kind": "approval_preparation_card",
                "status": "completed",
            },
        )

    batch_calls: list[tuple[str, ...]] = []

    def fake_batch_hydration(
        *,
        auth_context: AuthContext,
        approval_refs: dict[str, dict[str, object]],
    ) -> dict[str, dict[str, object]]:
        batch_calls.append(tuple(approval_refs.keys()))
        return {
            ticket_id: {"reason_code": "approval_ticket_not_found", "status": "unavailable"}
            for ticket_id in approval_refs
        }

    monkeypatch.setattr(
        chat_history_app,
        "_load_approval_card_hydration_batch",
        fake_batch_hydration,
        raising=False,
    )
    monkeypatch.setattr(
        chat_history_app,
        "_load_approval_card_hydration",
        lambda **kwargs: pytest.fail("single approval hydration should not run"),
    )

    chat_history_app.load_recent_main_chat_history(
        auth_context=_auth_context(),
        agent_id="default",
        client_platform="web",
        limit=20,
    )

    assert batch_calls == [("approval_batch_1", "approval_batch_2")]


def test_approval_card_hydration_returns_lightweight_ticket_snapshot(
    runtime_db: str,
) -> None:
    """历史回放只需要审批单主表状态快照，不能同步构建完整审批详情拖慢分页。"""

    engine = create_engine(runtime_db)
    with engine.begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id="approval_lightweight_history_1",
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id="source_doc_lightweight_1",
                status="pending_finance",
                current_node="finance_review",
                applicant_id="user_finance_1",
                amount_minor=180000,
                currency="EUR",
                source_channel="desktop",
                ticket_version=3,
            )
        )
    engine.dispose()

    hydration = chat_history_app._load_approval_card_hydration(
        auth_context=_auth_context(),
        approval_ref={
            "business_ref_id": "approval_lightweight_history_1",
            "business_ref_type": "approval_ticket",
        },
    )

    assert hydration["status"] == "ticket_snapshot"
    assert hydration["live_ticket"] == {
        "current_node": "finance_review",
        "id": "approval_lightweight_history_1",
        "status": "pending_finance",
        "ticket_id": "approval_lightweight_history_1",
        "ticket_version": 3,
    }
    assert "live_detail" not in hydration


def _auth_headers(*, client_platform: str) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "chat",
        CLIENT_PLATFORM_HEADER: client_platform,
    }


def _runtime_payload(message_text: str) -> dict[str, object]:
    return {
        "threadId": "keeya-main-chat",
        "runId": "run_main_chat_1",
        "messages": [
            {
                "id": "msg_user_1",
                "role": "user",
                "content": message_text,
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
        allowed_actions=["task.view_self", "expense.submit"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
