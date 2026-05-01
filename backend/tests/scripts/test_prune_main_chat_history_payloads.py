from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import create_engine, select

from keeya_api.chat_history.utils import CHAT_HISTORY_JSON_INLINE_BYTE_LIMIT, build_chat_message_id
from migrations.schema import chat_messages, chat_sessions, companies, metadata, users
from scripts.prune_main_chat_history_payloads import prune_history_payloads


def test_prune_history_payloads_dry_run_and_apply(tmp_path: Path) -> None:
    """清理脚本必须先能 dry-run 发现肥大历史，显式 apply 后才真正改写。"""

    database_path = tmp_path / "history.db"
    engine = create_engine(f"sqlite:///{database_path}", future=True)
    metadata.create_all(engine)
    large_value = "b" * 1_200_000
    payload = {
        "content": [
            {"text": "Process this file", "type": "text"},
            {
                "metadata": {"filename": "receipt.pdf", "source_file_id": "source_file_1"},
                "source": {
                    "mimeType": "application/pdf",
                    "type": "base64",
                    "value": large_value,
                },
                "type": "document",
            },
        ],
        "id": "archived_user_1",
        "role": "user",
    }

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_demo", email="demo@example.com"))
        connection.execute(
            chat_sessions.insert().values(
                id="chat_session_1",
                company_id="company_demo",
                user_id="user_demo",
                agent_id="default",
                thread_id="keeya-main-chat",
                channel="desktop",
                client_platform="web",
                entry_point="main_chat",
            )
        )
        connection.execute(
            chat_messages.insert().values(
                id=build_chat_message_id(),
                chat_session_id="chat_session_1",
                company_id="company_demo",
                user_id="user_demo",
                agent_id="default",
                thread_id="keeya-main-chat",
                channel="desktop",
                client_platform="web",
                entry_point="main_chat",
                message_role="user",
                sequence_no=1,
                content_json=payload["content"],
                metadata_json=None,
                payload_json=payload,
                text_preview="Process this file",
            )
        )

    dry_run = prune_history_payloads(engine=engine, apply=False, batch_size=100)
    assert dry_run.scanned_rows == 1
    assert dry_run.changed_rows == 1

    with engine.begin() as connection:
        before_apply = connection.execute(select(chat_messages.c.payload_json)).scalar_one()
    assert large_value in json.dumps(before_apply, ensure_ascii=False)

    applied = prune_history_payloads(engine=engine, apply=True, batch_size=100)
    assert applied.scanned_rows == 1
    assert applied.changed_rows == 1

    with engine.begin() as connection:
        row = connection.execute(
            select(chat_messages.c.content_json, chat_messages.c.payload_json)
        ).mappings().one()
    serialized = json.dumps(row["payload_json"], ensure_ascii=False)
    assert large_value not in serialized
    assert row["payload_json"]["content"][1]["source"]["value"] == ""
    assert row["content_json"][1]["source"]["type"] == "data"


