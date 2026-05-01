from __future__ import annotations

from pathlib import Path

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.consolidation import consolidate_company_memory
from keeya_api.memory.files import (
    ensure_memory_workspace,
    read_working_set_payload,
    write_working_set_payload,
)
from keeya_api.memory.scope import build_company_maintenance_scope, build_memory_scope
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


def test_finalize_chat_memory_context_refreshes_pinned_profile_and_session_history_summary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_finalize_chat_memory_context_refreshes_pinned_profile_and_session_history_summary
    确认主聊天 turn 结束后，不仅会写现有 short-term working set，
    还会同步刷新企业级 pinned profile 与当前 session 的历史摘要文件，
    让 PRD10 的 L0 / L2.5 层不必完全依赖定时梳理任务才能生效。
    """

    runtime_root = tmp_path / "memory-runtime"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(runtime_root))
    auth_context = _build_auth_context(session_raw="web:desktop:finance-session-1")

    preparation = prepare_chat_memory_context(
        auth_context=auth_context,
        request_payload={
            "threadId": "main-chat-thread-1",
            "runId": "run-main-chat-1",
            "messages": [
                {
                    "id": "msg-user-1",
                    "role": "user",
                    "content": "以后请用中文回答。",
                }
            ],
        },
        user_message="以后请用中文回答。",
        occurred_at="2026-04-22T10:00:00Z",
    )

    assert preparation is not None

    finalize_chat_memory_context(
        preparation,
        assistant_reply="好的，后续默认使用中文回复。",
    )

    scope = build_memory_scope(auth_context, root=runtime_root)
    pinned_profile = read_working_set_payload(scope.company_root / "pinned" / "stable-profile.md")
    session_history = read_working_set_payload(
        scope.company_root
        / "history"
        / "session-summaries"
        / auth_context.channel.value
        / f"{scope.session_root.name}.md"
    )

    assert pinned_profile["feedback"][0]["slug"] == "respond-in-chinese"
    assert session_history["last_user_query"] == "以后请用中文回答。"
    assert session_history["recent_turns"][-1]["actor"] == "assistant"


def test_prepare_chat_memory_context_includes_pinned_profile_and_history_recall_for_history_query(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_prepare_chat_memory_context_includes_pinned_profile_and_history_recall_for_history_query
    确认当用户发起“之前 / 上次 / 类似案例”类查询时，
    prompt payload 会同时带上企业级 pinned profile 和历史 session 摘要召回结果，
    让模型既能继承稳定偏好，又能回看有限历史案例，而不是只依赖 topic recall。
    """

    runtime_root = tmp_path / "memory-runtime"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(runtime_root))

    first_auth_context = _build_auth_context(session_raw="web:desktop:finance-session-1")
    first_preparation = prepare_chat_memory_context(
        auth_context=first_auth_context,
        request_payload={
            "threadId": "main-chat-thread-1",
            "runId": "run-main-chat-1",
            "messages": [
                {
                    "id": "msg-user-1",
                    "role": "user",
                    "content": "以后请用中文回答。",
                }
            ],
        },
        user_message="以后请用中文回答。",
        occurred_at="2026-04-22T10:00:00Z",
    )
    assert first_preparation is not None
    finalize_chat_memory_context(
        first_preparation,
        assistant_reply="好的，后续默认使用中文回复。",
    )

    second_auth_context = _build_auth_context(session_raw="web:desktop:finance-session-2")
    second_preparation = prepare_chat_memory_context(
        auth_context=second_auth_context,
        request_payload={
            "threadId": "main-chat-thread-2",
            "runId": "run-main-chat-2",
            "messages": [
                {
                    "id": "msg-user-2",
                    "role": "user",
                    "content": "把 Amazon Ads 默认归类到 PCG 623400。",
                }
            ],
            "context": [
                {
                    "module_hint": "classification",
                }
            ],
        },
        user_message="把 Amazon Ads 默认归类到 PCG 623400。",
        occurred_at="2026-04-22T10:05:00Z",
    )
    assert second_preparation is not None
    finalize_chat_memory_context(
        second_preparation,
        assistant_reply="已记录，上次 Amazon Ads 默认归类到 PCG 623400。",
    )

    current_auth_context = _build_auth_context(session_raw="web:desktop:finance-session-3")
    current_preparation = prepare_chat_memory_context(
        auth_context=current_auth_context,
        request_payload={
            "threadId": "main-chat-thread-3",
            "runId": "run-main-chat-3",
            "messages": [
                {
                    "id": "msg-user-3",
                    "role": "user",
                    "content": "之前 Amazon Ads 是怎么处理的？",
                }
            ],
        },
        user_message="之前 Amazon Ads 是怎么处理的？",
        occurred_at="2026-04-22T10:10:00Z",
    )

    prompt_payload = build_chat_prompt_memory_payload(current_preparation)

    assert prompt_payload is not None
    assert prompt_payload["pinned_memory"]["feedback"][0]["slug"] == "respond-in-chinese"
    assert prompt_payload["history_memory"][0]["session_channel"] == "desktop"
    assert "Amazon Ads" in str(prompt_payload["history_memory"][0]["summary"])


