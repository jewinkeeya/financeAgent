from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from keeya_api.application.copilot_chat_config import CopilotChatProviderConfig
from keeya_api.application.copilot_chat_provider import (
    CopilotChatProviderError,
    CopilotChatStreamMetadata,
    build_copilot_chat_provider_from_config,
    get_copilot_chat_provider_config_error,
)
from keeya_api.application.copilot_chat_tools import build_main_chat_tool_executor
from keeya_api.application.prompt_dispatch import (
    MainChatDispatchContext,
    build_main_chat_dispatch_context,
    normalize_message_content,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

MAX_MESSAGE_SNIPPET_LENGTH = 80
MAX_PROMPT_HISTORY_MIN_MESSAGES = 6
MAX_PROMPT_HISTORY_MAX_MESSAGES = 12
MAX_PROMPT_HISTORY_CHAR_BUDGET = 3200
MAX_PROMPT_HISTORY_MESSAGE_LENGTH = 280
MAX_PROMPT_HISTORY_SUMMARY_MESSAGES = 4
MAX_PROMPT_HISTORY_SUMMARY_MESSAGE_LENGTH = 160
MAX_PROMPT_CONTEXT_DEPTH = 4
MAX_PROMPT_CONTEXT_ITEMS = 12
MAX_PROMPT_CONTEXT_STRING_LENGTH = 240
SUMMARY_ONLY_PROMPT_CONTEXT_STRING_LENGTH = 160

_EMAIL_RE = re.compile(r"[\w.\-+]+@[\w.\-]+\.[A-Za-z]{2,}")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_URL_RE = re.compile(r"https?://[^\s)]+")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)")
_LONG_NUMBER_RE = re.compile(r"\b\d{6,}\b")
_STRICT_MASK_NUMBER_RE = re.compile(r"\b\d{4,}\b")
_FILE_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:[^/\s]+/){1,}[^/\s]+")
_DETAIL_COLLECTION_KEYS = frozenset(
    {
        "transactions",
        "transaction_rows",
        "rows",
        "records",
        "entries",
        "line_items",
        "invoice_lines",
        "statement_lines",
        "ocr_text",
        "full_text",
        "raw_payload",
        "raw_fields",
        "detail_rows",
    }
)
_SENSITIVE_KEY_FRAGMENTS = frozenset(
    {
        "token",
        "secret",
        "password",
        "cookie",
        "authorization",
        "download_url",
        "signed_url",
        "storage_path",
        "object_key",
        "bucket",
        "link",
        "url",
        "uri",
        "path",
        "email",
        "phone",
        "iban",
        "siren",
        "siret",
        "tax",
        "account_number",
    }
)


@dataclass(frozen=True, slots=True)
class CopilotChatReply:
    """CopilotKit runtime 返回给路由层的标准回复载荷。"""

    text: str
    result: dict[str, object]


@dataclass(frozen=True, slots=True)
class PromptConversationContext:
    """provider prompt 使用的会话上下文快照。

    中文注释：
    1. `recent_window` 保留最近的原始 user/assistant 文本，优先服务短跟进解析；
    2. `older_summary` 只在历史超出 prompt 预算时生成，避免 Main Chat 再次退回“固定 6 条”
       的硬截断模式；
    3. 两者都只是自由聊天解释上下文，不是正式业务真相，不能替代数据库、Tool 和
       短期记忆 working set。
    """

    recent_window: tuple[dict[str, str], ...]
    older_summary: dict[str, object] | None = None