def test_prune_history_payloads_can_scope_to_user(tmp_path: Path) -> None:
    """定向清理时必须能只扫描当前问题账号，避免全量历史表 dry-run 阻塞。"""

    database_path = tmp_path / "history_scope.db"
    engine = create_engine(f"sqlite:///{database_path}", future=True)
    metadata.create_all(engine)

    def payload(value: str) -> dict[str, object]:
        return {
            "content": [
                {"text": "Process this file", "type": "text"},
                {
                    "metadata": {"filename": "receipt.pdf", "source_file_id": value},
                    "source": {
                        "mimeType": "application/pdf",
                        "type": "base64",
                        "value": value,
                    },
                    "type": "document",
                },
            ],
            "id": f"archived_{value}",
            "role": "user",
        }

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_target", email="target@example.com"))
        connection.execute(users.insert().values(id="user_other", email="other@example.com"))
        for user_id in ("user_target", "user_other"):
            connection.execute(
                chat_sessions.insert().values(
                    id=f"chat_session_{user_id}",
                    company_id="company_demo",
                    user_id=user_id,
                    agent_id="default",
                    thread_id="keeya-main-chat",
                    channel="desktop",
                    client_platform="web",
                    entry_point="main_chat",
                )
            )
            message_payload = payload(user_id)
            connection.execute(
                chat_messages.insert().values(
                    id=build_chat_message_id(),
                    chat_session_id=f"chat_session_{user_id}",
                    company_id="company_demo",
                    user_id=user_id,
                    agent_id="default",
                    thread_id="keeya-main-chat",
                    channel="desktop",
                    client_platform="web",
                    entry_point="main_chat",
                    message_role="user",
                    sequence_no=1,
                    content_json=message_payload["content"],
                    metadata_json=None,
                    payload_json=message_payload,
                    text_preview="Process this file",
                )
            )

    result = prune_history_payloads(
        engine=engine,
        apply=True,
        batch_size=100,
        client_platform="web",
        company_id="company_demo",
        user_id="user_target",
    )

    assert result.scanned_rows == 1
    assert result.changed_rows == 1
    with engine.begin() as connection:
        rows = connection.execute(
            select(
                chat_messages.c.user_id,
                chat_messages.c.payload_json,
            ).order_by(chat_messages.c.user_id.asc())
        ).mappings().all()

    assert rows[0]["user_id"] == "user_other"
    assert rows[0]["payload_json"]["content"][1]["source"]["value"] == "user_other"
    assert rows[1]["user_id"] == "user_target"
    assert rows[1]["payload_json"]["content"][1]["source"]["value"] == ""


def test_prune_history_payloads_compacts_payload_after_sanitizing(tmp_path: Path) -> None:
    """旧历史即使没有附件 base64，也不能继续保留超过阈值的大块调试 payload。"""

    database_path = tmp_path / "history_compact.db"
    engine = create_engine(f"sqlite:///{database_path}", future=True)
    metadata.create_all(engine)
    oversized_debug_blob = "debug" * 80_000
    payload = {
        "content": "I prepared an approval draft.",
        "id": "archived_assistant_1",
        "metadata": {
            "keeya_run_result": {
                "approval_card_ref": {
                    "business_ref_id": "approval_compact_1",
                    "business_ref_type": "approval_ticket",
                    "card_type": "approval_submit_card",
                    "ticket_id": "approval_compact_1",
                },
                "business_ref_id": "approval_compact_1",
                "business_ref_type": "approval_ticket",
                "debug_blob": oversized_debug_blob,
                "reply_kind": "approval_preparation_card",
                "status": "completed",
            }
        },
        "role": "assistant",
    }

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_demo", email="demo@example.com"))
        connection.execute(
            chat_sessions.insert().values(
                id="chat_session_compact",
                company_id="company_demo",
                user_id="user_demo",
                agent_id="default",
                thread_id="keeya-main-chat",
                channel="desktop",
                client_platform="web",
                entry_point="main_chat",
            )
        )
        connection.execute(
            chat_messages.insert().values(
                id=build_chat_message_id(),
                chat_session_id="chat_session_compact",
                company_id="company_demo",
                user_id="user_demo",
                agent_id="default",
                thread_id="keeya-main-chat",
                channel="desktop",
                client_platform="web",
                entry_point="main_chat",
                message_role="assistant",
                sequence_no=1,
                content_json=payload["content"],
                metadata_json=payload["metadata"],
                payload_json=payload,
                text_preview="I prepared an approval draft.",
            )
        )

    result = prune_history_payloads(engine=engine, apply=True, batch_size=100)

    assert result.scanned_rows == 1
    assert result.changed_rows == 1
    with engine.begin() as connection:
        compacted_payload = connection.execute(select(chat_messages.c.payload_json)).scalar_one()

    serialized = json.dumps(compacted_payload, ensure_ascii=False).encode("utf-8")
    assert len(serialized) <= CHAT_HISTORY_JSON_INLINE_BYTE_LIMIT
    assert oversized_debug_blob not in serialized.decode("utf-8")
    compacted_result = compacted_payload["metadata"]["keeya_run_result"]
    assert compacted_result["approval_card_ref"]["business_ref_id"] == "approval_compact_1"
    assert compacted_result["business_ref_id"] == "approval_compact_1"
    assert compacted_result["business_ref_type"] == "approval_ticket"
    assert compacted_payload["metadata"]["history_archive"]["compacted"] is True
