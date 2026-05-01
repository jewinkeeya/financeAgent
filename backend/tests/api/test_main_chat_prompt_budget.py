"""Main Chat provider prompt 预算式历史窗口回归测试。"""

from __future__ import annotations

import importlib
import sys
import types
from dataclasses import dataclass

import pytest

from keeya_api.auth.policy import parse_session_identifier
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


@pytest.fixture()
def runtime_module(monkeypatch: pytest.MonkeyPatch):
    """为 copilot_chat_runtime 提供最小 skills stub，避免无关循环导入干扰测试。"""

    fake_package = types.ModuleType("keeya_skills")
    fake_package.__path__ = []  # type: ignore[attr-defined]
    fake_logging = types.ModuleType("keeya_skills.llm_debug_logging")
    fake_logging.log_llm_request = lambda *args, **kwargs: None
    fake_logging.log_llm_response = lambda *args, **kwargs: None
    fake_tools = types.ModuleType("keeya_api.application.copilot_chat_tools")
    fake_tools.build_main_chat_tool_executor = lambda **kwargs: None
    fake_prompt_dispatch = types.ModuleType("keeya_api.application.prompt_dispatch")

    @dataclass(frozen=True, slots=True)
    class _FakeMainChatDispatchContext:
        tools: object
        prompt_selection_evidence: dict[str, object]

    class _FakeTools:
        schemas: list[dict[str, object]] = []

    fake_prompt_dispatch.MainChatDispatchContext = _FakeMainChatDispatchContext
    fake_prompt_dispatch.build_main_chat_dispatch_context = (
        lambda auth_context, request_payload: _FakeMainChatDispatchContext(
            tools=_FakeTools(),
            prompt_selection_evidence={},
        )
    )
    fake_prompt_dispatch.normalize_message_content = (
        lambda content: content if isinstance(content, str) else ""
    )

    monkeypatch.setitem(sys.modules, "keeya_skills", fake_package)
    monkeypatch.setitem(sys.modules, "keeya_skills.llm_debug_logging", fake_logging)
    monkeypatch.setitem(sys.modules, "keeya_api.application.copilot_chat_tools", fake_tools)
    monkeypatch.setitem(
        sys.modules,
        "keeya_api.application.prompt_dispatch",
        fake_prompt_dispatch,
    )
    sys.modules.pop("keeya_api.application.copilot_chat_provider", None)
    sys.modules.pop("keeya_api.application.copilot_chat_runtime", None)

    module = importlib.import_module("keeya_api.application.copilot_chat_runtime")
    yield module
    sys.modules.pop("keeya_api.application.copilot_chat_runtime", None)
    sys.modules.pop("keeya_api.application.copilot_chat_provider", None)


def test_prompt_context_uses_budgeted_recent_window_and_older_summary(runtime_module) -> None:
    """长会话应保留不止 6 条最近消息，并把更早消息压缩成摘要。"""

    context = runtime_module._build_prompt_conversation_context(
        {
            "messages": [
                {
                    "id": f"msg_{index:02d}",
                    "role": "user" if index % 2 else "assistant",
                    "content": f"message {index:02d}",
                }
                for index in range(1, 15)
            ]
        }
    )

    assert context is not None
    assert [message["content"] for message in context.recent_window] == [
        f"message {index:02d}" for index in range(3, 15)
    ]
    assert context.older_summary == {
        "omitted_message_count": 2,
        "omitted_user_message_count": 1,
        "omitted_assistant_message_count": 1,
        "closest_older_messages": [
            {"role": "user", "content": "message 01"},
            {"role": "assistant", "content": "message 02"},
        ],
    }


def test_prompt_context_skips_older_summary_when_messages_fit_budget(runtime_module) -> None:
    """短会话不应额外生成不存在的更早历史摘要。"""

    context = runtime_module._build_prompt_conversation_context(
        {
            "messages": [
                {
                    "id": "msg_01",
                    "role": "user",
                    "content": "first question",
                },
                {
                    "id": "msg_02",
                    "role": "assistant",
                    "content": "first answer",
                },
                {
                    "id": "msg_03",
                    "role": "user",
                    "content": "second question",
                },
            ]
        }
    )

    assert context is not None
    assert [message["content"] for message in context.recent_window] == [
        "first question",
        "first answer",
        "second question",
    ]
    assert context.older_summary is None


def test_build_user_prompt_writes_budgeted_window_and_older_summary_sections(
    runtime_module,
) -> None:
    """最终发给 provider 的 user prompt 应同时包含最近窗口与更早历史摘要。"""

    prompt_text = runtime_module.build_user_prompt(
        auth_context=_auth_context(),
        request_payload={
            "threadId": "keeya-main-chat",
            "runId": "run_prompt_budget",
            "messages": [
                {
                    "id": f"msg_{index:02d}",
                    "role": "user" if index % 2 else "assistant",
                    "content": f"message {index:02d}",
                }
                for index in range(1, 15)
            ],
            "context": [],
            "state": {},
            "forwardedProps": {},
        },
        user_message="message 14",
        memory_prompt_payload=None,
        prompt_selection_evidence={},
    )

    assert "Recent conversation window" in prompt_text
    assert "Earlier conversation summary" in prompt_text
    assert '"omitted_message_count": 2' in prompt_text
    assert '"content": "message 03"' in prompt_text
    assert '"content": "message 14"' in prompt_text