def provider_tools_for_request(
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> list[dict[str, object]]:
    # 中文注释：provider tool 注入只读取结构化 CopilotKit payload 中的
    # module_hint；缺失时归为 general，确保普通聊天默认空工具集。
    return provider_runtime_for_request(auth_context, request_payload).tools.schemas


def provider_runtime_for_request(
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
) -> MainChatDispatchContext:
    return build_main_chat_dispatch_context(
        auth_context=auth_context,
        request_payload=request_payload,
    )


def tool_names(tools: Sequence[Mapping[str, object]]) -> list[str]:
    return [str(tool["name"]) for tool in tools]


def try_generate_provider_reply(
    *,
    auth_context: AuthContext,
    provider_config: CopilotChatProviderConfig,
    request_payload: Mapping[str, object],
    user_message: str,
    fallback_reply_text: str,
    memory_prompt_payload: Mapping[str, object] | None,
    provider_tools: Sequence[Mapping[str, object]],
    prompt_selection_evidence: Mapping[str, object],
) -> CopilotChatReply | None:
    """Attempt an external model reply and fall back cleanly on any runtime issue."""

    provider = build_copilot_chat_provider_from_config(provider_config)
    if provider is None:
        config_error_code = get_copilot_chat_provider_config_error(provider_config)
        if config_error_code is None:
            return None
        return build_fallback_reply(
            auth_context=auth_context,
            provider_config=provider_config,
            reply_text=fallback_reply_text,
            provider_error_code=config_error_code,
            tools_injected=tool_names(provider_tools),
            prompt_selection_evidence=prompt_selection_evidence,
        )
    try:
        generated_reply = provider.generate_reply(
            model=provider_config.model,
            system_prompt=build_system_prompt(auth_context),
            user_prompt=build_user_prompt(
                auth_context=auth_context,
                request_payload=request_payload,
                user_message=user_message,
                memory_prompt_payload=memory_prompt_payload,
                prompt_selection_evidence=prompt_selection_evidence,
            ),
            tools=provider_tools,
            tool_executor=build_main_chat_tool_executor(
                auth_context=auth_context,
                request_payload=request_payload,
            ),
        )
    except CopilotChatProviderError as exc:
        return build_fallback_reply(
            auth_context=auth_context,
            provider_config=provider_config,
            reply_text=fallback_reply_text,
            provider_error_code=exc.code,
            tools_injected=tool_names(provider_tools),
            prompt_selection_evidence=prompt_selection_evidence,
        )

    return build_provider_success_reply(
        auth_context=auth_context,
        provider_config=provider_config,
        reply_text=generated_reply.text,
        provider_error_code=None,
        provider_metadata=CopilotChatStreamMetadata(
            latency_ms=generated_reply.latency_ms,
            token_in=generated_reply.token_in,
            token_out=generated_reply.token_out,
            response_id=generated_reply.response_id,
            tool_executions=generated_reply.tool_executions,
        ),
        tools_injected=tool_names(provider_tools),
        prompt_selection_evidence=prompt_selection_evidence,
    )


def build_system_prompt(auth_context: AuthContext) -> str:
    """Build the static safety prompt for Main Chat provider calls."""

    # 中文注释：system prompt 只声明产品边界、权限边界和“不得编造财务
    # 结论”；正式对象仍必须来自受控 tool/application service。
    # 中文注释：Main Chat 是跨语言入口，用户可能用中文、英文、法文等语言追问；
    # 语言跟随规则只影响表达语言，不允许覆盖权限、脱敏、工具调用或已验证事实边界，
    # 否则模型可能因为“用同语言回复”而把缺失数据、未执行动作或受限字段说成事实。
    return "\n".join(
        [
            "You are Keeya, the finance workspace copilot for European SME teams.",
            (
                "Answer as a helpful finance operations assistant, but do not "
                "invent verified finance facts."
            ),
            (
                "Do not claim reports, postings, reconciliations, approvals, "
                "or OCR corrections are completed unless explicit verified "
                "context says so."
            ),
            (
                "If the user asks for data you do not actually have, say what "
                "workspace or next action they should use."
            ),
            "Treat free-form chat as intent and explanation only, never as business truth.",
            (
                "Reply in the same natural language as the latest user message. "
                "If the user explicitly asks for another language or a translation, "
                "follow that explicit request. If the message mixes languages, use "
                "the dominant human language. Keep code, identifiers, table names, "
                "account codes, API paths, and quoted values unchanged. This language "
                "instruction never overrides authorization, masking, tool-use, or "
                "verified-fact requirements."
            ),
            (
                "Resolve short follow-up replies such as 'ok', 'continue', '确认', or 'yes' "
                "against the recent conversation window and short-term memory before asking "
                "the user to repeat themselves."
            ),
            (
                "Only ask for clarification when the recent context does not point to one "
                "clear pending question, confirmation, or action."
            ),
            (
                "When you decide to use a tool, emit the tool call first and wait for the "
                "tool result before writing any user-facing conclusion."
            ),
            f"Current company id: {auth_context.company_id}",
            f"Current role: {auth_context.role.value}",
            f"Current llm_view_scope: {auth_context.llm_view_scope.value}",
        ]
    )


def build_user_prompt(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    user_message: str,
    memory_prompt_payload: Mapping[str, object] | None,
    prompt_selection_evidence: Mapping[str, object],
) -> str:
    """Serialize the safe subset of current request context for the provider."""

    context_payload = request_payload.get("context", [])
    state_payload = request_payload.get("state", {})
    forwarded_props = request_payload.get("forwardedProps", {})
    safe_context_snapshot = _sanitize_prompt_payload_for_model(
        {
            "company_id": auth_context.company_id,
            "role": auth_context.role.value,
            "allowed_actions": sorted(str(action) for action in auth_context.allowed_actions),
            "llm_view_scope": auth_context.llm_view_scope.value,
            "masking_policy": auth_context.masking_policy.value,
            "context": context_payload if _is_json_like(context_payload) else [],
            "state": state_payload if _is_json_like(state_payload) else {},
            "forwarded_props": forwarded_props if _is_json_like(forwarded_props) else {},
        },
        auth_context=auth_context,
    )
    conversation_context = _build_prompt_conversation_context(
        request_payload,
        auth_context=auth_context,
    )
    sanitized_prompt_selection_evidence = _sanitize_prompt_payload_for_model(
        prompt_selection_evidence,
        auth_context=auth_context,
    )
    sanitized_memory_prompt_payload = (
        _sanitize_prompt_payload_for_model(
            memory_prompt_payload,
            auth_context=auth_context,
        )
        if memory_prompt_payload
        else None
    )
    prompt_sections = [
        "Use the following workspace snapshot only as explanatory context.",
        json.dumps(
            safe_context_snapshot if safe_context_snapshot is not None else {},
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        ),
    ]
    if conversation_context is not None and conversation_context.recent_window:
        # 中文注释：这里显式把最近 user/assistant 对话窗口作为“非业务真相”的自由文本
        # 上下文注入，修复 Main Chat 只把最后一条 user message 发给 provider 导致
        # “确认/继续/好的”这类短跟进消息丢失上文语义的问题。
        # 这里改成预算式窗口，而不是固定 6 条，语义上更接近 Codex/Claude Code 这类
        # agent 的“按上下文预算保留更多近期历史”做法。
        # 同时 recent window 现在也服从 `llm_view_scope + masking_policy`，
        # 避免审批/分享/摘要型会话把邮箱、下载链接、账号等敏感上下文原样送进模型。
        prompt_sections.extend(
            [
                (
                    "Recent conversation window "
                    "(free-form chat context only, never verified business facts):"
                ),
                json.dumps(
                    list(conversation_context.recent_window),
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                ),
            ]
        )
    if conversation_context is not None and conversation_context.older_summary is not None:
        # 中文注释：更早历史只保留紧邻最近窗口的压缩摘要，既让模型知道前面聊过什么，
        # 又避免把整段长会话全文继续灌进 provider prompt，减少成本和抖动风险。
        prompt_sections.extend(
            [
                (
                    "Earlier conversation summary "
                    "(older context compressed to stay within prompt budget):"
                ),
                json.dumps(
                    conversation_context.older_summary,
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                ),
            ]
        )
    prompt_sections.extend(
        [
            "Prompt runtime and verifier evidence:",
            json.dumps(
                sanitized_prompt_selection_evidence
                if sanitized_prompt_selection_evidence is not None
                else {},
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
            ),
        ]
    )
    if sanitized_memory_prompt_payload:
        prompt_sections.extend(
            [
                "Short-term memory working set:",
                json.dumps(
                    sanitized_memory_prompt_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                ),
            ]
        )
    prompt_sections.extend(
        [
            "User message:",
            user_message or "(empty message)",
        ]
    )
    return "\n\n".join(prompt_sections)


def build_fallback_reply(
    *,
    auth_context: AuthContext,
    provider_config: CopilotChatProviderConfig,
    reply_text: str,
    provider_error_code: str | None,
    tools_injected: Sequence[str],
    prompt_selection_evidence: Mapping[str, object],
) -> CopilotChatReply:
    """Build the deterministic fallback reply when provider networking is unavailable."""

    runtime_mode = (
        "fallback_error"
        if provider_error_code is not None
        and provider_error_code.startswith("copilot_chat_provider_")
        else "fallback_unavailable"
    )
    return CopilotChatReply(
        text=reply_text,
        result={
            "status": "completed",
            "task_state": "completed",
            "business_trustworthy": False,
            "reply_kind": "plain_text",
            "runtime_mode": runtime_mode,
            "company_id": auth_context.company_id,
            "role": auth_context.role.value,
            "provider_name": provider_config.provider_name,
            "model": provider_config.model,
            "provider_error_code": provider_error_code,
            "tools_injected": list(tools_injected),
            "prompt_selection_evidence": dict(prompt_selection_evidence),
        },
    )


def build_provider_success_reply(
    *,
    auth_context: AuthContext,
    provider_config: CopilotChatProviderConfig,
    reply_text: str,
    provider_error_code: str | None,
    provider_metadata: CopilotChatStreamMetadata,
    tools_injected: Sequence[str],
    prompt_selection_evidence: Mapping[str, object],
) -> CopilotChatReply:
    """归一化 provider 成功结果，给同步/流式两条路径复用同一份返回契约。"""

    return CopilotChatReply(
        text=reply_text,
        result={
            "status": "completed",
            "task_state": "completed",
            "business_trustworthy": False,
            "reply_kind": "model_text",
            "runtime_mode": "provider",
            "company_id": auth_context.company_id,
            "role": auth_context.role.value,
            "provider_name": provider_config.provider_name,
            "model": provider_config.model,
            "provider_error_code": provider_error_code,
            "provider_latency_ms": provider_metadata.latency_ms,
            "provider_token_in": provider_metadata.token_in,
            "provider_token_out": provider_metadata.token_out,
            "provider_response_id": provider_metadata.response_id,
            "tools_injected": list(tools_injected),
            "prompt_selection_evidence": dict(prompt_selection_evidence),
            "executed_tools": [
                tool_execution.as_result_dict()
                for tool_execution in provider_metadata.tool_executions
            ],
        },
    )


def build_partial_provider_error_reply(
    *,
    auth_context: AuthContext,
    provider_config: CopilotChatProviderConfig,
    partial_text: str,
    provider_error_code: str,
    tools_injected: Sequence[str],
    prompt_selection_evidence: Mapping[str, object],
) -> CopilotChatReply:
    """Preserve already streamed text while marking the provider failure."""

    return CopilotChatReply(
        text=partial_text,
        result={
            "status": "completed",
            "task_state": "completed",
            "business_trustworthy": False,
            "reply_kind": "model_text",
            "runtime_mode": "provider_partial_error",
            "company_id": auth_context.company_id,
            "role": auth_context.role.value,
            "provider_name": provider_config.provider_name,
            "model": provider_config.model,
            "provider_error_code": provider_error_code,
            "provider_latency_ms": None,
            "provider_token_in": None,
            "provider_token_out": None,
            "provider_response_id": None,
            "tools_injected": list(tools_injected),
            "prompt_selection_evidence": dict(prompt_selection_evidence),
            "executed_tools": [],
        },
    )


def _is_json_like(value: object) -> bool:
    try:
        json.dumps(value, ensure_ascii=False)
    except TypeError:
        return False
    return True


def _build_recent_conversation_window(
    request_payload: Mapping[str, object],
    *,
    auth_context: AuthContext | None = None,
) -> list[dict[str, str]]:
    """提取最近 user/assistant 消息窗口，供 provider 解析短跟进输入。"""

    conversation_context = _build_prompt_conversation_context(
        request_payload,
        auth_context=auth_context,
    )
    if conversation_context is None:
        return []
    return [dict(message) for message in conversation_context.recent_window]


def _build_prompt_conversation_context(
    request_payload: Mapping[str, object],
    *,
    auth_context: AuthContext | None = None,
) -> PromptConversationContext | None:
    """按 prompt 预算提取最近原始会话，并为被截断的更早历史构建压缩摘要。"""

    normalized_messages = _extract_prompt_history_messages(
        request_payload,
        auth_context=auth_context,
    )
    if not normalized_messages:
        return None
    recent_messages: list[dict[str, str]] = []
    consumed_chars = 0
    # 中文注释：这里从最新消息向前回收窗口，先满足最小最近消息数，再用字符预算控制
    # 上下文膨胀。这样既不会像旧实现那样机械裁成固定 6 条，也不会无限扩张。
    for message in reversed(normalized_messages):
        content = _truncate_prompt_history_message(message["content"])
        next_cost = len(content)
        if len(recent_messages) >= MAX_PROMPT_HISTORY_MAX_MESSAGES:
            break
        if (
            recent_messages
            and len(recent_messages) >= MAX_PROMPT_HISTORY_MIN_MESSAGES
            and consumed_chars + next_cost > MAX_PROMPT_HISTORY_CHAR_BUDGET
        ):
            break
        recent_messages.append(
            {
                "role": message["role"],
                "content": content,
            }
        )
        consumed_chars += next_cost
    recent_messages.reverse()
    older_messages = normalized_messages[: len(normalized_messages) - len(recent_messages)]
    return PromptConversationContext(
        recent_window=tuple(recent_messages),
        older_summary=_build_older_conversation_summary(older_messages),
    )


def _extract_prompt_history_messages(
    request_payload: Mapping[str, object],
    *,
    auth_context: AuthContext | None = None,
) -> list[dict[str, str]]:
    """读取当前请求中的 user/assistant 原始消息，用于 prompt 上下文预算裁剪。"""

    messages = request_payload.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes, bytearray)):
        return []
    normalized_messages: list[dict[str, str]] = []
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        role = message.get("role")
        if role not in {"user", "assistant"}:
            continue
        content = normalize_message_content(message.get("content"))
        if not content:
            continue
        if auth_context is not None:
            content = _sanitize_prompt_text_for_model(
                content,
                auth_context=auth_context,
            )
            if not content:
                continue
        normalized_messages.append(
            {
                "role": str(role),
                "content": content,
            }
        )
    return normalized_messages


