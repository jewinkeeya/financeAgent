"""CopilotKit connect 调试日志测试。

这组测试守护 `/copilotkit/agent/default/connect` 的入参/出参 debug 日志：
日志要能帮助定位前端握手 payload 与后端返回事件，同时不能泄漏 session/token 等敏感值。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import companies, metadata, sessions, user_company_access, users


def _seed_runtime_db(tmp_path: Path) -> str:
    """初始化 connect 日志测试所需的最小认证数据库。"""

    database_url = f"sqlite:///{tmp_path / 'copilotkit_connect_logging.db'}"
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
def runtime_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """为 connect 日志测试准备隔离数据库。"""

    database_url = _seed_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield database_url
    reset_engine_cache()


def test_connect_logs_sanitized_request_and_response(caplog: pytest.LogCaptureFixture) -> None:
    """connect 握手必须输出脱敏后的入参和返回事件，方便排查前后端协议问题。"""

    client = TestClient(create_app())
    caplog.set_level(logging.DEBUG, logger="keeya_api.routers.copilotkit")

    response = client.post(
        "/copilotkit/agent/default/connect",
        headers={
            "X-Keeya-Session-Id": "web:desktop:finance-session",
            "X-Keeya-Request-Source": "chat",
        },
        json={
            "threadId": "keeya-main-chat",
            "runId": "run_connect_logging_1",
            "forwardedProps": {
                "safeFlag": "debug-me",
                "sessionToken": "must-not-leak",
            },
        },
    )

    assert response.status_code == 200
    started_payload = _read_log_payload(caplog, "copilotkit.connect.started")
    finished_payload = _read_log_payload(caplog, "copilotkit.connect.finished")

    assert started_payload["agent_id"] == "default"
    assert started_payload["thread_id"] == "keeya-main-chat"
    assert started_payload["run_id"] == "run_connect_logging_1"
    assert started_payload["auth"]["company_id"] == "company_demo"
    assert started_payload["request_payload"]["forwardedProps"]["safeFlag"] == "debug-me"
    assert (
        started_payload["request_payload"]["forwardedProps"]["sessionToken"]
        == "[REDACTED]"
    )
    assert "web:desktop:finance-session" not in json.dumps(started_payload)

    assert finished_payload["agent_id"] == "default"
    assert finished_payload["thread_id"] == "keeya-main-chat"
    assert finished_payload["run_id"] == "run_connect_logging_1"
    assert [event["type"] for event in finished_payload["response_events"]] == [
        "RUN_STARTED",
        "RUN_FINISHED",
    ]
    assert finished_payload["response_events"][-1]["result"] == {"status": "connected"}


def test_connect_auth_restore_reuses_user_company_access_query(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """同一次 connect 鉴权恢复不应重复查询同一个 user_company_access。"""

    client = TestClient(create_app())
    caplog.set_level(logging.DEBUG, logger="keeya_api.infra.sql_debug_logging")

    response = client.post(
        "/copilotkit/agent/default/connect",
        headers={
            "X-Keeya-Session-Id": "web:desktop:finance-session",
            "X-Keeya-Request-Source": "chat",
        },
        json={
            "threadId": "keeya-main-chat",
            "runId": "run_connect_auth_cache_1",
        },
    )

    assert response.status_code == 200
    # AI 编辑注释：这里数真实 SQL 日志而不是 mock repository，保证守住用户现场
    # 看到的“同一请求重复打印 user_company_access 查询”问题。
    access_query_count = sum(
        1
        for record in caplog.records
        if record.name == "keeya_api.infra.sql_debug_logging"
        and "FROM user_company_access" in record.getMessage()
    )
    assert access_query_count == 1


def test_connect_sql_debug_logs_include_request_context(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """HTTP 请求内的 SQL debug 日志必须带 request_id 和 path，方便归因慢查询。"""

    client = TestClient(create_app())
    caplog.set_level(logging.DEBUG, logger="keeya_api.infra.sql_debug_logging")

    response = client.post(
        "/copilotkit/agent/default/connect",
        headers={
            "X-Keeya-Session-Id": "web:desktop:finance-session",
            "X-Keeya-Request-Source": "chat",
            "X-Request-Id": "req-connect-sql-context-1",
        },
        json={
            "threadId": "keeya-main-chat",
            "runId": "run_connect_sql_context_1",
        },
    )

    assert response.status_code == 200
    sql_debug_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "keeya_api.infra.sql_debug_logging"
    ]
    assert sql_debug_messages
    # AI 编辑注释：SQL 日志仍保持单行 SQL，只在 SQL 前补请求归因字段；
    # 这样线上看到重复 SQL 时可以直接按 request_id/path 分组排查。
    assert all(
        message.startswith(
            "this is debug info request_id=req-connect-sql-context-1 "
            "path=/copilotkit/agent/default/connect "
        )
        for message in sql_debug_messages
    )


def _read_log_payload(
    caplog: pytest.LogCaptureFixture,
    event_type: str,
) -> dict[str, Any]:
    for record in caplog.records:
        if record.name != "keeya_api.routers.copilotkit":
            continue
        message = record.getMessage()
        if "this is debug info " not in message:
            continue
        raw_payload = message.split("this is debug info ", 1)[1]
        payload = cast(dict[str, Any], json.loads(raw_payload))
        if payload.get("event_type") == event_type:
            return payload
    raise AssertionError(f"missing log event {event_type}")
