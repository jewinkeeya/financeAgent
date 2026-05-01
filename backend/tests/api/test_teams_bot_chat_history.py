"""Teams Bot 聊天记录归档测试。

这里专门守护 Bot webhook 也会进入统一聊天归档模型，确保后端能按入口端区分
`team_bot` 与 `web/desktop` 的聊天记录。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from keeya_api.app import create_app
from keeya_api.application.copilot_chat_runtime import CopilotChatReply
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import companies, metadata, teams_user_bindings, user_company_access, users


def _seed_teams_bot_runtime_db(tmp_path: Path) -> str:
    """初始化 Teams Bot webhook 需要的最小数据库。"""

    database_url = f"sqlite:///{tmp_path / 'teams_bot_chat_history.db'}"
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
            user_company_access.insert().values(
                id="membership_company_demo_employee",
                company_id="company_demo",
                user_id="user_employee_1",
                role="sme_finance",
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

    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def teams_bot_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[str]:
    """为每个测试准备隔离数据库。"""

    database_url = _seed_teams_bot_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_PUBLIC_WEB_BASE_URL", "https://app.keeya.test")
    monkeypatch.setenv("KEEYA_TEAMS_BOT_ID", "bot-app-1")
    reset_engine_cache()
    yield database_url
    reset_engine_cache()


def test_teams_bot_message_endpoint_archives_inbound_and_outbound_messages(
    teams_bot_runtime_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已绑定成员发消息后，Teams Bot 入站与出站文本都应写入统一聊天归档表。"""

    def fake_stream_copilot_chat_reply(**_: object):
        yield "model reply"
        return CopilotChatReply(
            text="model reply",
            result={"reply_kind": "provider_text", "status": "ok"},
        )

    async def fake_start_bot_message_stream(**_: object) -> object:
        return type("Handle", (), {"stream_id": "stream-1", "sequence": 1})()

    async def fake_continue_bot_message_stream(**_: object) -> None:
        return None

    async def fake_finish_bot_message_stream(**_: object) -> str:
        return "bot-message-1"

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
            "id": "activity-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>hi keeya</div>",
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

    engine = create_engine(teams_bot_runtime_db)
    with engine.begin() as connection:
        session_count = connection.execute(
            text("SELECT COUNT(*) FROM chat_sessions WHERE client_platform = 'team_bot'")
        ).scalar_one()
        message_rows = connection.execute(
            text(
                """
                SELECT message_role, text_preview, source_message_id
                FROM chat_messages
                WHERE client_platform = 'team_bot'
                ORDER BY sequence_no ASC
                """
            )
        ).all()
    engine.dispose()

    assert session_count == 1
    assert message_rows == [
        ("user", "hi keeya", "activity-1"),
        ("assistant", "model reply", "bot-message-1"),
    ]


def test_teams_bot_message_endpoint_archives_long_conversation_id_safely(
    teams_bot_runtime_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams Bot 归档应把后端校验 conversationId 写入 session_ref。"""

    backend_conversation_id = "c" * 136

    def fake_stream_copilot_chat_reply(**_: object):
        yield "model reply"
        return CopilotChatReply(
            text="model reply",
            result={"reply_kind": "provider_text", "status": "ok"},
        )

    async def fake_start_bot_message_stream(**_: object) -> object:
        return type("Handle", (), {"stream_id": "stream-1", "sequence": 1})()

    async def fake_continue_bot_message_stream(**_: object) -> None:
        return None

    async def fake_finish_bot_message_stream(**_: object) -> str:
        return "bot-message-long-conversation-1"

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
            "id": "activity-long-conversation-1",
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "channelId": "msteams",
            "text": "<div>hi keeya</div>",
            "from": {
                "id": "teams-user-employee-1",
                "name": "Employee One",
                "aadObjectId": "object-employee-1",
            },
            "recipient": {"id": "bot-app-1", "name": "Keeya"},
            "conversation": {"id": backend_conversation_id},
            "channelData": {"tenant": {"id": "tenant-demo"}},
        },
    )

    assert response.status_code == 200

    engine = create_engine(teams_bot_runtime_db)
    with engine.begin() as connection:
        session_row = connection.execute(
            text(
                """
                SELECT id, thread_id, session_ref
                FROM chat_sessions
                WHERE client_platform = 'team_bot'
                """
            )
        ).one()
        message_thread_ids = connection.execute(
            text(
                """
                SELECT thread_id
                FROM chat_messages
                WHERE client_platform = 'team_bot'
                """
            )
        ).scalars().all()
    engine.dispose()

    assert session_row.id.startswith("chat_session_")
    assert session_row.thread_id == "bot-main-chat"
    assert session_row.session_ref == backend_conversation_id
    assert len(session_row.session_ref) == 136
    assert message_thread_ids == ["bot-main-chat", "bot-main-chat"]
