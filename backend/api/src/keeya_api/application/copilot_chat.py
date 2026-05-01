"""CopilotKit 主聊天回复服务。

这个模块只负责把 CopilotKit runtime 的输入消息收敛成安全、可解释的
文本回复，目标是先补齐“前端发送 -> 后端响应 -> 聊天面板可展示”的最小闭环。
它不会把自由聊天文本当作财务真相，也不会在这里偷偷重写正式业务流程；真正的
财务结果仍应由 reporting / analysis / OCR 等既有应用服务生成并校验。
"""

from __future__ import annotations

from collections.abc import Generator, Mapping

from keeya_api.application.copilot_chat_config import (
    load_copilot_chat_provider_config,
)
from keeya_api.application.copilot_chat_provider import (
    CopilotChatProviderError,
    build_copilot_chat_provider_from_config,
    get_copilot_chat_provider_config_error,
)
from keeya_api.application.copilot_chat_runtime import (
    CopilotChatReply,
    build_fallback_reply,
    build_partial_provider_error_reply,
    build_provider_success_reply,
    build_system_prompt,
    build_user_prompt,
    provider_runtime_for_request,
    tool_names,
    try_generate_provider_reply,
)
from keeya_api.application.copilot_chat_tools import build_main_chat_tool_executor
from keeya_api.application.copilot_orchestrator import run_copilot_orchestrator
from keeya_api.application.prompt_dispatch import (
    extract_latest_user_message,
)
from keeya_api.memory.short_term_runtime import (
    build_chat_prompt_memory_payload,
    finalize_chat_memory_context,
    prepare_chat_memory_context,
)
from keeya_contracts.auth import AuthContext


def build_copilot_chat_reply(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> CopilotChatReply:
    """根据当前鉴权上下文和 CopilotKit 请求体生成安全回复。"""

    user_message = extract_latest_user_message(request_payload)
    memory_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload=request_payload,
        user_message=user_message,
    )
    # 业务类意图必须先走本地 orchestrator 与既有 application service，
    # 不能因为 provider 开关开启就把报表、OCR、NL2SQL 等动作交给自由模型生成。
    # 只有普通解释型聊天才继续尝试外部 provider，保留现有模型回复能力。
    orchestrator_reply = run_copilot_orchestrator(
        auth_context=auth_context,
        request_payload=request_payload,
    )
    if orchestrator_reply.result.get("reply_kind") != "plain_text":
        finalize_chat_memory_context(
            memory_preparation,
            assistant_reply=orchestrator_reply.text,
        )
        return CopilotChatReply(
            text=orchestrator_reply.text,
            result=orchestrator_reply.result,
        )
    provider_config = load_copilot_chat_provider_config()
    provider_runtime = provider_runtime_for_request(auth_context, request_payload)
    provider_tools = provider_runtime.tools.schemas
    provider_reply = try_generate_provider_reply(
        auth_context=auth_context,
        provider_config=provider_config,
        request_payload=request_payload,
        user_message=user_message,
        fallback_reply_text=orchestrator_reply.text,
        memory_prompt_payload=build_chat_prompt_memory_payload(memory_preparation),
        provider_tools=provider_tools,
        prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
    )
    if provider_reply is not None:
        provider_reply = _merge_orchestrator_plain_text_evidence(
            provider_reply,
            orchestrator_reply.result,
        )
        finalize_chat_memory_context(memory_preparation, assistant_reply=provider_reply.text)
        return provider_reply

    fallback_reply = build_fallback_reply(
        auth_context=auth_context,
        provider_config=provider_config,
        reply_text=orchestrator_reply.text,
        provider_error_code=None,
        tools_injected=tool_names(provider_tools),
        prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
    )
    fallback_reply = _merge_orchestrator_plain_text_evidence(
        fallback_reply,
        orchestrator_reply.result,
    )
    finalize_chat_memory_context(memory_preparation, assistant_reply=fallback_reply.text)
    return fallback_reply


def stream_copilot_chat_reply(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> Generator[str, None, CopilotChatReply]:
    """Generate main-chat reply text as an incremental stream when provider supports it.

    中文注释：主聊天 runtime 现在需要“边生成边返回”给 CopilotKit，而不是先把整段
    文本算完再发 SSE。这里保留原有业务边界：
    1. 本地 orchestrator 命中的业务回复仍然只产出一段完整文本，不伪装成 provider 流；
    2. 只有普通解释型聊天才进入外部模型 provider 的真流式；
    3. memory 仍然只在最终文本确定后落盘，避免把半成品回复写进 working set。
    """

    user_message = extract_latest_user_message(request_payload)
    memory_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload=request_payload,
        user_message=user_message,
    )
    orchestrator_reply = run_copilot_orchestrator(
        auth_context=auth_context,
        request_payload=request_payload,
    )
    if orchestrator_reply.result.get("reply_kind") != "plain_text":
        finalize_chat_memory_context(
            memory_preparation,
            assistant_reply=orchestrator_reply.text,
        )
        yield orchestrator_reply.text
        return CopilotChatReply(
            text=orchestrator_reply.text,
            result=orchestrator_reply.result,
        )

    provider_config = load_copilot_chat_provider_config()
    provider_runtime = provider_runtime_for_request(auth_context, request_payload)
    provider_tools = provider_runtime.tools.schemas
    provider = build_copilot_chat_provider_from_config(provider_config)
    if provider is None:
        config_error_code = get_copilot_chat_provider_config_error(provider_config)
        fallback_reply = build_fallback_reply(
            auth_context=auth_context,
            provider_config=provider_config,
            reply_text=orchestrator_reply.text,
            provider_error_code=config_error_code,
            tools_injected=tool_names(provider_tools),
            prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
        )
        fallback_reply = _merge_orchestrator_plain_text_evidence(
            fallback_reply,
            orchestrator_reply.result,
        )
        finalize_chat_memory_context(memory_preparation, assistant_reply=fallback_reply.text)
        yield fallback_reply.text
        return fallback_reply

    streamed_text_parts: list[str] = []
    try:
        provider_stream = provider.stream_reply(
            model=provider_config.model,
            system_prompt=build_system_prompt(auth_context),
            user_prompt=build_user_prompt(
                auth_context=auth_context,
                request_payload=request_payload,
                user_message=user_message,
                memory_prompt_payload=build_chat_prompt_memory_payload(memory_preparation),
                prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
            ),
            tools=provider_tools,
            tool_executor=build_main_chat_tool_executor(
                auth_context=auth_context,
                request_payload=request_payload,
            ),
        )
        while True:
            try:
                text_delta = next(provider_stream)
            except StopIteration as stop:
                provider_metadata = stop.value
                break
            if not text_delta:
                continue
            streamed_text_parts.append(text_delta)
            yield text_delta
    except CopilotChatProviderError as exc:
        if streamed_text_parts:
            partial_reply = build_partial_provider_error_reply(
                auth_context=auth_context,
                provider_config=provider_config,
                partial_text="".join(streamed_text_parts),
                provider_error_code=exc.code,
                tools_injected=tool_names(provider_tools),
                prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
            )
            partial_reply = _merge_orchestrator_plain_text_evidence(
                partial_reply,
                orchestrator_reply.result,
            )
            finalize_chat_memory_context(memory_preparation, assistant_reply=partial_reply.text)
            return partial_reply

        fallback_reply = build_fallback_reply(
            auth_context=auth_context,
            provider_config=provider_config,
            reply_text=orchestrator_reply.text,
            provider_error_code=exc.code,
            tools_injected=tool_names(provider_tools),
            prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
        )
        fallback_reply = _merge_orchestrator_plain_text_evidence(
            fallback_reply,
            orchestrator_reply.result,
        )
        finalize_chat_memory_context(memory_preparation, assistant_reply=fallback_reply.text)
        yield fallback_reply.text
        return fallback_reply

    reply_text = "".join(streamed_text_parts)
    if not reply_text.strip():
        fallback_reply = build_fallback_reply(
            auth_context=auth_context,
            provider_config=provider_config,
            reply_text=orchestrator_reply.text,
            provider_error_code="copilot_chat_provider_response_invalid",
            tools_injected=tool_names(provider_tools),
            prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
        )
        fallback_reply = _merge_orchestrator_plain_text_evidence(
            fallback_reply,
            orchestrator_reply.result,
        )
        finalize_chat_memory_context(memory_preparation, assistant_reply=fallback_reply.text)
        yield fallback_reply.text
        return fallback_reply

    provider_reply = build_provider_success_reply(
        auth_context=auth_context,
        provider_config=provider_config,
        reply_text=reply_text,
        provider_error_code=None,
        provider_metadata=provider_metadata,
        tools_injected=tool_names(provider_tools),
        prompt_selection_evidence=provider_runtime.prompt_selection_evidence,
    )
    provider_reply = _merge_orchestrator_plain_text_evidence(
        provider_reply,
        orchestrator_reply.result,
    )
    finalize_chat_memory_context(memory_preparation, assistant_reply=provider_reply.text)
    return provider_reply


def _merge_orchestrator_plain_text_evidence(
    reply: CopilotChatReply,
    orchestrator_result: Mapping[str, object],
) -> CopilotChatReply:
    # AI 编辑注释：解释类问题会继续走 provider/plain_text 路径；provider fallback 会重建
    # result。这里把前置 router 的 evidence 合并回来，便于排查“为什么没有创建审批/OCR”。
    route_evidence = orchestrator_result.get("intent_route_evidence")
    if not isinstance(route_evidence, Mapping):
        return reply
    result = dict(reply.result)
    result["intent_route_evidence"] = dict(route_evidence)
    prompt_selection = result.get("prompt_selection_evidence")
    if isinstance(prompt_selection, Mapping):
        prompt_selection_result = dict(prompt_selection)
        prompt_selection_result["intent_route_evidence"] = dict(route_evidence)
        result["prompt_selection_evidence"] = prompt_selection_result
    return CopilotChatReply(text=reply.text, result=result)