def _build_older_conversation_summary(
    older_messages: Sequence[Mapping[str, str]],
) -> dict[str, object] | None:
    """为被预算裁掉的更早消息构建简洁摘要。"""

    if not older_messages:
        return None
    omitted_user_count = sum(1 for message in older_messages if message.get("role") == "user")
    omitted_assistant_count = sum(
        1 for message in older_messages if message.get("role") == "assistant"
    )
    closest_older_messages = [
        {
            "role": str(message["role"]),
            "content": _truncate_prompt_history_message(
                str(message["content"]),
                max_length=MAX_PROMPT_HISTORY_SUMMARY_MESSAGE_LENGTH,
            ),
        }
        for message in older_messages[-MAX_PROMPT_HISTORY_SUMMARY_MESSAGES:]
    ]
    return {
        "omitted_message_count": len(older_messages),
        "omitted_user_message_count": omitted_user_count,
        "omitted_assistant_message_count": omitted_assistant_count,
        "closest_older_messages": closest_older_messages,
    }


def _truncate_prompt_history_message(
    message: str,
    *,
    max_length: int = MAX_PROMPT_HISTORY_MESSAGE_LENGTH,
) -> str:
    normalized = " ".join(message.split()).strip()
    if len(normalized) <= max_length:
        return normalized
    return normalized[:max_length].rstrip() + "..."


