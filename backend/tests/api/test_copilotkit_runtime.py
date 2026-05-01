"""CopilotKit runtime API 契约测试。

这个文件守护前端主聊天面板依赖的 `/copilotkit` REST + SSE 边界：
1. Vite 代理打到后端后，runtime 必须能声明 default agent；
2. `connect`/`run` 必须返回可被 CopilotKit 客户端消费的 SSE 事件序列；
3. 正式鉴权开启时，runtime 不能绕过 session header。
"""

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
from keeya_api.application.analysis_query import AnalysisQueryResponse
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.memory.files import ensure_memory_workspace, read_working_set_payload
from keeya_api.memory.rule_topics import upsert_rule_topic
from keeya_api.memory.scope import build_memory_scope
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
    companies,
    user_company_access,
    metadata,
    sessions,
    users,
)


def _seed_runtime_db(tmp_path: Path) -> str:
    """初始化 runtime 测试所需的最小认证数据库。"""

    database_url = f"sqlite:///{tmp_path / 'copilotkit_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(users.insert().values(id="user_owner_1", email="owner@example.com"))
        connection.execute(
            user_company_access.insert().values(
                id="access_finance_1",
                company_id="company_demo",
                user_id="user_finance_1",
                role="finance",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_owner_1",
                company_id="company_demo",
                user_id="user_owner_1",
                role="owner",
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
        connection.execute(
            sessions.insert().values(
                id="teams:team_bot:owner-session",
                company_id="company_demo",
                actor_id="user_owner_1",
                channel="team_bot",
            )
        )

    engine.dispose()
    return database_url


def _auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "chat",
    }


def _owner_auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "teams:team_bot:owner-session",
        "X-Keeya-Request-Source": "chat",
    }


def _runtime_payload(message_text: str) -> dict[str, Any]:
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


def _build_chat_memory_scope(root: Path) -> Any:
    auth_context = AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query", "memory.rule_write"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
    scope = build_memory_scope(auth_context, root=root)
    ensure_memory_workspace(scope)
    return scope


def _parse_sse_events(response: Any) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    for line in response.text.splitlines():
        if not line.startswith("data: "):
            continue
        events.append(cast(dict[str, Any], json.loads(line.removeprefix("data: "))))

    return events


def _parse_sse_data_lines(raw_text: str) -> list[dict[str, Any]]:
    """只按默认 `data:` 行解析 SSE，模拟当前 CopilotKit data-only 消费路径。"""

    events: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            events.append(cast(dict[str, Any], json.loads(line.removeprefix("data: "))))
    return events


def _assert_valid_ag_ui_types(events: list[dict[str, Any]]) -> None:
    valid_types = {
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
        "RUN_ERROR",
        "TOOL_CALL_START",
        "TOOL_CALL_RESULT",
    }
    assert {str(event["type"]) for event in events}.issubset(valid_types)


def _collect_text_message_deltas(events: list[dict[str, Any]]) -> list[str]:
    """提取主聊天 SSE 里的 assistant 增量文本片段，便于断言真流式行为。"""

    return [
        str(event["delta"])
        for event in events
        if event.get("type") == "TEXT_MESSAGE_CONTENT" and event.get("delta")
    ]


def _build_anthropic_stream_body(
    *,
    text_chunks: list[str],
    response_id: str,
    input_tokens: int,
    output_tokens: int,
) -> bytes:
    """构造 Anthropic Messages API 的最小 SSE 响应体，供 runtime 流式测试复用。

    这里显式输出 `message_start -> content_block_delta* -> message_delta -> message_stop`
    的事件序列，用来模拟真实 provider 的逐段文本产出。测试通过这份 fixture
    断言两件事：1）runtime 请求体必须启用 `stream=true`；2）主聊天必须把每个
    text delta 单独映射成 `TEXT_MESSAGE_CONTENT`，而不是把整段文本一次性塞回 SSE。
    """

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


def _build_anthropic_tool_use_stream_body(
    *,
    tool_use_id: str,
    tool_name: str,
    partial_json: str,
    response_id: str,
    input_tokens: int,
    output_tokens: int,
) -> bytes:
    """构造带 `tool_use` 的 Anthropic SSE 响应，验证主聊天真 tool loop。"""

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
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": tool_name,
                    "input": {},
                },
            },
        },
        {
            "event": "content_block_delta",
            "data": {
                "type": "content_block_delta",
                "index": 0,
                "delta": {
                    "type": "input_json_delta",
                    "partial_json": partial_json,
                },
            },
        },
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
                    "stop_reason": "tool_use",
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


