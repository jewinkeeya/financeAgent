"""session history summaries 衍生层。

本模块补齐 PRD10 中 `L2.5 history` 的最小可控实现：
1. 把每个 session 的 working set 折叠成一份稳定、可审计的摘要文件；
2. 只在显式“之前 / 上次 / 类似案例”类问题上做历史召回；
3. 召回结果只返回压缩摘要，不回灌完整聊天记录，控制 prompt 成本和抖动风险。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from keeya_api.memory.files import read_working_set_payload, write_working_set_payload
from keeya_api.memory.scope import MemoryScope

_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]{1,}")
_HISTORY_HINT_RE = re.compile(
    r"之前|以前|上次|历史|类似|曾经|怎么处理过|history|previous|before|earlier|similar",
    re.IGNORECASE,
)
_GENERIC_HISTORY_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "之前",
        "以前",
        "上次",
        "历史",
        "类似",
        "曾经",
        "怎么",
        "如何",
        "处理",
        "的",
        "么",
        "吗",
        "what",
        "how",
        "history",
        "previous",
        "before",
        "earlier",
        "similar",
        "case",
    }
)
_MAX_HISTORY_RECENT_TURNS: Final[int] = 4


@dataclass(frozen=True, slots=True)
class SessionHistoryHit:
    """供 prompt 注入使用的 session history 命中结果。"""

    session_channel: str
    session_directory: str
    last_request_at: str
    summary: str
    last_user_query: str | None
    last_assistant_summary: str | None
    score: int


def refresh_session_history_summary(scope: MemoryScope) -> bool:
    """为单个 session 重建历史摘要文件。"""

    session_memory = _read_mapping_payload(scope.session_root / "session-memory.md")
    recent_turns = _read_recent_turns(scope.session_root / "recent-turns.md")
    # 中文注释：空 session 不写历史摘要，避免把没有实际内容的占位目录也纳入
    # 历史 recall 候选，导致“之前怎么处理”的查询被无意义的空会话污染。
    if not session_memory and not recent_turns:
        return False
    history_payload = _build_history_payload(
        scope=scope,
        session_memory=session_memory,
        recent_turns=recent_turns,
    )
    history_path = _session_history_path(scope)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    write_working_set_payload(
        history_path,
        title="Session History Summary",
        payload=history_payload,
    )
    return True


def refresh_company_session_history_summaries(scope: MemoryScope) -> int:
    """为当前企业下已有 session 批量回填历史摘要。"""

    refreshed_count = 0
    for recent_turns_path in sorted(scope.company_root.glob("sessions/*/*/recent-turns.md")):
        session_root = recent_turns_path.parent
        session_scope = MemoryScope(
            root=scope.root,
            company_id=scope.company_id,
            actor_id=scope.actor_id,
            role=scope.role,
            channel=session_root.parent.name,
            session_id_raw=session_root.name,
            share_scope_key=scope.share_scope_key,
            scope_key=scope.scope_key,
            scope_digest=scope.scope_digest,
            company_root=scope.company_root,
            topics_root=scope.topics_root,
            sessions_root=session_root.parent,
            session_root=session_root,
        )
        if refresh_session_history_summary(session_scope):
            refreshed_count += 1
    return refreshed_count


def recall_session_histories(
    scope: MemoryScope,
    *,
    query: str,
    top_k: int,
) -> list[SessionHistoryHit]:
    """仅在显式历史型问题上召回少量 session 摘要。"""

    if not _is_history_query(query):
        return []
    query_tokens = _content_tokens(query)
    candidates: list[SessionHistoryHit] = []
    for history_path in sorted(_history_root(scope).glob("*/*.md")):
        payload = _read_mapping_payload(history_path)
        session_directory = str(payload.get("session_directory") or "")
        if not session_directory or session_directory == scope.session_root.name:
            continue
        summary = str(payload.get("summary") or "").strip()
        score = _score_history_payload(payload, query_tokens=query_tokens)
        if score <= 0:
            continue
        candidates.append(
            SessionHistoryHit(
                session_channel=str(payload.get("session_channel") or history_path.parent.name),
                session_directory=session_directory,
                last_request_at=str(payload.get("last_request_at") or "1970-01-01T00:00:00Z"),
                summary=summary,
                last_user_query=_optional_str(payload.get("last_user_query")),
                last_assistant_summary=_optional_str(payload.get("last_assistant_summary")),
                score=score,
            )
        )
    return sorted(
        candidates,
        key=lambda item: (
            _updated_at_sort_key(item.last_request_at),
            item.score,
            item.session_directory,
        ),
        reverse=True,
    )[:top_k]


def _build_history_payload(
    *,
    scope: MemoryScope,
    session_memory: Mapping[str, object],
    recent_turns: list[dict[str, str]],
) -> dict[str, object]:
    trimmed_recent_turns = recent_turns[-_MAX_HISTORY_RECENT_TURNS:]
    last_user_query = _optional_str(session_memory.get("last_user_query"))
    last_assistant_summary = _optional_str(session_memory.get("last_assistant_summary"))
    latest_task_state = _optional_str(session_memory.get("latest_task_state"))
    latest_ticket_state = _optional_str(session_memory.get("latest_ticket_state"))
    next_required_action = _optional_str(session_memory.get("next_required_action"))
    pending_fields = _string_list(session_memory.get("pending_fields"))
    summary_parts = [
        value
        for value in (
            last_user_query,
            last_assistant_summary,
            latest_task_state,
            latest_ticket_state,
            next_required_action,
            " ".join(turn["summary"] for turn in trimmed_recent_turns if turn.get("summary")),
        )
        if value
    ]
    return {
        "session_channel": scope.channel,
        "session_directory": scope.session_root.name,
        "last_request_at": _optional_str(session_memory.get("last_request_at"))
        or _latest_recent_turn_at(trimmed_recent_turns),
        "last_user_query": last_user_query,
        "last_assistant_summary": last_assistant_summary,
        "latest_task_state": latest_task_state,
        "latest_ticket_state": latest_ticket_state,
        "next_required_action": next_required_action,
        "pending_fields": pending_fields,
        "recent_turns": trimmed_recent_turns,
        "summary": " | ".join(summary_parts),
    }


def _session_history_path(scope: MemoryScope) -> Path:
    return _history_root(scope) / scope.channel / f"{scope.session_root.name}.md"


def _history_root(scope: MemoryScope) -> Path:
    return scope.company_root / "history" / "session-summaries"


def _read_mapping_payload(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    try:
        payload = read_working_set_payload(path)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _read_recent_turns(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    try:
        payload = read_working_set_payload(path)
    except Exception:
        return []
    if not isinstance(payload, list):
        return []
    turns: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        turns.append(
            {
                "actor": str(item.get("actor") or ""),
                "summary": str(item.get("summary") or ""),
                "occurred_at": str(item.get("occurred_at") or ""),
            }
        )
    return turns


def _is_history_query(query: str) -> bool:
    return _HISTORY_HINT_RE.search(query) is not None


def _content_tokens(query: str) -> list[str]:
    tokens = [token.lower() for token in _TOKEN_PATTERN.findall(query) if token.strip()]
    filtered_tokens = [token for token in tokens if token not in _GENERIC_HISTORY_TOKENS]
    # 中文注释：如果用户问的是泛化“之前怎么处理”，此时没有实体 token 可打分。
    # 这里返回空列表，后续 recall 会退化成“按最近历史摘要兜底”，仍然只拿少量结果。
    return filtered_tokens


def _score_history_payload(
    payload: Mapping[str, object],
    *,
    query_tokens: list[str],
) -> int:
    searchable_parts = [
        str(payload.get("summary") or "").lower(),
        str(payload.get("last_user_query") or "").lower(),
        str(payload.get("last_assistant_summary") or "").lower(),
        " ".join(_string_list(payload.get("pending_fields"))).lower(),
    ]
    if not query_tokens:
        return 1 if any(part.strip() for part in searchable_parts) else 0
    score = 0
    for token in query_tokens:
        for index, searchable_part in enumerate(searchable_parts):
            if token not in searchable_part:
                continue
            if index == 0:
                score += 8
            elif index == 1:
                score += 6
            elif index == 2:
                score += 5
            else:
                score += 3
    return score


def _latest_recent_turn_at(recent_turns: list[dict[str, str]]) -> str:
    timestamps = [turn.get("occurred_at", "") for turn in recent_turns if turn.get("occurred_at")]
    return max(timestamps, default="1970-01-01T00:00:00Z")


def _optional_str(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    value = str(raw_value).strip()
    return value or None


def _string_list(raw_value: object) -> list[str]:
    if not isinstance(raw_value, list):
        return []
    return [str(item).strip() for item in raw_value if str(item).strip()]


def _updated_at_sort_key(raw_value: str) -> datetime:
    try:
        return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