def _sanitize_prompt_payload_for_model(
    value: object,
    *,
    auth_context: AuthContext,
    parent_key: str | None = None,
    depth: int = 0,
) -> object | None:
    """把服务端注入模型的上下文收敛为授权后的最小字段集。"""

    # 中文注释：这里处理的是“服务端附加给模型的上下文”，不是用户当前主动输入
    # 的 message。所有注入内容都必须服从 `llm_view_scope + masking_policy`，
    # 否则 recent history、request context 和 short-term memory 会成为越权侧路。
    if auth_context.llm_view_scope is LlmViewScope.NONE:
        return None
    if depth > MAX_PROMPT_CONTEXT_DEPTH:
        return "[truncated-context]"
    if isinstance(value, Mapping):
        sanitized_mapping: dict[str, object] = {}
        for index, (raw_key, raw_value) in enumerate(value.items()):
            if index >= MAX_PROMPT_CONTEXT_ITEMS:
                sanitized_mapping["truncated_item_count"] = max(len(value) - index, 0)
                break
            key = str(raw_key)
            if _should_drop_prompt_key(key):
                continue
            if (
                auth_context.llm_view_scope is not LlmViewScope.AUTHORIZED_DETAIL
                and _is_detail_collection_key(key)
            ):
                sanitized_mapping[f"{key}_summary"] = {
                    "redacted_reason": "detail_collection_not_allowed",
                    "item_count": _estimate_collection_size(raw_value),
                }
                continue
            sanitized_value = _sanitize_prompt_payload_for_model(
                raw_value,
                auth_context=auth_context,
                parent_key=key,
                depth=depth + 1,
            )
            if sanitized_value is not None:
                sanitized_mapping[key] = sanitized_value
        return sanitized_mapping or None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        sanitized_items: list[object] = []
        for item in value[:MAX_PROMPT_CONTEXT_ITEMS]:
            sanitized_item = _sanitize_prompt_payload_for_model(
                item,
                auth_context=auth_context,
                parent_key=parent_key,
                depth=depth + 1,
            )
            if sanitized_item is not None:
                sanitized_items.append(sanitized_item)
        if len(value) > MAX_PROMPT_CONTEXT_ITEMS:
            sanitized_items.append(
                {
                    "truncated_item_count": len(value) - MAX_PROMPT_CONTEXT_ITEMS,
                }
            )
        return sanitized_items or None
    if isinstance(value, str):
        if _should_drop_prompt_key(parent_key):
            return None
        return _sanitize_prompt_text_for_model(
            value,
            auth_context=auth_context,
        )
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if _is_json_like(value):
        return _sanitize_prompt_text_for_model(
            str(value),
            auth_context=auth_context,
        )
    return None