def _assert_run_started_input_contract(event: dict[str, Any]) -> None:
    """校验 RUN_STARTED.input 满足当前前端 AG-UI 客户端会强校验的最小契约。"""

    input_payload = cast(dict[str, Any], event["input"])

    #     # app/chat 当前直接复用 CopilotKit -> AG-UI 客户端消费 RUN_STARTED.input。
    # 这里要守住三个关键约束：
    # 1. `parentRunId` 缺省时必须省略，不能传 `null`；
    # 2. `tools` / `context` / `forwardedProps` 必须始终给出，哪怕是空集合；
    # 3. `threadId` / `runId` 要与顶层事件保持一致，避免客户端把首帧判成非法输入。
    assert input_payload["threadId"] == event["threadId"]
    assert input_payload["runId"] == event["runId"]
    assert "parentRunId" not in input_payload
    assert input_payload["state"] == {}
    assert isinstance(input_payload["messages"], list)
    assert input_payload["tools"] == []
    assert input_payload["context"] == []
    assert input_payload["forwardedProps"] == {}


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个测试准备隔离数据库，并强制走正式 auth 恢复链路。"""

    # 中文注释：主聊天 provider 测试必须显式声明所需环境变量，不能继承开发机
    # 上的真实 KEEYA_AGENT_* 或旧 Copilot 凭证，否则普通 runtime 契约测试可能
    # 意外打到外部网络。这里统一清空身份/凭证/端点类变量；单个测试再按场景
    # 通过 monkeypatch.setenv 注入 stub HTTP 所需的配置。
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


def test_runtime_info_exposes_default_agent_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_runtime_info_exposes_default_agent_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())

    response = client.get("/copilotkit/info")

    assert response.status_code == 200
    payload = cast(dict[str, Any], response.json())
    assert payload["mode"] == "sse"
    assert payload["audioFileTranscriptionEnabled"] is False
    assert payload["agents"]["default"]["name"] == "default"
    assert payload["agents"]["default"]["description"]


def test_connect_returns_sse_handshake_events() -> None:
    """
    测试说明：
    测试场景标识：
    test_connect_returns_sse_handshake_events
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/connect",
        headers=_auth_headers(),
        json={"threadId": "keeya-main-chat", "runId": "run_connect_1"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse_events(response)
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_FINISHED"]
    assert events[0]["threadId"] == "keeya-main-chat"
    assert events[0]["runId"] == "run_connect_1"
    _assert_run_started_input_contract(events[0])


def test_run_streams_assistant_message_events() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_streams_assistant_message_events
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("111"),
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse_events(response)
    assert [event["type"] for event in events] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    _assert_run_started_input_contract(events[0])
    assert events[1]["messageId"]
    assert events[2]["delta"]
    assert "finance" in str(events[2]["delta"]).lower()
    assert events[-1]["threadId"] == "keeya-main-chat"


def test_run_sse_keeps_default_data_frames_and_heartbeat_comment() -> None:
    """SSE 兼容层只能追加 metadata/comment，不能替换 CopilotKit 默认 data path。"""

    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("111"),
    )

    assert response.status_code == 200
    assert response.text.startswith(": keep_alive\n\n")
    assert "event: run_started" not in response.text
    events = _parse_sse_data_lines(response.text)
    _assert_valid_ag_ui_types(events)
    assert [event["type"] for event in events] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_FINISHED",
    ]
    assert events[0]["keeya_sse_event"] == "run_started"
    assert events[-1]["keeya_sse_event"] == "run_result"


def test_run_business_route_does_not_emit_synthetic_tool_lifecycle_events() -> None:
    """deterministic 业务 route 不应再把 prompt 选择兼容层伪装成真实 tool 调用。"""

    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Generate a report for the current company."),
    )

    assert response.status_code == 200
    events = _parse_sse_data_lines(response.text)
    _assert_valid_ag_ui_types(events)
    event_types = [event["type"] for event in events]
    assert "TOOL_CALL_START" not in event_types
    assert "TOOL_CALL_RESULT" not in event_types
    assert events[-1]["type"] == "RUN_FINISHED"


