from __future__ import annotations

from pathlib import Path

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.short_term_runtime import (
    build_chat_prompt_memory_payload,
    finalize_chat_memory_context,
    prepare_chat_memory_context,
)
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


def test_chat_memory_prompt_payload_keeps_previous_assistant_clarification_for_confirm_follow_up(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """短跟进消息的 prompt payload 必须保留上一轮 assistant 澄清问题。"""

    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    auth_context = _auth_context()
    first_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={
            "threadId": "keeya-main-chat",
            "runId": "run_main_chat_1",
            "messages": [
                {
                    "id": "msg_user_1",
                    "role": "user",
                    "content": "把所有 Amazon Ads 的费用默认归到 PCG 623400。",
                }
            ],
        },
        user_message="把所有 Amazon Ads 的费用默认归到 PCG 623400。",
        occurred_at="2026-04-21T00:00:00Z",
    )

    assert first_preparation is not None

    finalize_chat_memory_context(
        first_preparation,
        assistant_reply=(
            "我需要确认两个细节：是否适用于所有包含 Amazon Ads 的交易描述？"
            "如果已有其他分类，是否需要覆盖？"
        ),
    )

    second_preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={
            "threadId": "keeya-main-chat",
            "runId": "run_main_chat_2",
            "messages": [
                {
                    "id": "msg_user_2",
                    "role": "user",
                    "content": "确认",
                }
            ],
        },
        user_message="确认",
        occurred_at="2026-04-21T00:01:00Z",
    )

    prompt_payload = build_chat_prompt_memory_payload(second_preparation)

    assert prompt_payload is not None
    session_summary = prompt_payload["session_summary"]
    assert session_summary["last_user_query"] == "把所有 Amazon Ads 的费用默认归到 PCG 623400。"
    assert str(session_summary["last_assistant_summary"]).startswith("我需要确认两个细节")
    recent_turns = prompt_payload["recent_turns"]
    assert [turn["actor"] for turn in recent_turns] == ["user", "assistant"]
    assert "Amazon Ads" in str(recent_turns[-1]["summary"])
    dialogue_continuity_hint = prompt_payload["dialogue_continuity_hint"]
    assert dialogue_continuity_hint == {
        "input_kind": "short_follow_up",
        "interpret_against_previous_assistant_turn": True,
        "previous_assistant_turn": str(session_summary["last_assistant_summary"]),
    }


def _auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )
