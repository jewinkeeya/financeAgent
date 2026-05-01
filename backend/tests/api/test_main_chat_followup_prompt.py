"""Main Chat follow-up prompt context regression tests."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import companies, metadata, sessions, user_company_access, users


def _seed_runtime_db(tmp_path: Path) -> str:
    """初始化 follow-up prompt 测试所需的最小认证数据库。"""

    database_url = f"sqlite:///{tmp_path / 'main_chat_followup.db'}"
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


def _auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "chat",
    }


def _runtime_payload(messages: list[dict[str, str]]) -> dict[str, object]:
    return {
        "threadId": "keeya-main-chat",
        "runId": "run_follow_up_context",
        "messages": messages,
        "tools": [],
        "context": [],
        "state": {},
        "forwardedProps": {},
    }


def _build_anthropic_stream_body(
    *,
    text_chunks: list[str],
    response_id: str,
    input_tokens: int,
    output_tokens: int,
) -> bytes:
    """构造 Anthropic Messages API 的最小 SSE 响应体。"""

    raw_events = [
        {
            "event": "message_start",
            "data": {
                "type": "message_start",
                "message": {
                    "id": response_id,
                    "usage": {
                        "input_tokens": input_tokens,
                    },
                },
            },
        },
        {
            "event": "content_block_start",
            "data": {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "text",
                    "text": "",
                },
            },
        },
        *[
            {
                "event": "content_block_delta",
                "data": {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {
                        "type": "text_delta",
                        "text": text_chunk,
                    },
                },
            }
            for text_chunk in text_chunks
        ],
        {
            "event": "content_block_stop",
            "data": {
                "type": "content_block_stop",
                "index": 0,
            },
        },
        {
            "event": "message_delta",
            "data": {
                "type": "message_delta",
                "delta": {
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                },
                "usage": {
                    "output_tokens": output_tokens,
                },
            },
        },
        {
            "event": "message_stop",
            "data": {
                "type": "message_stop",
            },
        },
    ]
    return "".join(
        f"event: {item['event']}\ndata: {json.dumps(item['data'], ensure_ascii=False)}\n\n"
        for item in raw_events
    ).encode("utf-8")


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个测试准备隔离数据库与 Main Agent provider 环境。"""

    for key in (
        "KEEYA_AGENT_PROVIDER",
        "KEEYA_AGENT_MODEL",
        "KEEYA_AGENT_MODEL_FAMILY",
        "KEEYA_AGENT_API_KEY",
        "KEEYA_AGENT_BASE_URL",
        "KEEYA_COPILOT_CHAT_ENABLED",
        "KEEYA_COPILOT_CHAT_PROVIDER",
        "KEEYA_COPILOT_CHAT_MODEL",
        "KEEYA_COPILOT_CHAT_MODEL_FAMILY",
        "KEEYA_COPILOT_CHAT_API_KEY",
        "KEEYA_COPILOT_CHAT_BASE_URL",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("KEEYA_DATABASE_URL", _seed_runtime_db(tmp_path))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_run_provider_prompt_keeps_recent_conversation_window_for_short_follow_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider prompt 必须保留最近对话窗口，避免“确认”失去上一轮语义。"""

    client = TestClient(create_app())
    observed: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed["json"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                content=_build_anthropic_stream_body(
                    text_chunks=["已收到确认。"],
                    response_id="msg_follow_up_prompt",
                    input_tokens=11,
                    output_tokens=4,
                ),
                headers={"content-type": "text/event-stream"},
                request=request,
            )
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload(
            [
                {
                    "id": "msg_user_1",
                    "role": "user",
                    "content": "把所有 Amazon Ads 的费用默认归到 PCG 623400。",
                },
                {
                    "id": "msg_assistant_1",
                    "role": "assistant",
                    "content": (
                        "我需要确认两个细节：是否适用于所有包含 Amazon Ads 的交易描述？"
                        "如果已有其他分类，是否需要覆盖？"
                    ),
                },
                {
                    "id": "msg_user_2",
                    "role": "user",
                    "content": "确认",
                },
            ]
        ),
    )

    assert response.status_code == 200
    request_json = cast(dict[str, object], observed["json"])
    prompt_text = cast(
        str,
        cast(list[dict[str, object]], request_json["messages"])[0]["content"][0]["text"],
    )

    assert "Recent conversation window" in prompt_text
    assert "Amazon Ads" in prompt_text
    assert "是否需要覆盖" in prompt_text
    assert '"role": "assistant"' in prompt_text
    assert '"content": "确认"' in prompt_text
    assert (
        "Resolve short follow-up replies" in cast(str, request_json["system"])
    )