def test_run_provider_tool_loop_emits_real_tool_lifecycle_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider `tool_use` 必须真正执行本地 tool，并把 tool_result 回送到下一轮。"""

    client = TestClient(create_app())
    observed_requests: list[dict[str, object]] = []
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            request_json = cast(dict[str, object], json.loads(request.content.decode()))
            observed_requests.append(request_json)
            if len(observed_requests) == 1:
                return httpx.Response(
                    200,
                    content=_build_anthropic_tool_use_stream_body(
                        tool_use_id="toolu_approval_1",
                        tool_name="approve_request",
                        partial_json=json.dumps(
                            {
                                "ticket": {
                                    "ticket_id": "approval_demo_1",
                                    "ticket_type": "expense",
                                    "status": "pending_finance",
                                    "current_node": "finance_review",
                                    "amount_minor": 108500,
                                    "currency": "EUR",
                                    "source_channel": "team_bot",
                                    "risk_tags": [],
                                    "requires_department_review": False,
                                },
                                "comment": "Looks good.",
                            },
                            ensure_ascii=False,
                        ),
                        response_id="msg_tool_round_1",
                        input_tokens=20,
                        output_tokens=10,
                    ),
                    headers={"content-type": "text/event-stream"},
                    request=request,
                )
            return httpx.Response(
                200,
                content=_build_anthropic_stream_body(
                    text_chunks=["Approval tool executed successfully."],
                    response_id="msg_tool_round_2",
                    input_tokens=25,
                    output_tokens=12,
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

    payload = _runtime_payload("Explain this workspace context.")
    payload["state"] = {"module_hint": "approvals"}
    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_owner_auth_headers(),
        json=payload,
    )

    assert response.status_code == 200
    assert len(observed_requests) == 2
    second_messages = cast(list[dict[str, object]], observed_requests[1]["messages"])
    assert second_messages[1]["role"] == "assistant"
    assistant_blocks = cast(list[dict[str, object]], second_messages[1]["content"])
    assert assistant_blocks[0]["type"] == "tool_use"
    assert assistant_blocks[0]["name"] == "approve_request"
    assert second_messages[2]["role"] == "user"
    tool_result_blocks = cast(list[dict[str, object]], second_messages[2]["content"])
    assert tool_result_blocks[0]["type"] == "tool_result"
    assert tool_result_blocks[0]["tool_use_id"] == "toolu_approval_1"
    assert "approved" in str(tool_result_blocks[0]["content"]).lower()

    events = _parse_sse_data_lines(response.text)
    event_types = [event["type"] for event in events]
    assert "TOOL_CALL_START" in event_types
    assert "TOOL_CALL_RESULT" in event_types
    tool_start = next(event for event in events if event["type"] == "TOOL_CALL_START")
    tool_result = next(event for event in events if event["type"] == "TOOL_CALL_RESULT")
    assert tool_start["toolCallName"] == "approve_request"
    assert tool_result["toolCallId"] == tool_start["toolCallId"]
    assert tool_result["keeya_sse_event"] == "tool_call_result"
    assert "approved" in str(tool_result["content"]).lower()


def test_run_stream_exception_emits_run_error_and_finished_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """tool/provider 异常不能静默截断 SSE；必须显式输出 RUN_ERROR 和最终 result。"""

    def broken_stream(*, auth_context: AuthContext, request_payload: dict[str, object]) -> Any:
        del auth_context, request_payload
        if False:
            yield ""
        raise RuntimeError("tool exploded")

    monkeypatch.setattr(
        "keeya_api.routers.copilotkit.stream_copilot_chat_reply",
        broken_stream,
    )
    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Run a tool."),
    )

    assert response.status_code == 200
    events = _parse_sse_data_lines(response.text)
    _assert_valid_ag_ui_types(events)
    assert [event["type"] for event in events] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_END",
        "RUN_ERROR",
        "RUN_FINISHED",
    ]
    assert events[-2]["code"] == "copilot_run_failed"
    result = cast(dict[str, object], events[-1]["result"])
    assert result["status"] == "error"
    assert result["provider_error_code"] == "copilot_run_failed"


def test_run_uses_provider_reply_from_main_agent_config_without_copilot_enabled(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_run_uses_provider_reply_from_main_agent_config_without_copilot_enabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())
    observed: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.anthropic.test":
            observed["url"] = str(request.url)
            observed["headers"] = dict(request.headers)
            observed["json"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                content=_build_anthropic_stream_body(
                    text_chunks=[
                        "Provider reply: ",
                        "I can help you review ",
                        "invoices and reports.",
                    ],
                    response_id="msg_copilot_1",
                    input_tokens=123,
                    output_tokens=45,
                ),
                headers={"content-type": "text/event-stream"},
                request=request,
            )
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "test-main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.anthropic.test")
    monkeypatch.setenv("KEEYA_LLM_DEBUG_LOGGING", "true")
    monkeypatch.setattr(httpx.Client, "send", fake_send)
    caplog.set_level("INFO", logger="keeya.llm_debug")

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Please summarize what you can help me with."),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    text_deltas = _collect_text_message_deltas(events)
    assert len(text_deltas) == 3
    assert "".join(text_deltas) == "Provider reply: I can help you review invoices and reports."
    assert observed["url"] == "https://api.anthropic.test/v1/messages"
    assert cast(dict[str, str], observed["headers"])["x-api-key"] == "test-main-agent-key"
    assert cast(dict[str, object], observed["json"])["model"] == "claude-sonnet-4-5"
    assert cast(dict[str, object], observed["json"])["stream"] is True
    assert cast(dict[str, object], observed["json"])["tools"] == []
    result = cast(dict[str, object], events[-1]["result"])
    assert result["reply_kind"] == "model_text"
    assert result["runtime_mode"] == "provider"
    assert result["provider_name"] == "anthropic_messages"
    assert result["model"] == "claude-sonnet-4-5"
    assert result["provider_response_id"] == "msg_copilot_1"
    assert result["provider_token_in"] == 123
    assert result["provider_token_out"] == 45
    assert result["provider_error_code"] is None
    assert result["business_trustworthy"] is False
    llm_events = [
        cast(dict[str, object], record.args[0])
        for record in caplog.records
        if record.name == "keeya.llm_debug" and record.args
    ]
    assert [event["event_type"] for event in llm_events] == ["llm.request", "llm.response"]
    assert llm_events[0]["call_site"] == "main_agent.copilot_chat"
    assert llm_events[0]["provider"] == "anthropic_messages"
    assert llm_events[0]["model"] == "claude-sonnet-4-5"
    assert "Please summarize what you can help me with." in str(llm_events[0]["request"])
    assert "Provider reply: I can help you review invoices and reports." in str(
        llm_events[1]["response"]
    )
    assert "test-main-agent-key" not in str(llm_events)


def test_run_provider_request_injects_tools_for_resolved_module_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实 Anthropic request body 必须按 module_hint 注入 tool 子集，而不是只测 helper。"""

    client = TestClient(create_app())
    observed: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed["url"] = str(request.url)
            observed["json"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                content=_build_anthropic_stream_body(
                    text_chunks=["Analysis context reply."],
                    response_id="msg_tools_injected",
                    input_tokens=12,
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

    payload = _runtime_payload("Explain this workspace context.")
    payload["state"] = {"module_hint": "analysis"}
    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=payload,
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    request_json = cast(dict[str, object], observed["json"])
    tools = cast(list[dict[str, object]], request_json["tools"])
    assert [tool["name"] for tool in tools] == ["nl_query"]
    assert cast(dict[str, object], tools[0]["input_schema"])["type"] == "object"
    result = cast(dict[str, object], events[-1]["result"])
    assert result["tools_injected"] == ["nl_query"]


def test_run_provider_request_filters_approval_tools_to_l7_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """provider 普通聊天也不能注入超出 approval L7 allowlist 的工具 schema。"""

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
                    text_chunks=["Approval context reply."],
                    response_id="msg_approval_tools_filtered",
                    input_tokens=12,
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

    payload = _runtime_payload("Explain this workspace context.")
    payload["state"] = {"module_hint": "approvals"}
    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_owner_auth_headers(),
        json=payload,
    )

    assert response.status_code == 200
    request_json = cast(dict[str, object], observed["json"])
    tools = cast(list[dict[str, object]], request_json["tools"])
    assert [tool["name"] for tool in tools] == [
        "approve_request",
        "reject_request",
        "return_for_supplement",
    ]


@pytest.mark.parametrize(
    ("headers", "module_hint"),
    (
        (_auth_headers(), "approvals"),
        (_owner_auth_headers(), "analysis"),
    ),
)
def test_run_provider_request_uses_empty_tools_for_unsupported_role_channel(
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
    module_hint: str,
) -> None:
    """provider tool 注入必须同时通过当前 AuthContext role/channel 支持矩阵。"""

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
                    text_chunks=["Unsupported context reply."],
                    response_id="msg_unsupported_context_tools_empty",
                    input_tokens=12,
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

    payload = _runtime_payload("Explain this workspace context.")
    payload["state"] = {"module_hint": module_hint}
    response = client.post(
        "/copilotkit/agent/default/run",
        headers=headers,
        json=payload,
    )

    assert response.status_code == 200
    request_json = cast(dict[str, object], observed["json"])
    assert request_json["tools"] == []


def test_run_provider_request_uses_empty_tools_for_forecast_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """forecast module 的 hard constraint 必须落到实际 provider tools=[] 请求体。"""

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
                    text_chunks=["Forecast workspace context reply."],
                    response_id="msg_forecast_tools_empty",
                    input_tokens=8,
                    output_tokens=3,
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

    payload = _runtime_payload("Explain this workspace context.")
    payload["state"] = {"module_hint": "forecast"}
    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=payload,
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert cast(dict[str, object], observed["json"])["tools"] == []
    result = cast(dict[str, object], events[-1]["result"])
    assert result["tools_injected"] == []


def test_run_provider_http_failure_falls_back_with_distinct_error_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Main Agent provider 已发起 HTTP 后失败时，必须区别于缺 key 配置失败。"""

    client = TestClient(create_app())
    observed: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed["url"] = str(request.url)
            observed["headers"] = dict(request.headers)
            observed["json"] = json.loads(request.content.decode())
            return httpx.Response(
                429,
                json={"error": {"message": "rate limited"}},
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
        json=_runtime_payload("Hello"),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    _assert_valid_ag_ui_types(events)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    result = cast(dict[str, object], events[-1]["result"])
    assert observed["url"] == "https://api.main-agent.test/v1/messages"
    assert cast(dict[str, str], observed["headers"])["x-api-key"] == "main-agent-key"
    assert cast(dict[str, object], observed["json"])["model"] == "claude-sonnet-4-5"
    assert result["runtime_mode"] == "fallback_error"
    assert result["provider_name"] == "anthropic_messages"
    assert result["model"] == "claude-sonnet-4-5"
    assert result["provider_error_code"] == "copilot_chat_provider_http_429"
    assert result["business_trustworthy"] is False


def test_run_calls_main_agent_provider_even_when_legacy_copilot_enabled_is_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧 Copilot enabled 开关不能再阻断完整 Main Agent 配置的普通聊天调用。"""

    client = TestClient(create_app())
    observed: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed["url"] = str(request.url)
            observed["headers"] = dict(request.headers)
            observed["json"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                content=_build_anthropic_stream_body(
                    text_chunks=["Main ", "Agent ", "reply."],
                    response_id="msg_main_agent_1",
                    input_tokens=10,
                    output_tokens=5,
                ),
                headers={"content-type": "text/event-stream"},
                request=request,
            )
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_COPILOT_CHAT_ENABLED", "false")
    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Plain chat should still use the Main Agent."),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert "".join(_collect_text_message_deltas(events)) == "Main Agent reply."
    assert observed["url"] == "https://api.main-agent.test/v1/messages"
    assert cast(dict[str, str], observed["headers"])["x-api-key"] == "main-agent-key"
    assert cast(dict[str, object], observed["json"])["model"] == "claude-sonnet-4-5"
    assert cast(dict[str, object], observed["json"])["stream"] is True


def test_run_missing_main_agent_key_falls_back_without_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺少 Main Agent key 时只返回安全 fallback，并暴露稳定诊断码。"""

    client = TestClient(create_app())
    observed_http_calls: list[str] = []
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed_http_calls.append(str(request.url))
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-sonnet-4-5")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Hello"),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert observed_http_calls == []
    result = cast(dict[str, object], events[-1]["result"])
    assert result["runtime_mode"] == "fallback_unavailable"
    assert result["provider_error_code"] == "main_agent_provider_api_key_missing"
    assert result["business_trustworthy"] is False


@pytest.mark.parametrize("provider_name", ["openai_responses", "generic_chat_model"])
def test_run_unsupported_main_agent_provider_falls_back_without_http(
    monkeypatch: pytest.MonkeyPatch,
    provider_name: str,
) -> None:
    """不支持的 Main Agent provider 不应尝试网络调用，避免误打未知端点。"""

    client = TestClient(create_app())
    observed_http_calls: list[str] = []
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.unsupported.test":
            observed_http_calls.append(str(request.url))
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", provider_name)
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "gpt-test")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.unsupported.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Hello"),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert observed_http_calls == []
    result = cast(dict[str, object], events[-1]["result"])
    assert result["runtime_mode"] == "fallback_unavailable"
    assert result["provider_error_code"] == "main_agent_provider_unsupported"
    assert result["provider_name"] == provider_name
    assert result["model"] == "gpt-test"


def test_run_legacy_copilot_identity_isolated_from_main_agent_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只有旧 Copilot 身份/凭证变量时不得触发 provider，Main Agent key 才是入口。"""

    client = TestClient(create_app())
    observed_http_calls: list[str] = []
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.old-copilot.test":
            observed_http_calls.append(str(request.url))
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_COPILOT_CHAT_ENABLED", "true")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_MODEL", "claude-old")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_API_KEY", "old-copilot-key")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_BASE_URL", "https://api.old-copilot.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Hello"),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert observed_http_calls == []
    result = cast(dict[str, object], events[-1]["result"])
    assert result["provider_error_code"] == "main_agent_provider_api_key_missing"
    assert result["provider_name"] == "anthropic_messages"
    assert result["model"] != "claude-old"


