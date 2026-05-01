"""短期记忆运行时编排工具。

本模块把短期 working set 的规范化装配收口到独立 helper：
1. CopilotKit 主聊天在回复前可以拿到稳定的 request/session/recall 摘要；
2. OCR / approval 等业务动作在 accepted 或 stale/conflict 时，可以用统一方式
   落 request-context 与 session-memory，而不把原始大 JSON 直接写进 Markdown。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from keeya_api.memory.chat_topic_promotion import promote_chat_turn_topics
from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.files import (
    append_recent_turn,
    ensure_memory_workspace,
    read_working_set_payload,
    rewrite_request_context,
    rewrite_session_memory,
)
from keeya_api.memory.history_summaries import (
    SessionHistoryHit,
    recall_session_histories,
    refresh_session_history_summary,
)
from keeya_api.memory.l10_summary import (
    build_l10_quality_metrics,
    build_module_l10_summaries,
    summary_from_action_context,
)
from keeya_api.memory.pinned_profile import read_pinned_profile, rebuild_pinned_profile
from keeya_api.memory.recall import TopicRecallHit, recall_topics, write_recalled_memory
from keeya_api.memory.scope import MemoryScope, build_memory_scope
from keeya_contracts.auth import AuthContext
from keeya_domain import Channel

logger = logging.getLogger(__name__)

_MAX_SUMMARY_LENGTH = 240
_MAX_SESSION_SURFACED_TOPICS = 20
_MAX_PROMPT_RECENT_TURNS = 6
_SHORT_FOLLOW_UP_INPUTS = frozenset(
    {
        "ok",
        "okay",
        "continue",
        "继续",
        "好的",
        "收到",
        "嗯",
        "确认",
        "yes",
        "y",
        "sure",
        "可以",
        "行",
    }
)


@dataclass(frozen=True, slots=True)
class ChatMemoryPreparation:
    """主聊天回复前可复用的短期 working set 快照。"""

    auth_context: AuthContext
    scope: MemoryScope
    occurred_at: str
    user_message: str
    request_context: dict[str, object]
    previous_session_memory: dict[str, object]
    previous_recent_turns: tuple[dict[str, str], ...]
    pinned_profile: dict[str, object]
    recalled_hits: tuple[TopicRecallHit, ...]
    history_hits: tuple[SessionHistoryHit, ...]


def prepare_chat_memory_context(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    user_message: str,
    occurred_at: str | None = None,
) -> ChatMemoryPreparation | None:
    """在主聊天回复前构造短期 working set 快照。

    这里故意只做“短期上下文装配”，不让异常打断主聊天回复。
    memory 在当前阶段属于解释增强层，而不是主业务真相源；因此若目录损坏或 recall
    失败，chat 仍应继续返回安全回复。
    """

    try:
        settings = load_memory_settings()
        if not settings.enabled:
            return None
        scope = build_memory_scope(auth_context, root=settings.root)
        ensure_memory_workspace(scope)
        effective_occurred_at = occurred_at or _utc_now_isoformat()
        previous_session_memory = _read_object_payload(scope, "session-memory.md")
        previous_recent_turns = _read_recent_turns(scope)
        pinned_profile = read_pinned_profile(scope)
        already_surfaced = set(_string_list(previous_session_memory.get("surfaced_topic_slugs")))
        recalled_hits: tuple[TopicRecallHit, ...] = ()
        history_hits: tuple[SessionHistoryHit, ...] = ()
        if settings.recall_enabled and user_message.strip():
            recalled_hits = tuple(
                recall_topics(
                    scope,
                    query=user_message,
                    already_surfaced=already_surfaced,
                    top_k=5,
                )
            )
            # 中文注释：`history summaries` 只在用户显式追问“之前 / 上次 / 类似案例”
            # 这类问题时召回，避免普通对话把跨 session 摘要无差别灌进 prompt。
            history_hits = tuple(
                recall_session_histories(
                    scope,
                    query=user_message,
                    top_k=3,
                )
            )
        request_context = _build_chat_request_context(
            auth_context=auth_context,
            request_payload=request_payload,
            user_message=user_message,
        )
        return ChatMemoryPreparation(
            auth_context=auth_context,
            scope=scope,
            occurred_at=effective_occurred_at,
            user_message=user_message.strip(),
            request_context=request_context,
            previous_session_memory=previous_session_memory,
            previous_recent_turns=previous_recent_turns,
            pinned_profile=pinned_profile,
            recalled_hits=recalled_hits,
            history_hits=history_hits,
        )
    except Exception:
        logger.exception("failed to prepare chat short-term memory context")
        return None


def finalize_chat_memory_context(
    preparation: ChatMemoryPreparation | None,
    *,
    assistant_reply: str,
) -> None:
    """把主聊天本轮短期 working set 真正写回磁盘。"""

    if preparation is None:
        return
    try:
        ensure_memory_workspace(preparation.scope)
        rewrite_request_context(preparation.scope, preparation.request_context)
        write_recalled_memory(preparation.scope, preparation.recalled_hits)
        if preparation.user_message:
            append_recent_turn(
                preparation.scope,
                actor="user",
                summary=_summarize_text(preparation.user_message),
                occurred_at=preparation.occurred_at,
            )
        if assistant_reply.strip():
            append_recent_turn(
                preparation.scope,
                actor="assistant",
                summary=_summarize_text(assistant_reply),
                occurred_at=preparation.occurred_at,
            )
        rewrite_session_memory(
            preparation.scope,
            _build_chat_session_memory(
                previous=preparation.previous_session_memory,
                request_context=preparation.request_context,
                user_message=preparation.user_message,
                assistant_reply=assistant_reply,
                recalled_hits=preparation.recalled_hits,
                occurred_at=preparation.occurred_at,
            ),
        )
        # 中文注释：PRD10 要求主聊天 turn 结束后，可把显式且可审计的稳定信号晋升为
        # 中期 topic。这里紧跟 short-term working set 落盘之后执行，但仍保持
        # deterministic heuristics：
        # 1. 只消费当前 user turn 的显式表达，不读 assistant 自由生成文本当真相；
        # 2. share/reviewer、弱语义 turn 和无权限 rule 写入都会在 helper 内被拒绝；
        # 3. 即使 topic 晋升失败，也不反向影响主聊天回复，维持 memory fail-open 边界。
        promote_chat_turn_topics(
            auth_context=preparation.auth_context,
            scope=preparation.scope,
            user_message=preparation.user_message,
            request_context=preparation.request_context,
            occurred_at=preparation.occurred_at,
        )
        # 中文注释：L2.5 历史摘要依赖当前 session 的 recent-turns / session-memory，
        # 因此必须在 short-term 工作集落盘后立即重建，保证“上一轮刚聊过的内容”
        # 在下一轮历史型追问里可被稳定召回，而不必等待后台定时任务。
        refresh_session_history_summary(preparation.scope)
        # 中文注释：L0 pinned profile 只从 active topic 聚合稳定画像。
        # 这里放在 turn 结束 topic promotion 之后重建，确保本轮新晋升的
        # feedback / user / project topic 能尽快进入后续 prompt working set。
        rebuild_pinned_profile(preparation.scope)
    except Exception:
        logger.exception("failed to finalize chat short-term memory context")


def safe_record_action_memory_context(
    *,
    auth_context: AuthContext,
    route_name: str,
    request_payload: Mapping[str, object],
    response_payload: Mapping[str, object],
    submit_result: str,
    occurred_at: str | None = None,
) -> None:
    """把业务动作的 accepted / stale snapshot 写入短期 working set。

    审批 / OCR 的正式状态机结果已经先由业务模块落到数据库。
    这里的 working set 只是“便于下一轮追问解释”的短期摘要，因此必须 fail-open：
    即使 memory 写盘失败，也不能反向影响正式业务提交结果。
    """

    try:
        settings = load_memory_settings()
        if not settings.enabled:
            return
        scope = build_memory_scope(auth_context, root=settings.root)
        ensure_memory_workspace(scope)
        effective_occurred_at = occurred_at or _utc_now_isoformat()
        previous_session_memory = _read_object_payload(scope, "session-memory.md")
        action_context = _build_action_request_context(
            auth_context=auth_context,
            route_name=route_name,
            request_payload=request_payload,
            response_payload=response_payload,
            submit_result=submit_result,
        )
        rewrite_request_context(scope, action_context)
        rewrite_session_memory(
            scope,
            _build_action_session_memory(
                previous=previous_session_memory,
                action_context=action_context,
                occurred_at=effective_occurred_at,
            ),
        )
        if submit_result == "accepted":
            append_recent_turn(
                scope,
                actor=_action_recent_actor(auth_context.channel),
                summary=_build_action_recent_turn_summary(action_context),
                occurred_at=effective_occurred_at,
            )
        refresh_session_history_summary(scope)
    except Exception:
        logger.exception("failed to persist action short-term memory context for %s", route_name)


def build_chat_prompt_memory_payload(
    preparation: ChatMemoryPreparation | None,
) -> dict[str, object] | None:
    """把短期 working set 压缩成可安全注入 provider prompt 的小块上下文。"""

    if preparation is None:
        return None
    module_l10_summaries = _mapping(
        preparation.previous_session_memory.get("module_l10_summaries")
    )
    module_hint = _string_or_none(preparation.request_context.get("module_hint"))
    correction_memory_summary = None
    if module_hint is not None:
        correction_memory_summary = module_l10_summaries.get(module_hint)
    safe_module_l10_summaries = build_module_l10_summaries(
        {
            "module_l10_summaries": module_l10_summaries,
        }
    )
    # 中文注释：PRD10 里 `recent-turns.md` 与 `session-memory.md.last_assistant_summary`
    # 的职责都是“帮模型接上上一轮到底聊到了哪一步”。这里把它们显式注入 prompt
    # working set，避免 provider 只看见当前一条“确认/继续/好的”就把它误判成新问题。
    dialogue_continuity_hint = _build_dialogue_continuity_hint(
        user_message=preparation.user_message,
        previous_recent_turns=preparation.previous_recent_turns,
        previous_session_memory=preparation.previous_session_memory,
    )
    return {
        "module_hint": module_hint,
        "request_context": preparation.request_context,
        "session_summary": {
            "surfaced_topic_slugs": _string_list(
                preparation.previous_session_memory.get("surfaced_topic_slugs")
            ),
            "last_user_query": preparation.previous_session_memory.get("last_user_query"),
            "last_assistant_summary": preparation.previous_session_memory.get(
                "last_assistant_summary"
            ),
            "latest_task_state": preparation.previous_session_memory.get("latest_task_state"),
            "latest_ticket_state": preparation.previous_session_memory.get("latest_ticket_state"),
            "next_required_action": preparation.previous_session_memory.get("next_required_action"),
            "pending_fields": _string_list(
                preparation.previous_session_memory.get("pending_fields")
            ),
        },
        "recent_turns": [dict(turn) for turn in preparation.previous_recent_turns],
        "dialogue_continuity_hint": dialogue_continuity_hint,
        "pinned_memory": preparation.pinned_profile,
        "module_l10_summaries": safe_module_l10_summaries,
        "l10_quality_metrics": build_l10_quality_metrics(safe_module_l10_summaries),
        "correction_memory_summary": correction_memory_summary,
        "recalled_memory": [
            {
                "slug": hit.slug,
                "topic_type": hit.topic_type,
                "description": hit.description,
                "excerpt": hit.excerpt,
                "updated_at": hit.updated_at,
            }
            for hit in preparation.recalled_hits
        ],
        "history_memory": [
            {
                "session_channel": hit.session_channel,
                "session_directory": hit.session_directory,
                "last_request_at": hit.last_request_at,
                "summary": hit.summary,
                "last_user_query": hit.last_user_query,
                "last_assistant_summary": hit.last_assistant_summary,
                "score": hit.score,
            }
            for hit in preparation.history_hits
        ],
    }


def _build_chat_request_context(
    *,
    auth_context: AuthContext,
    request_payload: Mapping[str, object],
    user_message: str,
) -> dict[str, object]:
    context_payload = _mapping_list(request_payload.get("context"))
    state_payload = _mapping(request_payload.get("state"))
    forwarded_props = _mapping(request_payload.get("forwardedProps"))
    module_hint = _first_str(
        context_payload,
        state_payload,
        forwarded_props,
        keys=("module_hint", "moduleHint", "module"),
    )
    page = _first_str(context_payload, state_payload, forwarded_props, keys=("page", "route"))
    tab = _first_str(context_payload, state_payload, forwarded_props, keys=("tab",))
    artifact_id = _first_str(
        context_payload,
        state_payload,
        forwarded_props,
        keys=("artifact_id", "artifactId"),
    )
    share_token = _first_str(
        context_payload,
        state_payload,
        forwarded_props,
        keys=("share_token", "shareToken"),
    )
    task_status = _first_str(
        state_payload,
        forwarded_props,
        keys=("task_status", "taskState", "status"),
    )
    verification_status = _first_str(
        state_payload,
        forwarded_props,
        keys=("verification_status", "verificationStatus"),
    )
    verification_summary = _first_str(
        state_payload,
        forwarded_props,
        keys=("verification_summary", "verificationSummary"),
    )
    request_context: dict[str, object] = {
        "route_name": "copilot.main_chat",
        "thread_id": _string_or_none(request_payload.get("threadId")),
        "run_id": _string_or_none(request_payload.get("runId")),
        "company_id": auth_context.company_id,
        "actor_id": auth_context.actor_id,
        "role": auth_context.role.value,
        "channel": auth_context.channel.value,
        "module_hint": module_hint,
        "page": page,
        "tab": tab,
        "artifact_id": artifact_id,
        "share_token": share_token,
        "filters": _first_mapping(
            context_payload,
            state_payload,
            forwarded_props,
            keys=("filters",),
        ),
        "selected_ids": _first_list(
            context_payload,
            state_payload,
            forwarded_props,
            keys=("selected_ids", "selectedIds"),
        ),
        "file_ids": _collect_unique_strings(
            context_payload,
            state_payload,
            forwarded_props,
            keys=("file_ids", "fileIds"),
        ),
        "ticket_id": _first_str(
            context_payload,
            state_payload,
            forwarded_props,
            keys=("ticket_id", "ticketId"),
        ),
        "task_status": task_status,
        "verification_status": verification_status,
        "verification_summary": verification_summary,
        "user_query": user_message.strip(),
    }
    return {key: value for key, value in request_context.items() if _not_empty(value)}


def _read_recent_turns(scope: MemoryScope) -> tuple[dict[str, str], ...]:
    """读取当前 session 最近窗口，供下一轮 prompt continuity 使用。"""

    try:
        turns = read_working_set_payload(scope.session_root / "recent-turns.md")
    except Exception:
        return ()
    if not isinstance(turns, list):
        return ()
    normalized_turns: list[dict[str, str]] = []
    for turn in turns[-_MAX_PROMPT_RECENT_TURNS:]:
        if not isinstance(turn, Mapping):
            continue
        actor = _string_or_none(turn.get("actor"))
        summary = _string_or_none(turn.get("summary"))
        occurred_at = _string_or_none(turn.get("occurred_at"))
        if actor is None or summary is None:
            continue
        normalized_turn = {
            "actor": actor,
            "summary": summary,
        }
        if occurred_at is not None:
            normalized_turn["occurred_at"] = occurred_at
        normalized_turns.append(normalized_turn)
    return tuple(normalized_turns)


def _build_dialogue_continuity_hint(
    *,
    user_message: str,
    previous_recent_turns: Sequence[Mapping[str, str]],
    previous_session_memory: Mapping[str, object],
) -> dict[str, object] | None:
    """为短跟进输入补一层“先看上一轮 assistant”的解析提示。"""

    # 中文注释：PRD10 的“弱输入跳过 recall”只是不扫 topic，不代表会话连续性可以丢。
    # 这里把短确认/短应答识别成 dialogue hint，仅用于提示模型优先绑定上一轮
    # assistant 的澄清问题；它不会直接改业务状态，也不会替代真实 tool/action。
    if not _is_short_follow_up(user_message):
        return None
    previous_assistant_turn = _latest_assistant_turn(previous_recent_turns) or _string_or_none(
        previous_session_memory.get("last_assistant_summary")
    )
    if previous_assistant_turn is None:
        return None
    return {
        "input_kind": "short_follow_up",
        "interpret_against_previous_assistant_turn": True,
        "previous_assistant_turn": previous_assistant_turn,
    }


def _is_short_follow_up(text: str) -> bool:
    normalized = " ".join(text.split()).strip().lower()
    if not normalized:
        return False
    return normalized in _SHORT_FOLLOW_UP_INPUTS


def _latest_assistant_turn(turns: Sequence[Mapping[str, str]]) -> str | None:
    for turn in reversed(turns):
        if turn.get("actor") != "assistant":
            continue
        summary = turn.get("summary")
        if isinstance(summary, str) and summary.strip():
            return summary.strip()
    return None


def _build_chat_session_memory(
    *,
    previous: Mapping[str, object],
    request_context: Mapping[str, object],
    user_message: str,
    assistant_reply: str,
    recalled_hits: Sequence[TopicRecallHit],
    occurred_at: str,
) -> dict[str, object]:
    return {
        "route_name": "copilot.main_chat",
        "last_request_at": occurred_at,
        "last_user_query": user_message.strip(),
        "last_assistant_summary": _summarize_text(assistant_reply),
        "surfaced_topic_slugs": _merge_slug_lists(
            _string_list(previous.get("surfaced_topic_slugs")),
            [hit.slug for hit in recalled_hits],
        ),
        "latest_task_state": _coalesce(
            request_context.get("task_status"),
            previous.get("latest_task_state"),
        ),
        "latest_ticket_state": _coalesce(
            request_context.get("task_status"),
            previous.get("latest_ticket_state"),
        ),
        "next_required_action": _coalesce(
            request_context.get("next_required_action"),
            previous.get("next_required_action"),
        ),
        "pending_fields": _string_list(previous.get("pending_fields")),
        "module_l10_summaries": _mapping(previous.get("module_l10_summaries")),
        "last_submit_result": "accepted",
    }


def _build_action_request_context(
    *,
    auth_context: AuthContext,
    route_name: str,
    request_payload: Mapping[str, object],
    response_payload: Mapping[str, object],
    submit_result: str,
) -> dict[str, object]:
    response_ticket = _mapping(response_payload.get("ticket"))
    task_status = _coalesce(
        response_payload.get("task_state"),
        response_ticket.get("status"),
        response_payload.get("result_status"),
    )
    next_required_action = _coalesce(
        response_payload.get("required_action_type"),
        response_ticket.get("status"),
        response_payload.get("to_node"),
    )
    missing_items = _collect_unique_strings(
        request_payload,
        response_payload,
        response_ticket,
        keys=("missing_fields", "supplement_items"),
    )
    file_ids = _collect_unique_strings(
        request_payload,
        response_payload,
        response_ticket,
        keys=("evidence_source_file_ids", "file_ids", "fileIds"),
    )
    replacement_source_file_id = _string_or_none(request_payload.get("replacement_source_file_id"))
    if replacement_source_file_id and replacement_source_file_id not in file_ids:
        file_ids.append(replacement_source_file_id)
    source_file_id = _string_or_none(request_payload.get("source_file_id"))
    if source_file_id and source_file_id not in file_ids:
        file_ids.append(source_file_id)

    request_context = {
        "route_name": route_name,
        "submit_result": submit_result,
        "company_id": auth_context.company_id,
        "actor_id": auth_context.actor_id,
        "role": auth_context.role.value,
        "channel": auth_context.channel.value,
        "ticket_id": _coalesce(
            request_payload.get("ticket_id"),
            response_ticket.get("id"),
            response_payload.get("business_ref_id"),
        ),
        "job_id": _coalesce(request_payload.get("job_id"), response_payload.get("job_id")),
        "job_version": _coalesce(
            request_payload.get("job_version"),
            response_payload.get("job_version"),
        ),
        "message_version": _coalesce(
            request_payload.get("message_version"),
            response_payload.get("message_version"),
        ),
        "card_action_type": _resolve_card_action_type(route_name, request_payload),
        "card_instance_id": _coalesce(
            request_payload.get("job_item_id"),
            response_payload.get("current_job_item_id"),
        ),
        "action_token_status": submit_result,
        "selected_option_id": _coalesce(
            request_payload.get("employee_decision"),
            request_payload.get("action_type"),
        ),
        "selected_option_ids": _collect_unique_strings(
            request_payload,
            keys=("selected_option_ids", "selected_option_ids[]"),
        ),
        "text_value_summary": _summarize_text(
            _string_or_none(
                _coalesce(
                    request_payload.get("feedback_note"),
                    request_payload.get("comment"),
                    request_payload.get("invalid_reason"),
                )
            )
            or ""
        ),
        "missing_items": missing_items,
        "file_ids": file_ids,
        "file_count": len(file_ids),
        "task_status": task_status,
        "verification_status": _coalesce(
            response_payload.get("verification_status"),
            request_payload.get("verification_status"),
        ),
        "verification_summary": _coalesce(
            response_payload.get("message"),
            response_payload.get("stale_reason"),
            response_payload.get("reason_code"),
        ),
        "next_required_action": next_required_action,
        "latest_ticket_state": task_status,
        "stale_reason": _coalesce(
            response_payload.get("stale_reason"),
            response_payload.get("reason_code"),
        ),
    }
    return {key: value for key, value in request_context.items() if _not_empty(value)}


def _build_action_session_memory(
    *,
    previous: Mapping[str, object],
    action_context: Mapping[str, object],
    occurred_at: str,
) -> dict[str, object]:
    latest_action = (
        action_context.get("card_action_type")
        if action_context.get("submit_result") == "accepted"
        else previous.get("latest_approval_action")
    )
    latest_ticket_state = (
        action_context.get("latest_ticket_state")
        if action_context.get("submit_result") == "accepted"
        else previous.get("latest_ticket_state")
    )
    next_required_action = (
        action_context.get("next_required_action")
        if action_context.get("submit_result") == "accepted"
        else previous.get("next_required_action")
    )
    module_l10_summaries = _mapping(previous.get("module_l10_summaries"))
    module_summary = summary_from_action_context(action_context)
    if module_summary is not None:
        module_hint, summary = module_summary
        module_l10_summaries[module_hint] = summary
    return {
        "route_name": action_context.get("route_name"),
        "last_request_at": occurred_at,
        "last_submit_result": action_context.get("submit_result"),
        "latest_approval_action": latest_action,
        "latest_actor": _string_or_none(action_context.get("actor_id")),
        "latest_ticket_state": latest_ticket_state,
        "latest_task_state": _coalesce(
            action_context.get("task_status"),
            previous.get("latest_task_state"),
        ),
        "next_required_action": next_required_action,
        "pending_fields": _string_list(
            action_context.get("missing_items") or previous.get("pending_fields")
        ),
        "surfaced_topic_slugs": _string_list(previous.get("surfaced_topic_slugs")),
        "module_l10_summaries": module_l10_summaries,
    }


def _action_recent_actor(channel: Channel) -> str:
    return "team_bot" if channel is Channel.TEAM_BOT else channel.value


def _build_action_recent_turn_summary(action_context: Mapping[str, object]) -> str:
    action = _string_or_none(action_context.get("card_action_type")) or "action"
    ticket_or_job = _coalesce(action_context.get("ticket_id"), action_context.get("job_id"))
    state = _string_or_none(action_context.get("latest_ticket_state"))
    parts = [f"{action} accepted"]
    if ticket_or_job:
        parts.append(f"target={ticket_or_job}")
    if state:
        parts.append(f"state={state}")
    return " | ".join(parts)


def _resolve_card_action_type(route_name: str, request_payload: Mapping[str, object]) -> str:
    if route_name == "ocr.employee_team_action":
        return _string_or_none(request_payload.get("action_type")) or "employee_team_action"
    route_action_map = {
        "ocr.parse_invoice": "parse_invoice",
        "ocr.confirm_fields": "confirm_fields",
        "ocr.mark_invalid": "mark_invalid",
        "approval.submit": "approval.submit",
        "approval.supplement": "approval.supplement",
        "approval.approve": "approval.approve",
        "approval.reject": "approval.reject",
        "approval.return": "approval.return",
        "approval.close": "approval.close",
    }
    return route_action_map.get(route_name, route_name)


def _read_object_payload(scope: MemoryScope, filename: str) -> dict[str, object]:
    path = scope.session_root / filename
    try:
        payload = read_working_set_payload(path)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _merge_slug_lists(existing: Sequence[str], new_items: Sequence[str]) -> list[str]:
    merged: list[str] = []
    for slug in [*existing, *new_items]:
        normalized_slug = str(slug).strip()
        if not normalized_slug or normalized_slug in merged:
            continue
        merged.append(normalized_slug)
    return merged[-_MAX_SESSION_SURFACED_TOPICS:]


def _summarize_text(text: str) -> str:
    normalized = " ".join(text.split()).strip()
    if len(normalized) <= _MAX_SUMMARY_LENGTH:
        return normalized
    return normalized[:_MAX_SUMMARY_LENGTH].rstrip() + "..."


def _mapping(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _mapping_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _first_str(*sources: object, keys: Sequence[str]) -> str | None:
    for mapping in _iter_candidate_mappings(*sources):
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _first_mapping(*sources: object, keys: Sequence[str]) -> dict[str, object] | None:
    for mapping in _iter_candidate_mappings(*sources):
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, Mapping):
                return dict(value)
    return None


def _first_list(*sources: object, keys: Sequence[str]) -> list[str]:
    for mapping in _iter_candidate_mappings(*sources):
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
                normalized = [str(item).strip() for item in value if str(item).strip()]
                if normalized:
                    return normalized
    return []


def _collect_unique_strings(*sources: object, keys: Sequence[str]) -> list[str]:
    collected: list[str] = []
    for mapping in _iter_candidate_mappings(*sources):
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, str) and value.strip() and value.strip() not in collected:
                collected.append(value.strip())
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
                for item in value:
                    normalized_item = str(item).strip()
                    if normalized_item and normalized_item not in collected:
                        collected.append(normalized_item)
    return collected


def _iter_candidate_mappings(*sources: object) -> Iterator[dict[str, object]]:
    for source in sources:
        if isinstance(source, Mapping):
            yield dict(source)
            continue
        if isinstance(source, Sequence) and not isinstance(source, (str, bytes, bytearray)):
            for item in source:
                if isinstance(item, Mapping):
                    yield dict(item)


def _string_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _coalesce(*values: object) -> object | None:
    for value in values:
        if _not_empty(value):
            return value
    return None


def _not_empty(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return bool(value)
    return True


def _utc_now_isoformat() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
