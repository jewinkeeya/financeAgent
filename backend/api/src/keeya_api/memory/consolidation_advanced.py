"""PRD10 高阶 consolidation helper。

本模块补齐企业级 memory consolidation 的高阶整理能力：
1. 从跨 session 重复出现的稳定用户信号，自动晋升 generic topic；
2. 把 topic 文本中的相对时间改写为绝对日期/绝对月份，降低长期语义漂移；
3. 对已知可判定的冲突 topic 做确定性收敛，保留最新 active 版本并归档旧版本。

这里仍坚持 deterministic / fail-closed 边界：
- 不用 LLM 猜测稳定事实；
- 不改业务数据库；
- 不跨 company 目录整理；
- 只处理当前阶段能明确判定的 topic 类型和文本模式。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from keeya_api.memory.chat_topic_promotion import (
    ChatTopicCandidate,
    extract_generic_chat_topic_candidates,
    upsert_generic_chat_topic_candidate,
)
from keeya_api.memory.files import read_working_set_payload
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import parse_topic_file
from keeya_api.utils.text import normalize_text

_FRONTMATTER_DELIMITER = "---\n"
_FRONTMATTER_STATUS_RE = re.compile(r"^(status:\s*)([^\n]+)$", re.MULTILINE)
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b")
_EN_RELATIVE_DATE_RULES = (
    (re.compile(r"\bthis month\b", re.IGNORECASE), "month", 0),
    (re.compile(r"\bnext month\b", re.IGNORECASE), "month", 1),
    (re.compile(r"\blast month\b", re.IGNORECASE), "month", -1),
    (re.compile(r"\btoday\b", re.IGNORECASE), "day", 0),
    (re.compile(r"\btomorrow\b", re.IGNORECASE), "day", 1),
    (re.compile(r"\byesterday\b", re.IGNORECASE), "day", -1),
    (re.compile(r"\bthis year\b", re.IGNORECASE), "year", 0),
    (re.compile(r"\bnext year\b", re.IGNORECASE), "year", 1),
    (re.compile(r"\blast year\b", re.IGNORECASE), "year", -1),
)
_ZH_RELATIVE_DATE_RULES = (
    (re.compile(r"这个月|本月"), "month", 0),
    (re.compile(r"下个月|下月"), "month", 1),
    (re.compile(r"上个月|上月"), "month", -1),
    (re.compile(r"今天"), "day", 0),
    (re.compile(r"明天"), "day", 1),
    (re.compile(r"昨天"), "day", -1),
    (re.compile(r"今年"), "year", 0),
    (re.compile(r"明年"), "year", 1),
    (re.compile(r"去年"), "year", -1),
)
_PROJECT_TEMPORAL_NOISE_RE = re.compile(
    r"\b(?:THIS MONTH|NEXT MONTH|LAST MONTH|TODAY|TOMORROW|YESTERDAY|THIS YEAR|"
    r"NEXT YEAR|LAST YEAR)\b|"
    r"这个月|本月|下个月|下月|上个月|上月|今天|明天|昨天|今年|明年|去年",
    re.IGNORECASE,
)


@dataclass(slots=True)
class _SessionSignalObservation:
    """单条跨 session 稳定信号的聚合视图。"""

    candidate: ChatTopicCandidate
    session_roots: set[str]
    latest_occurred_at: str


def promote_repeated_session_signals(scope: MemoryScope) -> int:
    """把跨多个 session 重复出现的稳定用户信号晋升为 generic topic。

    当前阶段只消费 generic 候选：
    - feedback
    - project
    - user

    这样既能补齐 PRD10 所说的“从 session 中反复出现的稳定事实提升为中期 topic”，
    又不绕过 rule / OCR memory 的既有显式写入边界。
    """

    observations: dict[tuple[str, str], _SessionSignalObservation] = {}
    for session_root in _iter_company_session_roots(scope):
        for signal_text, occurred_at in _iter_session_signal_texts(session_root):
            for candidate in extract_generic_chat_topic_candidates(signal_text):
                identity = (candidate.topic_type, candidate.slug)
                observation = observations.get(identity)
                if observation is None:
                    observations[identity] = _SessionSignalObservation(
                        candidate=candidate,
                        session_roots={str(session_root)},
                        latest_occurred_at=occurred_at,
                    )
                    continue
                observation.session_roots.add(str(session_root))
                if _updated_at_sort_key(occurred_at) >= _updated_at_sort_key(
                    observation.latest_occurred_at
                ):
                    observation.candidate = candidate
                    observation.latest_occurred_at = occurred_at

    promoted_count = 0
    for identity in sorted(observations):
        observation = observations[identity]
        if len(observation.session_roots) < 2:
            continue
        upsert_generic_chat_topic_candidate(
            scope=scope,
            candidate=observation.candidate,
            actor_id="memory_scheduler",
            source_channel="system",
            occurred_at=observation.latest_occurred_at,
        )
        promoted_count += 1
    return promoted_count


def normalize_relative_dates_in_topics(scope: MemoryScope) -> int:
    """把 active topic 中的相对时间改写为绝对日期/绝对月份。"""

    normalized_count = 0
    for path in sorted(scope.topics_root.rglob("*.md")):
        metadata, body = parse_topic_file(path)
        if not metadata:
            continue
        if _metadata_str(metadata, "status", default="active") != "active":
            continue
        anchor = _resolve_topic_anchor_datetime(path, metadata)
        original_description = _metadata_str(metadata, "description") or ""
        normalized_description = _normalize_relative_time_text(original_description, anchor=anchor)
        normalized_body = _normalize_relative_time_text(body, anchor=anchor)
        if normalized_description == original_description and normalized_body == body:
            continue
        updated_metadata = dict(metadata)
        updated_metadata["description"] = normalized_description
        _write_topic_file(path, metadata=updated_metadata, body=normalized_body)
        normalized_count += 1
    return normalized_count


def archive_conflicting_topics(scope: MemoryScope) -> int:
    """对当前阶段可确定识别的冲突 topic 做收敛。"""

    groups: dict[
        tuple[str, ...],
        list[tuple[Path, dict[str, str | list[str]], str]],
    ] = defaultdict(list)
    for directory_name in ("feedback", "project"):
        for path in sorted((scope.topics_root / directory_name).glob("*.md")):
            metadata, body = parse_topic_file(path)
            if _metadata_str(metadata, "status", default="active") != "active":
                continue
            identity = _conflict_identity(
                directory_name=directory_name,
                path=path,
                metadata=metadata,
                body=body,
            )
            if identity is None:
                continue
            groups[identity].append((path, metadata, body))

    archived_count = 0
    for candidates in groups.values():
        if len(candidates) < 2:
            continue
        sorted_candidates = sorted(
            candidates,
            key=lambda item: (
                _updated_at_sort_key(item[1].get("updated_at")),
                item[0].stat().st_mtime,
                item[0].stem,
            ),
            reverse=True,
        )
        for path, _metadata, _body in sorted_candidates[1:]:
            _archive_topic_in_place(path)
            archived_count += 1
    return archived_count


def _iter_company_session_roots(scope: MemoryScope) -> Iterable[Path]:
    """迭代当前企业下已存在 recent-turns 的 session 目录。"""

    for recent_turns_path in sorted(scope.company_root.glob("sessions/*/*/recent-turns.md")):
        yield recent_turns_path.parent


def _iter_session_signal_texts(session_root: Path) -> Iterable[tuple[str, str]]:
    """抽取单个 session 可用于 consolidation 晋升的稳定文本信号。"""

    emitted_keys: set[tuple[str, str]] = set()
    recent_turns_payload = _read_payload_as_list(session_root / "recent-turns.md")
    for turn in recent_turns_payload:
        if not isinstance(turn, Mapping):
            continue
        if str(turn.get("actor", "")).strip() != "user":
            continue
        summary = str(turn.get("summary", "")).strip()
        occurred_at = str(turn.get("occurred_at", "")).strip()
        if not summary:
            continue
        signal_key = ("recent_turn", summary)
        if signal_key in emitted_keys:
            continue
        emitted_keys.add(signal_key)
        yield summary, occurred_at or "1970-01-01T00:00:00Z"

    session_memory_payload = _read_payload_as_mapping(session_root / "session-memory.md")
    last_user_query = str(session_memory_payload.get("last_user_query", "")).strip()
    last_request_at = str(session_memory_payload.get("last_request_at", "")).strip()
    if last_user_query:
        signal_key = ("session_memory", last_user_query)
        if signal_key not in emitted_keys:
            yield last_user_query, last_request_at or "1970-01-01T00:00:00Z"


def _read_payload_as_list(path: Path) -> list[object]:
    try:
        payload = read_working_set_payload(path)
    except Exception:
        return []
    return payload if isinstance(payload, list) else []


def _read_payload_as_mapping(path: Path) -> Mapping[str, object]:
    try:
        payload = read_working_set_payload(path)
    except Exception:
        return {}
    return payload if isinstance(payload, Mapping) else {}


def _resolve_topic_anchor_datetime(
    path: Path,
    metadata: Mapping[str, str | list[str]],
) -> datetime:
    updated_at = metadata.get("updated_at")
    if isinstance(updated_at, str):
        try:
            return datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def _normalize_relative_time_text(value: str, *, anchor: datetime) -> str:
    updated_value = value
    for pattern, unit, delta in [*_EN_RELATIVE_DATE_RULES, *_ZH_RELATIVE_DATE_RULES]:
        updated_value = pattern.sub(
            lambda _match, *, replacement_unit=unit, replacement_delta=delta: (
                _absolute_time_replacement(
                    anchor=anchor,
                    unit=replacement_unit,
                    delta=replacement_delta,
                )
            ),
            updated_value,
        )
    return updated_value


def _absolute_time_replacement(*, anchor: datetime, unit: str, delta: int) -> str:
    normalized_anchor = anchor if anchor.tzinfo is not None else anchor.replace(tzinfo=UTC)
    if unit == "day":
        return (normalized_anchor + timedelta(days=delta)).date().isoformat()
    if unit == "month":
        year, month = _shift_month(normalized_anchor.year, normalized_anchor.month, delta)
        return f"{year:04d}-{month:02d}"
    if unit == "year":
        return str(normalized_anchor.year + delta)
    raise ValueError(f"unsupported relative time unit: {unit}")


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    month_index = (year * 12) + (month - 1) + delta
    shifted_year = month_index // 12
    shifted_month = (month_index % 12) + 1
    return shifted_year, shifted_month


def _conflict_identity(
    *,
    directory_name: str,
    path: Path,
    metadata: Mapping[str, str | list[str]],
    body: str,
) -> tuple[str, ...] | None:
    if directory_name == "feedback":
        return _feedback_conflict_identity(path.stem)
    if directory_name == "project":
        subject = _project_conflict_subject(metadata=metadata, body=body)
        if not subject:
            return None
        return ("project", subject)
    return None


def _feedback_conflict_identity(slug: str) -> tuple[str, ...] | None:
    conflict_groups = {
        "respond-in-chinese": ("feedback", "response_language"),
        "respond-in-english": ("feedback", "response_language"),
        "terse-answer-preference": ("feedback", "response_verbosity"),
        "detailed-answer-preference": ("feedback", "response_verbosity"),
        "no-trailing-summary": ("feedback", "reply_summary_style"),
        "always-include-summary": ("feedback", "reply_summary_style"),
    }
    return conflict_groups.get(slug)


def _project_conflict_subject(
    *,
    metadata: Mapping[str, str | list[str]],
    body: str,
) -> str:
    first_body_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
    candidate_text = first_body_line or (_metadata_str(metadata, "description") or "")
    without_relative_markers = _PROJECT_TEMPORAL_NOISE_RE.sub(" ", candidate_text)
    without_absolute_dates = _ISO_DATE_RE.sub(" ", without_relative_markers)
    return normalize_text(without_absolute_dates)


def _archive_topic_in_place(path: Path) -> None:
    contents = path.read_text(encoding="utf-8")
    if not contents.startswith(_FRONTMATTER_DELIMITER):
        return
    parts = contents.split(_FRONTMATTER_DELIMITER, maxsplit=2)
    if len(parts) != 3:
        return
    _, frontmatter_block, suffix = parts
    updated_frontmatter, replacements = _FRONTMATTER_STATUS_RE.subn(
        r"\g<1>archived",
        frontmatter_block,
        count=1,
    )
    if replacements != 1:
        return
    path.write_text(
        f"{_FRONTMATTER_DELIMITER}{updated_frontmatter}{_FRONTMATTER_DELIMITER}{suffix}",
        encoding="utf-8",
    )


def _write_topic_file(
    path: Path,
    *,
    metadata: Mapping[str, str | list[str]],
    body: str,
) -> None:
    lines = ["---"]
    for key, value in metadata.items():
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {item}")
            continue
        lines.append(f"{key}: {value}")
    lines.extend(["---", "", body.rstrip(), ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def _metadata_str(
    metadata: Mapping[str, str | list[str]],
    key: str,
    *,
    default: str | None = None,
) -> str | None:
    value = metadata.get(key)
    if isinstance(value, list):
        return default
    if value is None:
        return default
    return str(value)


def _updated_at_sort_key(raw_value: object) -> datetime:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return datetime.fromtimestamp(0, tz=UTC)
    try:
        return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.fromtimestamp(0, tz=UTC)
