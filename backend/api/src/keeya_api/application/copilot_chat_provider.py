"""Main chat model provider for CopilotKit runtime."""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from time import perf_counter

import httpx

from keeya_api.application.copilot_chat_config import CopilotChatProviderConfig

ANTHROPIC_VERSION = "2023-06-01"
# 中文注释：主聊天本轮只允许 Anthropic Messages API 作为 Main Agent provider。
# `generic_chat_model` 仍可能用于 Verifier 的独立适配层，但不能在主聊天路径返回
# 非 `anthropic_messages` 元数据，否则会破坏 KEEYA_AGENT_* 收敛后的运行契约。
SUPPORTED_COPILOT_CHAT_PROVIDERS = {"anthropic_messages"}
MAIN_AGENT_PROVIDER_API_KEY_MISSING = "main_agent_provider_api_key_missing"
MAIN_AGENT_PROVIDER_UNSUPPORTED = "main_agent_provider_unsupported"
MAX_TOOL_LOOP_ROUNDS = 3
ToolExecutor = Callable[[str, Mapping[str, object]], Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class CopilotChatGeneratedReply:
    """Structured provider reply used by the runtime service layer."""

    text: str
    latency_ms: int | None
    token_in: int | None
    token_out: int | None
    response_id: str | None
    tool_executions: tuple[CopilotChatToolExecution, ...] = ()


@dataclass(frozen=True, slots=True)
class CopilotChatStreamMetadata:
    """Streaming provider metadata returned after the final delta has been consumed."""

    latency_ms: int | None
    token_in: int | None
    token_out: int | None
    response_id: str | None
    tool_executions: tuple[CopilotChatToolExecution, ...] = ()


@dataclass(frozen=True, slots=True)
class CopilotChatToolExecution:
    """Record a real local tool execution triggered by provider `tool_use`."""

    tool_call_id: str
    tool_name: str
    arguments: dict[str, object]
    result: dict[str, object]
    status: str

    def as_result_dict(self) -> dict[str, object]:
        return {
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "arguments": dict(self.arguments),
            "result": dict(self.result),
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class _AnthropicToolCall:
    tool_call_id: str
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True, slots=True)
class _AnthropicTurnResult:
    text_chunks: tuple[str, ...]
    tool_calls: tuple[_AnthropicToolCall, ...]
    assistant_content: tuple[dict[str, object], ...]
    latency_ms: int
    token_in: int | None
    token_out: int | None
    response_id: str | None


class CopilotChatProviderError(RuntimeError):
    """Raised when the external Main Chat provider request fails."""

    def __init__(self, code: str, detail: str) -> None:
        """Keep a stable error code so fallback replies can expose safe diagnostics."""

        super().__init__(detail)
        self.code = code
        self.detail = detail


class GenericChatCopilotProvider:
    """Anthropic Messages API adapter for Main Chat text generation."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        timeout_seconds: float,
        max_tokens: int,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
    ) -> None:
        """Persist minimal runtime dependencies for provider-backed replies."""

        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_tokens = max_tokens
        self._http_client_factory = http_client_factory or _default_http_client_factory

    def generate_reply(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Mapping[str, object]] | None = None,
        tool_executor: ToolExecutor | None = None,
    ) -> CopilotChatGeneratedReply:
        """Call the external chat model and normalize the assistant text response.

        中文注释：同步路径同样要支持真实 `tool_use -> 本地 dispatch -> tool_result`
        闭环，避免 build_copilot_chat_reply 与 SSE 流式路径出现两套不同能力面。
        """

        messages = _initial_messages(user_prompt)
        tool_schemas = list(tools or [])
        executed_tools: list[CopilotChatToolExecution] = []
        total_latency_ms = 0
        total_token_in: int | None = None
        total_token_out: int | None = None
        response_id: str | None = None

        for _ in range(MAX_TOOL_LOOP_ROUNDS):
            turn = self._post_message_turn(
                model=model,
                system_prompt=system_prompt,
                messages=messages,
                tools=tool_schemas,
            )
            total_latency_ms += turn.latency_ms
            total_token_in = _sum_optional_int(total_token_in, turn.token_in)
            total_token_out = _sum_optional_int(total_token_out, turn.token_out)
            response_id = turn.response_id or response_id
            if turn.tool_calls:
                if tool_executor is None:
                    raise CopilotChatProviderError(
                        "copilot_chat_tool_dispatch_unavailable",
                        "Provider requested a tool call but no tool executor was configured.",
                    )
                tool_executions, tool_result_blocks = _execute_tool_calls(
                    turn.tool_calls,
                    tool_executor=tool_executor,
                )
                executed_tools.extend(tool_executions)
                messages.extend(
                    [
                        {
                            "role": "assistant",
                            "content": [dict(block) for block in turn.assistant_content],
                        },
                        {
                            "role": "user",
                            "content": tool_result_blocks,
                        },
                    ]
                )
                continue

            reply_text = "".join(turn.text_chunks).strip()
            if not reply_text:
                raise CopilotChatProviderError(
                    "copilot_chat_provider_response_invalid",
                    "Copilot chat provider response had no text content.",
                )
            return CopilotChatGeneratedReply(
                text=reply_text,
                latency_ms=total_latency_ms,
                token_in=total_token_in,
                token_out=total_token_out,
                response_id=response_id,
                tool_executions=tuple(executed_tools),
            )

        raise CopilotChatProviderError(
            "copilot_chat_provider_tool_loop_exceeded",
            "Copilot chat provider exceeded the allowed tool loop rounds.",
        )

    def stream_reply(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        tools: Sequence[Mapping[str, object]] | None = None,
        tool_executor: ToolExecutor | None = None,
    ) -> Generator[str, None, CopilotChatStreamMetadata]:
        """Call the external chat model in streaming mode and yield text deltas incrementally.

        中文注释：这里把 Anthropic Messages API 的原生 SSE 事件流保持到 provider
        边界，再把其中的 `text_delta` 逐段抛给上层 runtime。这样路由层可以在拿到
        每个 token/chunk 时立即发出 `TEXT_MESSAGE_CONTENT`，而不是等整段文本生成完
        再一次性输出。这里仍然只解析最小稳定元数据：response id、input/output token
        和总耗时；业务可信度、fallback 语义和 memory 落盘继续交给 application 层决定。
        """

        messages = _initial_messages(user_prompt)
        tool_schemas = list(tools or [])
        executed_tools: list[CopilotChatToolExecution] = []
        total_latency_ms = 0
        total_token_in: int | None = None
        total_token_out: int | None = None
        response_id: str | None = None

        for _ in range(MAX_TOOL_LOOP_ROUNDS):
            turn_stream = self._stream_message_turn(
                model=model,
                system_prompt=system_prompt,
                messages=messages,
                tools=tool_schemas,
            )
            while True:
                try:
                    text_delta = next(turn_stream)
                except StopIteration as stop:
                    turn = stop.value
                    break
                if text_delta:
                    yield text_delta

            total_latency_ms += turn.latency_ms
            total_token_in = _sum_optional_int(total_token_in, turn.token_in)
            total_token_out = _sum_optional_int(total_token_out, turn.token_out)
            response_id = turn.response_id or response_id
            if turn.tool_calls:
                if tool_executor is None:
                    raise CopilotChatProviderError(
                        "copilot_chat_tool_dispatch_unavailable",
                        "Provider requested a tool call but no tool executor was configured.",
                    )
                tool_executions, tool_result_blocks = _execute_tool_calls(
                    turn.tool_calls,
                    tool_executor=tool_executor,
                )
                executed_tools.extend(tool_executions)
                messages.extend(
                    [
                        {
                            "role": "assistant",
                            "content": [dict(block) for block in turn.assistant_content],
                        },
                        {
                            "role": "user",
                            "content": tool_result_blocks,
                        },
                    ]
                )
                continue

            return CopilotChatStreamMetadata(
                latency_ms=total_latency_ms,
                token_in=total_token_in,
                token_out=total_token_out,
                response_id=response_id,
                tool_executions=tuple(executed_tools),
            )

        raise CopilotChatProviderError(
            "copilot_chat_provider_tool_loop_exceeded",
            "Copilot chat provider exceeded the allowed tool loop rounds.",
        )

    def _post_message_turn(
        self,
        *,
        model: str,
        system_prompt: str,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[Mapping[str, object]],
    ) -> _AnthropicTurnResult:
        """执行一次非流式 Anthropic turn，并解析 text/tool_use 结果。"""

        request_body = _build_request_body(
            model=model,
            max_tokens=self._max_tokens,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            stream=False,
        )
        started = perf_counter()
        url = f"{self._base_url}/v1/messages"
        headers = _request_headers(self._api_key)
        debug_call_id = _log_llm_request(
            call_site="main_agent.copilot_chat",
            provider="anthropic_messages",
            model=model,
            request={
                "method": "POST",
                "url": url,
                "headers": headers,
                "json": request_body,
            },
        )
        try:
            with self._http_client_factory(self._timeout_seconds) as client:
                response = client.post(
                    url,
                    headers=headers,
                    json=request_body,
                )
        except httpx.TimeoutException as exc:
            _log_llm_response(
                call_id=debug_call_id,
                call_site="main_agent.copilot_chat",
                provider="anthropic_messages",
                model=model,
                response={
                    "error_type": type(exc).__name__,
                    "error_code": "copilot_chat_provider_timeout",
                },
            )
            raise CopilotChatProviderError(
                "copilot_chat_provider_timeout",
                "Copilot chat provider request timed out.",
            ) from exc
        except httpx.HTTPError as exc:
            _log_llm_response(
                call_id=debug_call_id,
                call_site="main_agent.copilot_chat",
                provider="anthropic_messages",
                model=model,
                response={
                    "error_type": type(exc).__name__,
                    "error_code": "copilot_chat_provider_network_error",
                },
            )
            raise CopilotChatProviderError(
                "copilot_chat_provider_network_error",
                "Copilot chat provider network request failed.",
            ) from exc

        latency_ms = max(0, int((perf_counter() - started) * 1000))
        if response.status_code >= 400:
            _log_llm_response(
                call_id=debug_call_id,
                call_site="main_agent.copilot_chat",
                provider="anthropic_messages",
                model=model,
                response={
                    "status_code": response.status_code,
                    "text": response.text,
                    "latency_ms": latency_ms,
                },
            )
            raise CopilotChatProviderError(
                _http_error_code(response.status_code),
                f"Copilot chat provider returned HTTP {response.status_code}.",
            )

        try:
            payload = response.json()
        except ValueError as exc:
            _log_llm_response(
                call_id=debug_call_id,
                call_site="main_agent.copilot_chat",
                provider="anthropic_messages",
                model=model,
                response={
                    "status_code": response.status_code,
                    "text": response.text,
                    "latency_ms": latency_ms,
                },
            )
            raise CopilotChatProviderError(
                "copilot_chat_provider_response_invalid",
                "Copilot chat provider response was not valid JSON.",
            ) from exc
        _log_llm_response(
            call_id=debug_call_id,
            call_site="main_agent.copilot_chat",
            provider="anthropic_messages",
            model=model,
            response={
                "status_code": response.status_code,
                "json": payload,
                "latency_ms": latency_ms,
            },
        )
        return _parse_non_stream_turn(payload, latency_ms=latency_ms)

    def _stream_message_turn(
        self,
        *,
        model: str,
        system_prompt: str,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[Mapping[str, object]],
    ) -> Generator[str, None, _AnthropicTurnResult]:
        """执行一次流式 Anthropic turn，并同时收集 text/tool_use 内容块。"""

        request_body = _build_request_body(
            model=model,
            max_tokens=self._max_tokens,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            stream=True,
        )
        started = perf_counter()
        url = f"{self._base_url}/v1/messages"
        headers = _request_headers(self._api_key)
        debug_call_id = _log_llm_request(
            call_site="main_agent.copilot_chat",
            provider="anthropic_messages",
            model=model,
            request={
                "method": "POST",
                "url": url,
                "headers": headers,
                "json": request_body,
            },
        )
        response_status_code: int | None = None
        response_id: str | None = None
        token_in: int | None = None
        token_out: int | None = None
        content_slots: dict[int, dict[str, object]] = {}

        try:
            with self._http_client_factory(self._timeout_seconds) as client:
                with client.stream(
                    "POST",
                    url,
                    headers=headers,
                    json=request_body,
                ) as response:
                    response_status_code = response.status_code
                    if response.status_code >= 400:
                        _log_llm_response(
                            call_id=debug_call_id,
                            call_site="main_agent.copilot_chat",
                            provider="anthropic_messages",
                            model=model,
                            response={
                                "status_code": response.status_code,
                                "latency_ms": max(0, int((perf_counter() - started) * 1000)),
                            },
                        )
                        raise CopilotChatProviderError(
                            _http_error_code(response.status_code),
                            f"Copilot chat provider returned HTTP {response.status_code}.",
                        )

                    for payload in _iter_anthropic_sse_payloads(response):
                        if not isinstance(payload, Mapping):
                            _log_llm_response(
                                call_id=debug_call_id,
                                call_site="main_agent.copilot_chat",
                                provider="anthropic_messages",
                                model=model,
                                response={
                                    "status_code": response.status_code,
                                    "invalid_payload": payload,
                                    "latency_ms": max(0, int((perf_counter() - started) * 1000)),
                                },
                            )
                            raise CopilotChatProviderError(
                                "copilot_chat_provider_response_invalid",
                                "Copilot chat provider stream event was not a JSON object.",
                            )
                        event_type = _optional_text(payload.get("type"))
                        if event_type == "message_start":
                            message = payload.get("message")
                            if isinstance(message, Mapping):
                                response_id = _optional_text(message.get("id")) or response_id
                                token_in = _usage_int(message, "input_tokens") or token_in
                            continue
                        if event_type == "content_block_start":
                            index = _content_block_index(payload)
                            content_block = payload.get("content_block")
                            if index is None or not isinstance(content_block, Mapping):
                                continue
                            block_type = _optional_text(content_block.get("type"))
                            if block_type == "text":
                                content_slots[index] = {
                                    "type": "text",
                                    "text_parts": [],
                                }
                            elif block_type == "tool_use":
                                tool_call_id = _optional_text(content_block.get("id"))
                                tool_name = _optional_text(content_block.get("name"))
                                if tool_call_id is None or tool_name is None:
                                    raise CopilotChatProviderError(
                                        "copilot_chat_provider_response_invalid",
                                        "Copilot chat provider returned an invalid tool_use block.",
                                    )
                                content_slots[index] = {
                                    "type": "tool_use",
                                    "tool_call_id": tool_call_id,
                                    "name": tool_name,
                                    "input_json_parts": [],
                                    "input": (
                                        dict(content_block.get("input"))
                                        if isinstance(content_block.get("input"), Mapping)
                                        else {}
                                    ),
                                }
                            continue
                        if event_type == "content_block_delta":
                            delta = payload.get("delta")
                            index = _content_block_index(payload)
                            if not isinstance(delta, Mapping) or index is None:
                                continue
                            slot = content_slots.get(index)
                            if slot is None:
                                continue
                            delta_type = _optional_text(delta.get("type"))
                            if delta_type == "text_delta" and slot.get("type") == "text":
                                text_delta = delta.get("text")
                                if isinstance(text_delta, str) and text_delta:
                                    text_parts = slot.setdefault("text_parts", [])
                                    assert isinstance(text_parts, list)
                                    text_parts.append(text_delta)
                                    yield text_delta
                            elif (
                                delta_type == "input_json_delta"
                                and slot.get("type") == "tool_use"
                            ):
                                partial_json = delta.get("partial_json")
                                if isinstance(partial_json, str):
                                    input_parts = slot.setdefault("input_json_parts", [])
                                    assert isinstance(input_parts, list)
                                    input_parts.append(partial_json)
                            continue
                        if event_type == "message_delta":
                            token_out = _usage_int(payload, "output_tokens") or token_out
                            continue
                        if event_type == "error":
                            _log_llm_response(
                                call_id=debug_call_id,
                                call_site="main_agent.copilot_chat",
                                provider="anthropic_messages",
                                model=model,
                                response={
                                    "status_code": response.status_code,
                                    "error": payload,
                                    "latency_ms": max(0, int((perf_counter() - started) * 1000)),
                                },
                            )
                            raise CopilotChatProviderError(
                                "copilot_chat_provider_stream_error",
                                _extract_stream_error_message(payload),
                            )
        except CopilotChatProviderError:
            raise
        except httpx.TimeoutException as exc:
            _log_llm_response(
                call_id=debug_call_id,
                call_site="main_agent.copilot_chat",
                provider="anthropic_messages",
                model=model,
                response={
                    "error_type": type(exc).__name__,
                    "error_code": "copilot_chat_provider_timeout",
                    "latency_ms": max(0, int((perf_counter() - started) * 1000)),
                },
            )
            raise CopilotChatProviderError(
                "copilot_chat_provider_timeout",
                "Copilot chat provider request timed out.",
            ) from exc
        except httpx.HTTPError as exc:
            _log_llm_response(
                call_id=debug_call_id,
                call_site="main_agent.copilot_chat",
                provider="anthropic_messages",
                model=model,
                response={
                    "error_type": type(exc).__name__,
                    "error_code": "copilot_chat_provider_network_error",
                    "latency_ms": max(0, int((perf_counter() - started) * 1000)),
                },
            )
            raise CopilotChatProviderError(
                "copilot_chat_provider_network_error",
                "Copilot chat provider network request failed.",
            ) from exc

        latency_ms = max(0, int((perf_counter() - started) * 1000))
        turn = _build_stream_turn_result(
            content_slots=content_slots,
            latency_ms=latency_ms,
            token_in=token_in,
            token_out=token_out,
            response_id=response_id,
        )
        _log_llm_response(
            call_id=debug_call_id,
            call_site="main_agent.copilot_chat",
            provider="anthropic_messages",
            model=model,
            response={
                "status_code": response_status_code,
                "text": "".join(turn.text_chunks),
                "tool_calls": [tool_call.name for tool_call in turn.tool_calls],
                "response_id": response_id,
                "token_in": token_in,
                "token_out": token_out,
                "latency_ms": latency_ms,
            },
        )
        return turn


def build_copilot_chat_provider_from_config(
    config: CopilotChatProviderConfig,
) -> GenericChatCopilotProvider | None:
    """Build an enabled provider, or return `None` when runtime networking is disabled."""

    # 中文注释：这里的“可构建”只由 Main Agent 派生配置决定。上游已经停止读取
    # Copilot 专用 provider/model/key/base_url，因此本函数不能再把旧 enabled
    # 开关当作网络门禁；缺 key 或 provider 不支持时返回 None，并由 service 层把
    # 明确原因暴露成稳定 provider_error_code，避免误把配置问题解释成业务结果。
    if get_copilot_chat_provider_config_error(config) is not None:
        return None
    api_key = config.api_key
    if api_key is None:
        return None
    return GenericChatCopilotProvider(
        api_key=api_key,
        base_url=config.base_url,
        timeout_seconds=config.timeout_seconds,
        max_tokens=config.max_tokens,
    )


def get_copilot_chat_provider_config_error(config: CopilotChatProviderConfig) -> str | None:
    """Return the safe fallback code for unusable Main Agent provider config.

    中文注释：普通聊天 provider 的配置错误属于运行时诊断，不是财务业务失败。
    这里按可恢复配置问题收敛成两个稳定码：缺少/占位 key 与不支持的 provider。
    下游 fallback 会继续返回本地 orchestrator 文本，并保持 business_trustworthy=False。
    """

    if config.api_key is None:
        return MAIN_AGENT_PROVIDER_API_KEY_MISSING
    if config.provider_name not in SUPPORTED_COPILOT_CHAT_PROVIDERS:
        return MAIN_AGENT_PROVIDER_UNSUPPORTED
    return None


def _default_http_client_factory(timeout_seconds: float) -> httpx.Client:
    return httpx.Client(timeout=timeout_seconds)


def _log_llm_request(**kwargs: object) -> str | None:
    """延迟加载 LLM 调试日志，避免 provider 与 skills 注册表循环导入。"""

    from keeya_skills.llm_debug_logging import log_llm_request
    return log_llm_request(**kwargs)


def _log_llm_response(**kwargs: object) -> None:
    """延迟加载 LLM 调试日志，保持 provider 模块可被语言兜底独立导入。"""

    from keeya_skills.llm_debug_logging import log_llm_response
    log_llm_response(**kwargs)


def _extract_text_content(response_payload: object) -> str:
    """Read the first non-empty text block from the provider payload."""

    if not isinstance(response_payload, Mapping):
        raise CopilotChatProviderError(
            "copilot_chat_provider_response_invalid",
            "Copilot chat provider response was not a JSON object.",
        )
    content = response_payload.get("content")
    if not isinstance(content, list):
        raise CopilotChatProviderError(
            "copilot_chat_provider_response_invalid",
            "Copilot chat provider response content was missing.",
        )
    for block in content:
        if isinstance(block, Mapping) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()
    raise CopilotChatProviderError(
        "copilot_chat_provider_response_invalid",
        "Copilot chat provider response had no text content.",
    )


def _iter_anthropic_sse_payloads(response: httpx.Response) -> Generator[object, None, None]:
    """Parse Anthropic SSE frames into JSON payload objects.

    中文注释：Anthropic 的流式接口返回标准 SSE 文本帧，而不是一次性的 JSON body。
    这里显式按空行切帧、拼接多行 `data:` 内容，并忽略 `event:` / `:` keepalive` 等
    非数据行，避免上层 runtime 自己重复实现协议细节。任何无法解码成 JSON 的 payload
    都视为 provider 响应损坏，交给 application 层走安全降级，而不是把脏数据继续透传。
    """

    data_lines: list[str] = []
    for raw_line in response.iter_lines():
        line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line
        if line == "":
            if data_lines:
                yield _load_stream_payload("\n".join(data_lines))
                data_lines = []
            continue
        if line.startswith(":") or line.startswith("event:"):
            continue
        if line.startswith("data:"):
            data_lines.append(line.removeprefix("data:").lstrip())

    if data_lines:
        yield _load_stream_payload("\n".join(data_lines))


def _load_stream_payload(raw_payload: str) -> object:
    try:
        return json.loads(raw_payload)
    except ValueError as exc:
        raise CopilotChatProviderError(
            "copilot_chat_provider_response_invalid",
            "Copilot chat provider stream payload was not valid JSON.",
        ) from exc


def _extract_stream_error_message(payload: Mapping[str, object]) -> str:
    error_payload = payload.get("error")
    if isinstance(error_payload, Mapping):
        error_message = error_payload.get("message")
        if isinstance(error_message, str) and error_message.strip():
            return error_message.strip()
    return "Copilot chat provider stream returned an error event."


def _usage_int(response_payload: object, key: str) -> int | None:
    if not isinstance(response_payload, Mapping):
        return None
    usage = response_payload.get("usage")
    if not isinstance(usage, Mapping):
        return None
    value = usage.get(key)
    return value if isinstance(value, int) else None


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _http_error_code(status_code: int) -> str:
    if status_code in {401, 403}:
        return "copilot_chat_provider_auth_error"
    if status_code == 429:
        return "copilot_chat_provider_http_429"
    if status_code in {502, 504}:
        return f"copilot_chat_provider_http_{status_code}"
    return f"copilot_chat_provider_http_{status_code}"


def _initial_messages(user_prompt: str) -> list[dict[str, object]]:
    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": user_prompt,
                }
            ],
        }
    ]


def _build_request_body(
    *,
    model: str,
    max_tokens: int,
    system_prompt: str,
    messages: Sequence[Mapping[str, object]],
    tools: Sequence[Mapping[str, object]],
    stream: bool,
) -> dict[str, object]:
    request_body: dict[str, object] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "tools": [dict(tool_schema) for tool_schema in tools],
        "messages": [dict(message) for message in messages],
    }
    if stream:
        request_body["stream"] = True
    return request_body


def _request_headers(api_key: str) -> dict[str, str]:
    return {
        "content-type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": ANTHROPIC_VERSION,
    }


def _parse_non_stream_turn(
    response_payload: object,
    *,
    latency_ms: int,
) -> _AnthropicTurnResult:
    if not isinstance(response_payload, Mapping):
        raise CopilotChatProviderError(
            "copilot_chat_provider_response_invalid",
            "Copilot chat provider response was not a JSON object.",
        )
    content = response_payload.get("content")
    if not isinstance(content, list):
        raise CopilotChatProviderError(
            "copilot_chat_provider_response_invalid",
            "Copilot chat provider response content was missing.",
        )
    text_chunks: list[str] = []
    tool_calls: list[_AnthropicToolCall] = []
    assistant_content: list[dict[str, object]] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        block_type = _optional_text(block.get("type"))
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str):
                text_chunks.append(text)
                assistant_content.append({"type": "text", "text": text})
            continue
        if block_type == "tool_use":
            tool_call_id = _optional_text(block.get("id"))
            tool_name = _optional_text(block.get("name"))
            tool_input = block.get("input")
            if tool_call_id is None or tool_name is None or not isinstance(tool_input, Mapping):
                raise CopilotChatProviderError(
                    "copilot_chat_provider_response_invalid",
                    "Copilot chat provider returned an invalid tool_use block.",
                )
            arguments = dict(tool_input)
            tool_calls.append(
                _AnthropicToolCall(
                    tool_call_id=tool_call_id,
                    name=tool_name,
                    arguments=arguments,
                )
            )
            assistant_content.append(
                {
                    "type": "tool_use",
                    "id": tool_call_id,
                    "name": tool_name,
                    "input": arguments,
                }
            )
    return _AnthropicTurnResult(
        text_chunks=tuple(text_chunks),
        tool_calls=tuple(tool_calls),
        assistant_content=tuple(assistant_content),
        latency_ms=latency_ms,
        token_in=_usage_int(response_payload, "input_tokens"),
        token_out=_usage_int(response_payload, "output_tokens"),
        response_id=_optional_text(response_payload.get("id")),
    )


def _build_stream_turn_result(
    *,
    content_slots: Mapping[int, Mapping[str, object]],
    latency_ms: int,
    token_in: int | None,
    token_out: int | None,
    response_id: str | None,
) -> _AnthropicTurnResult:
    text_chunks: list[str] = []
    tool_calls: list[_AnthropicToolCall] = []
    assistant_content: list[dict[str, object]] = []
    for _, slot in sorted(content_slots.items()):
        slot_type = _optional_text(slot.get("type"))
        if slot_type == "text":
            raw_text_parts = slot.get("text_parts")
            if isinstance(raw_text_parts, list):
                text = "".join(str(part) for part in raw_text_parts)
                text_chunks.append(text)
                assistant_content.append({"type": "text", "text": text})
            continue
        if slot_type == "tool_use":
            tool_call_id = _optional_text(slot.get("tool_call_id"))
            tool_name = _optional_text(slot.get("name"))
            arguments = dict(slot.get("input")) if isinstance(slot.get("input"), Mapping) else {}
            raw_input_parts = slot.get("input_json_parts")
            if isinstance(raw_input_parts, list) and raw_input_parts:
                try:
                    parsed_input = json.loads("".join(str(part) for part in raw_input_parts))
                except ValueError as exc:
                    raise CopilotChatProviderError(
                        "copilot_chat_provider_response_invalid",
                        "Copilot chat provider stream tool input was not valid JSON.",
                    ) from exc
                if not isinstance(parsed_input, Mapping):
                    raise CopilotChatProviderError(
                        "copilot_chat_provider_response_invalid",
                        "Copilot chat provider stream tool input was not a JSON object.",
                    )
                arguments = dict(parsed_input)
            if tool_call_id is None or tool_name is None:
                raise CopilotChatProviderError(
                    "copilot_chat_provider_response_invalid",
                    "Copilot chat provider returned an invalid tool_use block.",
                )
            tool_calls.append(
                _AnthropicToolCall(
                    tool_call_id=tool_call_id,
                    name=tool_name,
                    arguments=arguments,
                )
            )
            assistant_content.append(
                {
                    "type": "tool_use",
                    "id": tool_call_id,
                    "name": tool_name,
                    "input": arguments,
                }
            )
    return _AnthropicTurnResult(
        text_chunks=tuple(text_chunks),
        tool_calls=tuple(tool_calls),
        assistant_content=tuple(assistant_content),
        latency_ms=latency_ms,
        token_in=token_in,
        token_out=token_out,
        response_id=response_id,
    )


def _execute_tool_calls(
    tool_calls: Sequence[_AnthropicToolCall],
    *,
    tool_executor: ToolExecutor,
) -> tuple[list[CopilotChatToolExecution], list[dict[str, object]]]:
    tool_executions: list[CopilotChatToolExecution] = []
    tool_result_blocks: list[dict[str, object]] = []
    for tool_call in tool_calls:
        try:
            result = dict(tool_executor(tool_call.name, tool_call.arguments))
            status = _optional_text(result.get("status")) or "ok"
        except Exception as exc:  # noqa: BLE001
            result = {
                "status": "error",
                "error_code": "copilot_chat_tool_execution_failed",
                "message": str(exc),
            }
            status = "error"
        tool_executions.append(
            CopilotChatToolExecution(
                tool_call_id=tool_call.tool_call_id,
                tool_name=tool_call.name,
                arguments=dict(tool_call.arguments),
                result=result,
                status=status,
            )
        )
        tool_result_blocks.append(
            {
                "type": "tool_result",
                "tool_use_id": tool_call.tool_call_id,
                "content": json.dumps(result, ensure_ascii=False, sort_keys=True),
            }
        )
    return tool_executions, tool_result_blocks


def _content_block_index(payload: Mapping[str, object]) -> int | None:
    index = payload.get("index")
    return index if isinstance(index, int) else None


def _sum_optional_int(total: int | None, value: int | None) -> int | None:
    if total is None and value is None:
        return None
    return int(total or 0) + int(value or 0)