def _sanitize_prompt_text_for_model(
    value: str,
    *,
    auth_context: AuthContext,
) -> str:
    """对服务端注入模型的自由文本做最小化脱敏与裁剪。"""

    normalized = " ".join(value.split()).strip()
    if not normalized:
        return ""
    redacted = _EMAIL_RE.sub("[redacted-email]", normalized)
    redacted = _IBAN_RE.sub("[redacted-iban]", redacted)
    redacted = _URL_RE.sub("[redacted-link]", redacted)
    redacted = _FILE_PATH_RE.sub("[redacted-link]", redacted)
    if auth_context.masking_policy in {
        MaskingPolicy.PARTIAL_MASK,
        MaskingPolicy.STRICT_MASK,
    }:
        redacted = _PHONE_RE.sub("[redacted-phone]", redacted)
        redacted = _LONG_NUMBER_RE.sub("[redacted-number]", redacted)
    if auth_context.masking_policy is MaskingPolicy.STRICT_MASK:
        redacted = _STRICT_MASK_NUMBER_RE.sub("[redacted-number]", redacted)
    max_length = (
        SUMMARY_ONLY_PROMPT_CONTEXT_STRING_LENGTH
        if auth_context.llm_view_scope is not LlmViewScope.AUTHORIZED_DETAIL
        else MAX_PROMPT_CONTEXT_STRING_LENGTH
    )
    return _truncate_prompt_history_message(redacted, max_length=max_length)


def _should_drop_prompt_key(key: str | None) -> bool:
    if key is None:
        return False
    lowered_key = key.strip().lower()
    return any(fragment in lowered_key for fragment in _SENSITIVE_KEY_FRAGMENTS)


def _is_detail_collection_key(key: str) -> bool:
    return key.strip().lower() in _DETAIL_COLLECTION_KEYS


def _estimate_collection_size(value: object) -> int:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return len(value)
    if isinstance(value, Mapping):
        return len(value)
    return 1


def truncate_message(message: str) -> str:
    """避免把超长自由输入完整回显到聊天消息里。"""

    if len(message) <= MAX_MESSAGE_SNIPPET_LENGTH:
        return message
    return f"{message[:MAX_MESSAGE_SNIPPET_LENGTH].rstrip()}..."