def test_build_system_prompt_requires_latest_user_message_language(runtime_module) -> None:
    """系统提示词必须要求 Main Chat 按最后一条用户消息语言回复。"""

    prompt_text = runtime_module.build_system_prompt(_auth_context())

    # 中文注释：这里守住的是用户可感知体验边界：
    # 中文问题应得到中文回答，法文问题应得到法文回答；但该语言规则不能变成
    # 绕过权限、脱敏、工具调用或事实校验的“更高优先级”指令。
    assert "Reply in the same natural language as the latest user message" in prompt_text
    assert "If the user explicitly asks for another language or a translation" in prompt_text
    assert "Keep code, identifiers, table names, account codes, API paths" in prompt_text
    assert "never overrides authorization, masking, tool-use, or verified-fact requirements" in prompt_text


def test_build_user_prompt_masks_sensitive_server_context_before_model_input(
    runtime_module,
) -> None:
    """服务端注入给模型的上下文必须先按 masking_policy 脱敏。"""

    prompt_text = runtime_module.build_user_prompt(
        auth_context=_auth_context(masking_policy=MaskingPolicy.PARTIAL_MASK),
        request_payload={
            "threadId": "keeya-main-chat",
            "runId": "run_masking",
            "messages": [
                {
                    "id": "msg_01",
                    "role": "assistant",
                    "content": (
                        "请联系 finance@example.com，付款账号 FR7630006000011234567890189，"
                        "并访问 https://files.example.com/private/receipt.pdf 查看原件。"
                    ),
                }
            ],
            "context": [
                {
                    "module_hint": "general",
                    "download_url": "https://files.example.com/private/receipt.pdf",
                    "contact_email": "boss@example.com",
                }
            ],
            "state": {
                "artifact_id": "artifact_123",
                "storage_path": "/private/storage/company_demo/receipt.pdf",
                "secret_token": "token-demo",
            },
            "forwardedProps": {
                "ticket_id": "ticket_001",
                "owner_email": "owner@example.com",
            },
        },
        user_message="继续",
        memory_prompt_payload=None,
        prompt_selection_evidence={},
    )

    assert "finance@example.com" not in prompt_text
    assert "boss@example.com" not in prompt_text
    assert "owner@example.com" not in prompt_text
    assert "FR7630006000011234567890189" not in prompt_text
    assert "https://files.example.com/private/receipt.pdf" not in prompt_text
    assert "/private/storage/company_demo/receipt.pdf" not in prompt_text
    assert "secret_token" not in prompt_text
    assert "download_url" not in prompt_text
    assert "storage_path" not in prompt_text
    assert "[redacted-email]" in prompt_text
    assert "[redacted-iban]" in prompt_text
    assert "[redacted-link]" in prompt_text


def test_build_user_prompt_drops_sensitive_memory_payload_keys_before_model_input(
    runtime_module,
) -> None:
    """短期记忆 working set 进入模型前也必须先做敏感字段裁剪。"""

    prompt_text = runtime_module.build_user_prompt(
        auth_context=_auth_context(masking_policy=MaskingPolicy.PARTIAL_MASK),
        request_payload={
            "threadId": "keeya-main-chat",
            "runId": "run_memory_masking",
            "messages": [],
            "context": [],
            "state": {},
            "forwardedProps": {},
        },
        user_message="继续",
        memory_prompt_payload={
            "session_summary": {
                "last_assistant_summary": (
                    "联系 owner@example.com，并访问 https://files.example.com/private/1。"
                ),
                "signed_download_url": "https://files.example.com/private/1",
                "secret_token": "secret-demo",
            },
            "request_context": {
                "artifact_id": "artifact_123",
                "storage_path": "/private/storage/company_demo/receipt.pdf",
            },
        },
        prompt_selection_evidence={},
    )

    assert "owner@example.com" not in prompt_text
    assert "https://files.example.com/private/1" not in prompt_text
    assert "secret_token" not in prompt_text
    assert "signed_download_url" not in prompt_text
    assert "storage_path" not in prompt_text
    assert "[redacted-email]" in prompt_text
    assert "[redacted-link]" in prompt_text


def _auth_context(
    *,
    llm_view_scope: LlmViewScope = LlmViewScope.AUTHORIZED_DETAIL,
    masking_policy: MaskingPolicy = MaskingPolicy.NONE,
) -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=llm_view_scope,
        masking_policy=masking_policy,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
