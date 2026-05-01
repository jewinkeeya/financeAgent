"""CopilotKit runtime 兼容路由。

前端主聊天面板目前通过 CopilotKit v2 的 REST + SSE 协议访问后端。
这个路由层只负责三件事：
1. 复用正式 auth 恢复链路，确保 chat 请求仍受 session 约束；
2. 输出 CopilotKit / AG-UI 需要的 runtime info 与事件流；
3. 把消息处理委托给应用服务，避免在 API handler 内堆业务逻辑。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Generator, Iterable, Mapping, Sequence
from time import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from keeya_api.application.chat_history import (
    ChatHistoryError,
    archive_main_chat_run,
    load_recent_main_chat_history,
    resolve_chat_client_platform,
)
from keeya_api.application.copilot_chat import stream_copilot_chat_reply
from keeya_api.application.copilot_chat_runtime import CopilotChatReply
from keeya_api.auth.service import AuthContextError, resolve_request_auth_context
from keeya_api.chat_history.constants import (
    CHAT_CLIENT_PLATFORM_HEADER,
    CHAT_HISTORY_MESSAGE_LIMIT,
    CHAT_HISTORY_PAGE_SIZE_DEFAULT,
)
from keeya_api.infra.structured_logging import structured_log_payload
from keeya_contracts.auth import AuthContext

router = APIRouter(prefix="/copilotkit", tags=["copilotkit"])
logger = logging.getLogger(__name__)

DEFAULT_AGENT_ID = "default"
RUNTIME_VERSION = "0.1.0"
SSE_KEEP_ALIVE_COMMENT = ": keep_alive\n\n"
REDACTED_DEBUG_VALUE = "[REDACTED]"
CONNECT_DEBUG_MAX_STRING_LENGTH = 1000
CONNECT_DEBUG_MAX_SEQUENCE_LENGTH = 50
CONNECT_DEBUG_SENSITIVE_KEY_MARKERS = (
    "authorization",
    "cookie",
    "credential",
    "csrf",
    "key",
    "password",
    "secret",
    "session",
    "token",
)
AG_UI_EVENT_TO_COMPAT_EVENT: dict[str, str] = {
    "RUN_STARTED": "run_started",
    "RUN_FINISHED": "run_result",
    "RUN_ERROR": "error",
    "TOOL_CALL_START": "tool_call_started",
    "TOOL_CALL_RESULT": "tool_call_result",
}
REQUEST_LOCALE_HEADER = "X-Keeya-Locale"


@router.get("/info")
def runtime_info() -> dict[str, object]:
    """声明当前可用 agent 与 CopilotKit 运行模式。"""

    return {
        "version": RUNTIME_VERSION,
        "mode": "sse",
        "audioFileTranscriptionEnabled": False,
        "agents": {
            DEFAULT_AGENT_ID: {
                "name": DEFAULT_AGENT_ID,
                "className": "KeeyaMainChatRuntime",
                "description": (
                    "Main chat finance runtime. It restores auth context and returns "
                    "safe assistant messages over AG-UI SSE."
                ),
            }
        },
    }


@router.post("/agent/{agent_id}/connect")
def connect_agent(
    agent_id: str,
    request: Request,
    payload: dict[str, object] | None = None,
) -> StreamingResponse:
    """返回 CopilotKit 建连所需的最小 SSE 握手事件。"""

    _ensure_supported_agent(agent_id)
    auth_context = _resolve_auth_context(request)

    request_payload = _with_request_locale(payload or {}, request)
    thread_id = _read_thread_id(request_payload)
    run_id = _read_run_id(request_payload)
    _log_connect_started(
        agent_id=agent_id,
        auth_context=auth_context,
        request_payload=request_payload,
        thread_id=thread_id,
        run_id=run_id,
    )

    events = (
        _build_run_started_event(
            thread_id=thread_id,
            run_id=run_id,
            request_payload=request_payload,
        ),
        _build_run_finished_event(
            thread_id=thread_id,
            run_id=run_id,
            result={"status": "connected"},
        ),
    )
    _log_connect_finished(
        agent_id=agent_id,
        auth_context=auth_context,
        thread_id=thread_id,
        run_id=run_id,
        response_events=events,
    )
    return _build_sse_response(events)


@router.post("/agent/{agent_id}/run")
def run_agent(
    agent_id: str,
    request: Request,
    payload: dict[str, object] | None = None,
) -> StreamingResponse:
    """执行一次主聊天回复，并以 AG-UI SSE 事件返回。"""

    _ensure_supported_agent(agent_id)
    auth_context = _resolve_auth_context(request)
    request_payload = _with_request_locale(payload or {}, request)
    thread_id = _read_thread_id(request_payload)
    run_id = _read_run_id(request_payload)
    client_platform = _resolve_client_platform(
        request=request,
        auth_context=auth_context,
    )
    message_id = f"assistant_{uuid4().hex}"

    return _build_sse_response(
        _build_run_events(
            auth_context=auth_context,
            request_payload=request_payload,
            thread_id=thread_id,
            run_id=run_id,
            message_id=message_id,
            client_platform=client_platform,
            agent_id=agent_id,
        )
    )


@router.get("/agent/{agent_id}/history/recent")
def recent_agent_history(
    agent_id: str,
    request: Request,
    limit: int = Query(CHAT_HISTORY_PAGE_SIZE_DEFAULT, ge=1, le=CHAT_HISTORY_MESSAGE_LIMIT),
    before_sequence_no: int | None = Query(None, ge=1),
) -> dict[str, object]:
    """返回当前用户在指定入口端下最近一条 Main Chat 会话历史页。"""

    _ensure_supported_agent(agent_id)
    auth_context = _resolve_auth_context(request)
    client_platform = _resolve_client_platform(
        request=request,
        auth_context=auth_context,
    )
    try:
        return load_recent_main_chat_history(
            auth_context=auth_context,
            agent_id=agent_id,
            client_platform=client_platform,
            limit=limit,
            before_sequence_no=before_sequence_no,
        )
    except ChatHistoryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/agent/{agent_id}/stop/{thread_id}")
def stop_agent(agent_id: str, thread_id: str) -> Response:
    """兼容 CopilotKit stop 请求。

    当前 runtime 还没有长任务中断状态，因此这里只返回 204 兼容协议。
    真正的中断语义应在后续接入正式 task engine 时再补全。
    """

    _ensure_supported_agent(agent_id)
    _ = thread_id
    return Response(status_code=204)


def _ensure_supported_agent(agent_id: str) -> None:
    """只允许当前主聊天默认 agent。"""

    if agent_id != DEFAULT_AGENT_ID:
        raise HTTPException(status_code=404, detail="copilot_agent_not_found")


def _resolve_auth_context(request: Request) -> AuthContext:
    """把 auth 服务抛出的领域错误映射成 HTTP 错误。"""

    try:
        return resolve_request_auth_context(request)
    except AuthContextError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _resolve_client_platform(*, request: Request, auth_context: AuthContext) -> str:
    """把入口端平台解析失败统一映射成 HTTP 400。"""

    try:
        return resolve_chat_client_platform(
            auth_context=auth_context,
            raw_client_platform=request.headers.get(CHAT_CLIENT_PLATFORM_HEADER),
        )
    except ChatHistoryError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _with_request_locale(
    request_payload: Mapping[str, object],
    request: Request,
) -> dict[str, object]:
    """把请求头里的 locale 补进 CopilotKit payload，供应用层统一读取。"""

    enriched_payload = dict(request_payload)
    if isinstance(enriched_payload.get("locale"), str) and enriched_payload["locale"].strip():
        return enriched_payload
    # 中文注释：Web Main Chat 当前通过 `X-Keeya-Locale` 请求头传递页面语言，
    # CopilotKit payload 本身不一定自带 locale。这里在路由层补齐后，
    # 后面的 orchestrator、provider tool executor 和审批草稿链路就能共享同一份语言上下文。
    locale = request.headers.get(REQUEST_LOCALE_HEADER)
    if isinstance(locale, str) and locale.strip():
        enriched_payload["locale"] = locale.strip()
    return enriched_payload


def _log_connect_started(
    *,
    agent_id: str,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    thread_id: str,
    run_id: str,
) -> None:
    """记录 CopilotKit connect 入参，排查前端握手 payload。"""

    # 中文注释：connect 是 CopilotKit 建连握手，不产生业务结果，但前端经常会在这里
    # 带 thread/run/state 等协议上下文。debug 日志只保留排障需要的 payload 摘要，
    # 并递归脱敏 token/session/cookie 等字段，避免调试日志泄漏登录凭证。
    logger.debug(
        "this is debug info %s",
        structured_log_payload(
            {
                "event_type": "copilotkit.connect.started",
                "agent_id": agent_id,
                "thread_id": thread_id,
                "run_id": run_id,
                "auth": _connect_debug_auth_payload(auth_context),
                "request_payload": _sanitize_connect_debug_value(request_payload),
            }
        ),
    )


def _log_connect_finished(
    *,
    agent_id: str,
    auth_context: AuthContext,
    thread_id: str,
    run_id: str,
    response_events: Sequence[Mapping[str, object]],
) -> None:
    """记录 CopilotKit connect 出参，排查 SSE 握手事件。"""

    # 中文注释：这里记录的是路由即将写入 SSE data 的业务事件，不记录 keep-alive comment。
    # 出参日志与实际响应使用同一组 event 对象，避免“日志显示成功但响应另行构造”的排障偏差。
    logger.debug(
        "this is debug info %s",
        structured_log_payload(
            {
                "event_type": "copilotkit.connect.finished",
                "agent_id": agent_id,
                "thread_id": thread_id,
                "run_id": run_id,
                "auth": _connect_debug_auth_payload(auth_context),
                "response_events": _sanitize_connect_debug_value(
                    [_with_sse_compat_metadata(event) for event in response_events]
                ),
            }
        ),
    )


def _connect_debug_auth_payload(auth_context: AuthContext) -> dict[str, object]:
    """返回 connect 日志里可安全打印的鉴权摘要。"""

    return {
        "company_id": auth_context.company_id,
        "actor_id": auth_context.actor_id,
        "user_id": auth_context.user_id,
        "actor_type": _enum_or_raw(auth_context.actor_type),
        "role": _enum_or_raw(auth_context.role),
        "channel": _enum_or_raw(auth_context.channel),
        "request_source": _enum_or_raw(auth_context.request_source),
    }


def _sanitize_connect_debug_value(value: object) -> object:
    """递归脱敏 connect debug payload 中的敏感键和值。"""

    if isinstance(value, Mapping):
        return {
            str(key): (
                REDACTED_DEBUG_VALUE
                if _is_connect_debug_sensitive_key(str(key))
                else _sanitize_connect_debug_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    ):
        limited_items = list(value[:CONNECT_DEBUG_MAX_SEQUENCE_LENGTH])
        sanitized_items = [_sanitize_connect_debug_value(item) for item in limited_items]
        if len(value) > CONNECT_DEBUG_MAX_SEQUENCE_LENGTH:
            sanitized_items.append(
                f"... [TRUNCATED {len(value) - CONNECT_DEBUG_MAX_SEQUENCE_LENGTH} items]"
            )
        return sanitized_items
    if isinstance(value, str) and len(value) > CONNECT_DEBUG_MAX_STRING_LENGTH:
        return f"{value[:CONNECT_DEBUG_MAX_STRING_LENGTH]}... [TRUNCATED]"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{type(value).__name__} {len(value)} bytes>"
    return value


def _is_connect_debug_sensitive_key(key: str) -> bool:
    normalized_key = key.lower()
    return any(marker in normalized_key for marker in CONNECT_DEBUG_SENSITIVE_KEY_MARKERS)


def _enum_or_raw(value: object) -> object:
    return getattr(value, "value", value)


def _read_thread_id(request_payload: Mapping[str, object]) -> str:
    """读取 CopilotKit 请求中的 thread id；缺失时生成后备值。"""

    thread_id = request_payload.get("threadId")
    if isinstance(thread_id, str) and thread_id:
        return thread_id
    return f"thread_{uuid4().hex}"


def _read_run_id(request_payload: Mapping[str, object]) -> str:
    """读取 CopilotKit 请求中的 run id；缺失时生成后备值。"""

    run_id = request_payload.get("runId")
    if isinstance(run_id, str) and run_id:
        return run_id
    return f"run_{uuid4().hex}"


def _build_run_started_event(
    *,
    thread_id: str,
    run_id: str,
    request_payload: Mapping[str, object],
) -> dict[str, object]:
    """构造 AG-UI 要求的 RUN_STARTED 事件。"""

    parent_run_id = request_payload.get("parentRunId")
    #     # CopilotKit 当前会把 RUN_STARTED.input 当成 AG-UI 的 RunAgentInput 重新校验。
    # 这里必须主动把输入归一化成前端可接受的形状：
    # 1. `parentRunId` 只有在上游真的给了非空字符串时才透传，缺省时绝不能发 `null`；
    # 2. `tools` / `context` / `forwardedProps` 即便为空也要显式给出，避免首帧 schema 校验失败；
    # 3. 这些字段只是 runtime 协议上下文，不是业务真相源，因此只做结构兜底，不在路由层扩展业务语义。
    normalized_input: dict[str, object] = {
        "threadId": thread_id,
        "runId": run_id,
        "state": request_payload.get("state", {}),
        "messages": request_payload.get("messages", []),
        "tools": request_payload.get("tools", []),
        "context": request_payload.get("context", []),
        "forwardedProps": request_payload.get("forwardedProps", {}),
    }
    event: dict[str, object] = {
        "type": "RUN_STARTED",
        "threadId": thread_id,
        "runId": run_id,
        "input": normalized_input,
        "timestamp": _timestamp_ms(),
    }
    if isinstance(parent_run_id, str) and parent_run_id:
        normalized_input["parentRunId"] = parent_run_id
        event["parentRunId"] = parent_run_id
    return event


def _build_run_finished_event(
    *,
    thread_id: str,
    run_id: str,
    result: Mapping[str, object],
) -> dict[str, object]:
    """构造 AG-UI 要求的 RUN_FINISHED 事件。"""

    return {
        "type": "RUN_FINISHED",
        "threadId": thread_id,
        "runId": run_id,
        "result": dict(result),
        "timestamp": _timestamp_ms(),
    }


def _build_run_error_event(*, message: str, code: str) -> dict[str, object]:
    """构造 AG-UI `RUN_ERROR` 事件，避免异常流静默变成不完整 200。"""

    return {
        "type": "RUN_ERROR",
        "message": message,
        "code": code,
        "timestamp": _timestamp_ms(),
    }


def _build_run_events(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    thread_id: str,
    run_id: str,
    message_id: str,
    client_platform: str,
    agent_id: str,
) -> Iterable[Mapping[str, object]]:
    """构造主聊天一次 run 的完整事件流，并按 provider delta 实时下发 SSE。

    中文注释：这里把路由层职责限制在“协议编排”上：
    1. 业务/安全决策仍在 application service；
    2. 路由只负责把 service 产出的文本增量转成 AG-UI 事件；
    3. `RUN_FINISHED` 只有在上游文本流结束后才发送，保证前端拿到完整 result metadata。
    这样既满足真流式输出，也不会把业务逻辑重新塞回 API handler。
    """

    def event_stream() -> Generator[Mapping[str, object], None, None]:
        yield _build_run_started_event(
            thread_id=thread_id,
            run_id=run_id,
            request_payload=request_payload,
        )
        yield {
            "type": "TEXT_MESSAGE_START",
            "messageId": message_id,
            "role": "assistant",
            "timestamp": _timestamp_ms(),
        }

        try:
            reply_stream = stream_copilot_chat_reply(
                auth_context=auth_context,
                request_payload=request_payload,
            )
            final_reply: CopilotChatReply | None = None
            while True:
                try:
                    text_delta = next(reply_stream)
                except StopIteration as stop:
                    final_reply = stop.value
                    break
                if not text_delta:
                    continue
                yield {
                    "type": "TEXT_MESSAGE_CONTENT",
                    "messageId": message_id,
                    "delta": text_delta,
                    "timestamp": _timestamp_ms(),
                }

            if final_reply is None:
                raise RuntimeError("copilot chat stream finished without a final reply payload")
        except Exception as exc:
            # 中文注释：SSE 一旦返回 200，后续异常不能再靠 HTTP status 表达。
            # 这里显式补齐 TEXT_MESSAGE_END + RUN_ERROR + RUN_FINISHED(error result)，
            # 让前端和回归测试都能区分“协议完整但业务失败”和“事件流半截中断”。
            yield {
                "type": "TEXT_MESSAGE_END",
                "messageId": message_id,
                "timestamp": _timestamp_ms(),
            }
            yield _build_run_error_event(
                message="copilot runtime failed",
                code="copilot_run_failed",
            )
            yield _build_run_finished_event(
                thread_id=thread_id,
                run_id=run_id,
                result={
                    "status": "error",
                    "task_state": "failed",
                    "reply_kind": "runtime_error",
                    "business_trustworthy": False,
                    "provider_error_code": "copilot_run_failed",
                    "error_message": str(exc),
                },
            )
            return

        yield {
            "type": "TEXT_MESSAGE_END",
            "messageId": message_id,
            "timestamp": _timestamp_ms(),
        }
        archive_main_chat_run(
            auth_context=auth_context,
            request_payload=request_payload,
            agent_id=agent_id,
            thread_id=thread_id,
            client_platform=client_platform,
            assistant_message_id=message_id,
            final_reply_text=final_reply.text,
            final_reply_result=final_reply.result,
        )
        yield from _build_tool_runtime_events(final_reply=final_reply, parent_message_id=message_id)
        yield _build_run_finished_event(
            thread_id=thread_id,
            run_id=run_id,
            result=final_reply.result,
        )

    return event_stream()


def _build_sse_response(events: Iterable[Mapping[str, object]]) -> StreamingResponse:
    """把事件序列编码成 `text/event-stream` 响应。"""

    def stream() -> Iterable[str]:
        # 中文注释：keep-alive 使用 SSE comment，不进入 `data:` 业务事件序列；
        # 这能满足代理/客户端保活，又不会破坏 CopilotKit 现有 data-only parser。
        yield SSE_KEEP_ALIVE_COMMENT
        for event in events:
            yield f"data: {json.dumps(_with_sse_compat_metadata(event), ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


def _timestamp_ms() -> int:
    """返回毫秒级时间戳，方便前端和日志侧调试事件顺序。"""

    return int(time() * 1000)


def _with_sse_compat_metadata(event: Mapping[str, object]) -> dict[str, object]:
    """给有效 AG-UI 事件追加兼容标签，不替换 JSON `type`。"""

    payload = dict(event)
    event_type = payload.get("type")
    if isinstance(event_type, str):
        compat_event = AG_UI_EVENT_TO_COMPAT_EVENT.get(event_type)
        if compat_event is not None:
            payload["keeya_sse_event"] = compat_event
    return payload


def _build_tool_runtime_events(
    *,
    final_reply: CopilotChatReply,
    parent_message_id: str,
) -> Iterable[Mapping[str, object]]:
    """把真实 provider tool 执行结果映射成 AG-UI tool lifecycle 事件。"""

    executed_tools = final_reply.result.get("executed_tools")
    if not isinstance(executed_tools, list):
        return ()
    events: list[dict[str, object]] = []
    for executed_tool in executed_tools:
        if not isinstance(executed_tool, Mapping):
            continue
        tool_name = executed_tool.get("tool_name")
        tool_call_id = executed_tool.get("tool_call_id")
        tool_result = executed_tool.get("result")
        if not isinstance(tool_name, str) or not tool_name.strip():
            continue
        normalized_tool_call_id = (
            tool_call_id
            if isinstance(tool_call_id, str) and tool_call_id.strip()
            else f"tool_{uuid4().hex}"
        )
        events.extend(
            [
                {
                    "type": "TOOL_CALL_START",
                    "toolCallId": normalized_tool_call_id,
                    "toolCallName": tool_name.strip(),
                    "parentMessageId": parent_message_id,
                    "timestamp": _timestamp_ms(),
                },
                {
                    "type": "TOOL_CALL_RESULT",
                    "messageId": f"tool_result_{uuid4().hex}",
                    "toolCallId": normalized_tool_call_id,
                    "content": json.dumps(
                        (
                            tool_result
                            if isinstance(tool_result, Mapping)
                            else {"result": tool_result}
                        ),
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                    "role": "tool",
                    "timestamp": _timestamp_ms(),
                },
            ]
        )
    return tuple(events)
