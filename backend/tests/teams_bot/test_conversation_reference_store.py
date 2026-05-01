from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, select

from keeya_teams_bot.conversation_reference_store import (
    load_conversation_reference,
    normalize_conversation_reference,
    upsert_conversation_reference,
)
from migrations.schema import companies, metadata, teams_user_bindings, users


def _seed_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'teams_conversation_reference.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert().values(id="user_owner_1", email="owner@example.com")
        )
    engine.dispose()
    return database_url


def test_normalize_conversation_reference_accepts_bot_framework_shape() -> None:
    """
    测试说明：
    Teams 真实回调保存的是 Bot Framework conversation reference，store 需要把
    camelCase/nested shape 归一为后续 proactive 最小发送字段。
    """

    normalized = normalize_conversation_reference(
        {
            "serviceUrl": "https://smba.trafficmanager.net/emea/",
            "conversation": {"id": "conversation-1"},
            "bot": {"id": "bot-1"},
            "user": {"id": "29:user"},
        }
    )

    assert normalized == {
        "service_url": "https://smba.trafficmanager.net/emea/",
        "conversation_id": "conversation-1",
        "bot_id": "bot-1",
    }


def test_upsert_and_load_conversation_reference_by_tenant_aad_and_channel(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    proactive 发送前必须能按 `(tenant_id, user_aad_id, channel)` 读取真实
    conversation reference。store 写入时复用既有 teams_user_bindings 表，不新增 migration。
    """

    engine = create_engine(_seed_db(tmp_path))
    now = datetime(2026, 4, 19, 8, 0, tzinfo=UTC)

    with engine.begin() as connection:
        upsert_conversation_reference(
            connection,
            company_id="company_demo",
            user_id="user_owner_1",
            teams_user_id="29:user",
            tenant_id="tenant-1",
            user_aad_id="aad-user-1",
            channel="team_bot",
            conversation_reference={
                "serviceUrl": "https://smba.trafficmanager.net/emea/",
                "conversation": {"id": "conversation-1"},
                "bot": {"id": "bot-1"},
            },
            source="membersAdded",
            now=now,
        )

        row = connection.execute(select(teams_user_bindings)).mappings().one()
        assert row["binding_id"] == "tenant-1:aad-user-1"
        assert row["teams_tenant_id"] == "tenant-1"
        assert row["teams_object_id"] == "aad-user-1"
        assert row["teams_conversation_id"] == "conversation-1"
        assert row["binding_status"] == "active"

        loaded = load_conversation_reference(
            connection,
            tenant_id="tenant-1",
            user_aad_id="aad-user-1",
            channel="team_bot",
        )

    assert loaded is not None
    assert loaded.company_id == "company_demo"
    assert loaded.user_id == "user_owner_1"
    assert loaded.service_url == "https://smba.trafficmanager.net/emea/"
    assert loaded.conversation_id == "conversation-1"
    assert loaded.bot_id == "bot-1"
    assert loaded.source == "membersAdded"