def test_run_prefers_main_agent_config_when_legacy_copilot_config_conflicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新旧配置同时存在时，provider identity/key/model/base_url 必须来自 Main Agent。"""

    client = TestClient(create_app())
    observed: dict[str, object] = {}
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed["url"] = str(request.url)
            observed["headers"] = dict(request.headers)
            observed["json"] = json.loads(request.content.decode())
            return httpx.Response(
                200,
                content=_build_anthropic_stream_body(
                    text_chunks=["Main ", "Agent ", "wins."],
                    response_id="msg_main_agent_conflict",
                    input_tokens=11,
                    output_tokens=6,
                ),
                headers={"content-type": "text/event-stream"},
                request=request,
            )
        if request.url.host == "testserver":
            return original_send(self, request, **kwargs)
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    monkeypatch.setenv("KEEYA_COPILOT_CHAT_ENABLED", "true")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_MODEL", "claude-old")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_API_KEY", "old-copilot-key")
    monkeypatch.setenv("KEEYA_COPILOT_CHAT_BASE_URL", "https://api.old-copilot.test")
    monkeypatch.setenv("KEEYA_AGENT_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_AGENT_MODEL", "claude-main")
    monkeypatch.setenv("KEEYA_AGENT_API_KEY", "main-agent-key")
    monkeypatch.setenv("KEEYA_AGENT_BASE_URL", "https://api.main-agent.test")
    monkeypatch.setattr(httpx.Client, "send", fake_send)

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Hello"),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert "".join(_collect_text_message_deltas(events)) == "Main Agent wins."
    assert observed["url"] == "https://api.main-agent.test/v1/messages"
    assert cast(dict[str, str], observed["headers"])["x-api-key"] == "main-agent-key"
    assert cast(dict[str, object], observed["json"])["model"] == "claude-main"
    assert cast(dict[str, object], observed["json"])["stream"] is True
    result = cast(dict[str, object], events[-1]["result"])
    assert result["provider_name"] == "anthropic_messages"
    assert result["model"] == "claude-main"


def test_business_orchestrator_reply_skips_provider_even_with_main_agent_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """业务型请求必须先由本地 orchestrator/Tool 承接，不能进入自由 provider。"""

    client = TestClient(create_app())
    observed_http_calls: list[str] = []
    original_send = httpx.Client.send

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: Any,
    ) -> httpx.Response:
        if request.url.host == "api.main-agent.test":
            observed_http_calls.append(str(request.url))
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
        json=_runtime_payload("Please forecast next month cash flow."),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    assert observed_http_calls == []
    result = cast(dict[str, object], events[-1]["result"])
    assert result["reply_kind"] == "forecast_handoff"
    assert result["business_trustworthy"] is False
    prompt_selection = cast(dict[str, object], result["prompt_selection"])
    assert prompt_selection["status"] == "rejected"
    assert prompt_selection["reason_code"] == "forecast_gateway_required"
    assert prompt_selection["prompt_id"] is None
    assert prompt_selection["tools_injected"] == []


@pytest.mark.parametrize(
    ("message", "reply_kind", "prompt_id", "allowed_function", "tools_injected"),
    (
        (
            "Generate a report for the current company.",
            "report_period_clarification",
            "reporting.generate_report",
            "generate_report",
            ["generate_report"],
        ),
        (
            "Classify these imported transactions.",
            "classification_scope_required",
            "reconciliation.classify_transactions",
            "classify_transactions",
            ["classify_transactions"],
        ),
        (
            "Reconcile this bank transaction with the invoice.",
            "reconciliation_scope_required",
            "reconciliation.match_invoice",
            "match_invoice",
            ["match_invoice"],
        ),
    ),
)
def test_main_chat_business_routes_include_prompt_selection_evidence(
    message: str,
    reply_kind: str,
    prompt_id: str,
    allowed_function: str,
    tools_injected: list[str],
) -> None:
    """业务 route 的响应必须带 prompt 选择证据，但不能泄露完整 prompt。"""

    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload(message),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    result = cast(dict[str, object], events[-1]["result"])
    assert result["reply_kind"] == reply_kind
    assert result["business_trustworthy"] is False
    prompt_selection = cast(dict[str, object], result["prompt_selection"])
    assert prompt_selection["status"] == "selected"
    assert prompt_selection["prompt_id"] == prompt_id
    assert prompt_selection["module_hint"] in {"reconciliation", "reports"}
    assert prompt_selection["role"] == "finance"
    assert prompt_selection["channel"] == "desktop"
    assert str(prompt_selection["layer_hash"]).startswith("sha256:")
    assert prompt_selection["content_hash"] == prompt_selection["layer_hash"]
    assert prompt_selection["hash_schema_version"] == "prompt_selection_evidence.v1"
    assert isinstance(prompt_selection["layer_order"], list)
    tool_policy = cast(dict[str, object], prompt_selection["tool_policy"])
    assert tool_policy["allowed_functions"] == [allowed_function]
    assert tool_policy["default_deny"] is True
    assert prompt_selection["tool_allowlist"] == [allowed_function]
    assert prompt_selection["tools_injected"] == tools_injected
    assert "assembled_prompt" not in prompt_selection
    assert "prompt_body" not in prompt_selection


def test_main_chat_prompt_hash_stays_stable_after_reconnect_like_repeat() -> None:
    """同一输入二次重连必须得到相同 prompt hash，不能受 run 顺序影响。"""

    client = TestClient(create_app())
    payload = _runtime_payload("Generate a report for the current company.")

    first_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json={**payload, "runId": "run_reconnect_1"},
    )
    second_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json={**payload, "runId": "run_reconnect_2"},
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    first_result = cast(dict[str, object], _parse_sse_events(first_response)[-1]["result"])
    second_result = cast(dict[str, object], _parse_sse_events(second_response)[-1]["result"])
    first_prompt = cast(dict[str, object], first_result["prompt_selection"])
    second_prompt = cast(dict[str, object], second_result["prompt_selection"])
    assert first_prompt["layer_hash"] == second_prompt["layer_hash"]
    assert first_prompt["content_hash"] == second_prompt["content_hash"]


def test_main_chat_analysis_route_includes_prompt_selection_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """analysis 执行前必须先选中 analysis.nl_query 并把证据放入响应。"""

    def fake_execute(self: object, request: object, *, auth_context: AuthContext) -> object:
        return AnalysisQueryResponse(
            status="success",
            question_normalized="show top expenses",
            sql_generated="SELECT 1",
            sql_executed="SELECT 1",
            sql_hash="sha256:test",
            result_data=[],
            row_count=0,
            interpretation=None,
            visualization={},
            canvas_view=None,
            suggested_follow_up_question=None,
            guardrail_status="allowed",
            guardrail_flags=[],
            execution_status="success",
            error_category=None,
            error_message=None,
            query_intent="top_expense_categories",
            business_trustworthy=False,
            meta={},
        )

    monkeypatch.setattr(
        "keeya_api.application.copilot_orchestrator.AnalysisQueryService.execute",
        fake_execute,
    )
    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Show the top expense categories."),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    result = cast(dict[str, object], events[-1]["result"])
    assert result["reply_kind"] == "analysis_result"
    prompt_selection = cast(dict[str, object], result["prompt_selection"])
    assert prompt_selection["status"] == "selected"
    assert prompt_selection["prompt_id"] == "analysis.nl_query"
    assert str(prompt_selection["layer_hash"]).startswith("sha256:")
    assert prompt_selection["content_hash"] == prompt_selection["layer_hash"]
    assert prompt_selection["tool_allowlist"] == ["nl_query"]
    assert cast(dict[str, object], prompt_selection["tool_policy"])[
        "allowed_functions"
    ] == ["nl_query"]
    assert prompt_selection["tools_injected"] == ["nl_query"]


def test_main_chat_approval_route_injects_only_l7_decision_tools() -> None:
    """owner team_bot 审批 route 必须按当前 prompt 的 L7 allowlist 注入工具。"""

    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_owner_auth_headers(),
        json=_runtime_payload("Approve this expense request."),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    result = cast(dict[str, object], events[-1]["result"])
    assert result["reply_kind"] == "approval_scope_required"
    prompt_selection = cast(dict[str, object], result["prompt_selection"])
    assert prompt_selection["status"] == "selected"
    assert prompt_selection["prompt_id"] == "approval.owner_team_bot_decision"
    assert prompt_selection["tool_allowlist"] == [
        "approve_request",
        "reject_request",
        "return_for_supplement",
    ]
    assert prompt_selection["tools_injected"] == [
        "approve_request",
        "reject_request",
        "return_for_supplement",
    ]


def test_upload_intent_routes_to_ocr_module_without_non_ocr_prompt_selection() -> None:
    """upload/OCR intent 应进入 ocr module handoff，而不是 analysis/forecast route。"""

    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=_runtime_payload("Please OCR this invoice."),
    )

    assert response.status_code == 200
    events = _parse_sse_events(response)
    result = cast(dict[str, object], events[-1]["result"])
    assert result["reply_kind"] == "needs_source_file"
    prompt_selection = cast(dict[str, object], result["prompt_selection"])
    assert prompt_selection["status"] == "handoff"
    assert prompt_selection["module_hint"] == "ocr"
    assert prompt_selection["reason_code"] == "ocr_runtime_separate"
    assert prompt_selection["tools_injected"] == [
        "parse_bank_statement",
        "parse_invoice_document",
        "confirm_parsed_fields",
    ]


def test_run_requires_session_header_when_auth_enabled() -> None:
    """
    测试说明：
    测试场景标识：
    test_run_requires_session_header_when_auth_enabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(create_app())

    response = client.post(
        "/copilotkit/agent/default/run",
        headers={"X-Keeya-Request-Source": "chat"},
        json=_runtime_payload("hello"),
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "missing session id header"


def test_run_persists_short_term_memory_working_set_and_recall_hits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """主聊天 run 后应把短期 working set 真正落盘，并带上本轮 recall 命中。"""

    memory_root = tmp_path / "runtime-memory"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(memory_root))
    scope = _build_chat_memory_scope(memory_root)
    session_root = scope.session_root
    upsert_rule_topic(
        scope,
        counterparty_name="Amazon Ads Europe",
        industry_type="service",
        pcg_code="623400",
        reasoning="Recurring Amazon Ads spend should stay in marketing.",
        actor_id="user_finance_1",
        source_channel="desktop",
        confidence=1.0,
    )

    client = TestClient(create_app())
    payload = _runtime_payload("How should we classify recurring Amazon Ads Europe spend?")
    payload["context"] = [
        {
            "page": "transactions",
            "tab": "classification",
            "artifact_id": "artifact_123",
        }
    ]
    payload["state"] = {
        "filters": {"supplier": "Amazon Ads Europe"},
        "selected_ids": ["txn_1"],
        "task_status": "requires_user_action",
        "verification_status": "WARN",
        "verification_summary": "Need finance confirmation",
    }
    payload["forwardedProps"] = {
        "file_ids": ["file_1"],
        "ticket_id": "ticket_1",
    }

    response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=payload,
    )

    assert response.status_code == 200

    recent_turns = read_working_set_payload(session_root / "recent-turns.md")
    request_context = read_working_set_payload(session_root / "request-context.md")
    recalled_memory = read_working_set_payload(session_root / "recalled-memory.md")
    session_memory = read_working_set_payload(session_root / "session-memory.md")

    assert [entry["actor"] for entry in recent_turns[-2:]] == ["user", "assistant"]
    assert request_context["page"] == "transactions"
    assert request_context["artifact_id"] == "artifact_123"
    assert request_context["task_status"] == "requires_user_action"
    assert request_context["verification_status"] == "WARN"
    assert request_context["ticket_id"] == "ticket_1"
    assert [entry["slug"] for entry in recalled_memory] != []
    assert session_memory["surfaced_topic_slugs"] == [recalled_memory[0]["slug"]]
    assert session_memory["latest_task_state"] == "requires_user_action"
    assert (
        session_memory["last_user_query"]
        == "How should we classify recurring Amazon Ads Europe spend?"
    )


def test_run_skips_recall_for_weak_input_but_keeps_session_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """弱输入只保留会话窗口与 summary，不应重复沿用旧 recall 命中。"""

    memory_root = tmp_path / "runtime-memory"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(memory_root))
    scope = _build_chat_memory_scope(memory_root)
    session_root = scope.session_root
    upsert_rule_topic(
        scope,
        counterparty_name="Amazon Ads Europe",
        industry_type="service",
        pcg_code="623400",
        reasoning="Recurring Amazon Ads spend should stay in marketing.",
        actor_id="user_finance_1",
        source_channel="desktop",
        confidence=1.0,
    )

    client = TestClient(create_app())
    first_payload = _runtime_payload("How should we classify recurring Amazon Ads Europe spend?")
    first_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=first_payload,
    )
    assert first_response.status_code == 200
    first_session_memory = read_working_set_payload(session_root / "session-memory.md")
    assert first_session_memory["surfaced_topic_slugs"]

    second_payload = _runtime_payload("ok")
    second_response = client.post(
        "/copilotkit/agent/default/run",
        headers=_auth_headers(),
        json=second_payload,
    )

    assert second_response.status_code == 200
    recalled_memory = read_working_set_payload(session_root / "recalled-memory.md")
    second_session_memory = read_working_set_payload(session_root / "session-memory.md")

    assert recalled_memory == []
    assert (
        second_session_memory["surfaced_topic_slugs"]
        == first_session_memory["surfaced_topic_slugs"]
    )