def test_consolidation_backfills_pinned_profile_and_history_summary_artifacts(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_backfills_pinned_profile_and_history_summary_artifacts
    确认企业级 consolidation 不只做 topic 去重和 MEMORY.md 索引刷新，
    还会为已有 session 回填历史摘要，并基于 active topic 重建 pinned profile，
    从而补上定时梳理场景对应的落盘产物。
    """

    session_scope = build_memory_scope(
        _build_auth_context(session_raw="web:desktop:finance-session-9"),
        root=tmp_path,
    )
    ensure_memory_workspace(session_scope)
    write_working_set_payload(
        session_scope.session_root / "recent-turns.md",
        title="Recent Turns",
        payload=[
            {
                "actor": "user",
                "summary": "之前 Amazon Ads 是归到 623400。",
                "occurred_at": "2026-04-22T09:00:00Z",
            },
            {
                "actor": "assistant",
                "summary": "我会沿用 Amazon Ads -> 623400 的做法。",
                "occurred_at": "2026-04-22T09:00:00Z",
            },
        ],
    )
    write_working_set_payload(
        session_scope.session_root / "session-memory.md",
        title="Session Memory",
        payload={
            "last_request_at": "2026-04-22T09:00:00Z",
            "last_user_query": "之前 Amazon Ads 是归到 623400。",
            "last_assistant_summary": "我会沿用 Amazon Ads -> 623400 的做法。",
        },
    )
    _write_topic(
        session_scope.topics_root / "feedback" / "respond-in-chinese.md",
        slug="respond-in-chinese",
        topic_type="feedback",
        description="User prefers Chinese responses",
        body="Rule: Respond in Chinese for normal collaboration turns.",
        updated_at="2026-04-22T08:00:00Z",
    )

    maintenance_scope = build_company_maintenance_scope("company_demo", root=tmp_path)
    summary = consolidate_company_memory(maintenance_scope)

    pinned_profile = read_working_set_payload(
        maintenance_scope.company_root / "pinned" / "stable-profile.md"
    )
    session_history = read_working_set_payload(
        maintenance_scope.company_root
        / "history"
        / "session-summaries"
        / "desktop"
        / f"{session_scope.session_root.name}.md"
    )

    assert "refreshed 1 session history summaries" in summary
    assert "rebuilt pinned profile with 1 entries" in summary
    assert pinned_profile["feedback"][0]["slug"] == "respond-in-chinese"
    assert session_history["last_user_query"] == "之前 Amazon Ads 是归到 623400。"


def _build_auth_context(*, session_raw: str) -> AuthContext:
    return AuthContext(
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
        session_id=parse_session_identifier(session_raw, Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _write_topic(
    path: Path,
    *,
    slug: str,
    topic_type: str,
    description: str,
    body: str,
    updated_at: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "---",
                f"name: {slug}",
                f"description: {description}",
                f"type: {topic_type}",
                "company_id: company_demo",
                "status: active",
                "source: user",
                "source_channel: desktop",
                "actor_id: user_finance_1",
                "created_at: 2026-04-22T08:00:00Z",
                f"updated_at: {updated_at}",
                "---",
                "",
                body,
                "",
            ]
        ),
        encoding="utf-8",
    )
