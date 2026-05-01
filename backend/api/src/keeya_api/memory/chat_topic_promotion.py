"""主聊天 turn 的中期记忆晋升工具。

本模块实现 PRD10 当前需要补齐的最小“通用中期记忆晋升链路”：
1. 只消费主聊天里显式、可审计的稳定信号，不做开放式 LLM 自由提取；
2. 当前先支持 `feedback / project / user / rule` 四类 topic；
3. 规则类 topic 仍复用既有 `upsert_rule_topic()`，保持分类飞轮与 recall 的
   既有语义不分叉；
4. 其它通用 topic 使用文件级 upsert，并同步刷新 `MEMORY.md` 对应 section。

这里故意把规则收得很窄：只有显式偏好、显式项目约束、显式自我画像和
“以后默认归到 PCG” 这类稳定规则才会晋升，避免把普通闲聊或临时状态误写进
长期 topic。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.rule_topics import upsert_rule_topic
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import parse_topic_file
from keeya_api.utils.text import normalize_text
from keeya_contracts.auth import AuthContext

_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)
_NON_SLUG_CHARS_RE = re.compile(r"[^a-z0-9]+")
_WEAK_INPUTS = {"ok", "okay", "continue", "继续", "好的", "收到", "hi", "hello", "嗯"}
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_PROJECT_MARKERS = ("本项目", "当前项目", "这个项目", "我们项目", "项目里", "项目中")
_PROJECT_CONSTRAINT_MARKERS = (
    "必须",
    "只能",
    "统一",
    "不要",
    "不能",
    "禁止",
    "只允许",
    "default",
    "freeze",
    "release",
    "截止",
)
_ROLE_KEYWORDS = (
    "数据科学家",
    "会计",
    "财务",
    "工程师",
    "开发",
    "产品",
    "审计",
    "designer",
    "engineer",
    "finance",
    "accountant",
    "analyst",
    "manager",
)
_USER_BACKGROUND_RE = re.compile(
    r"(?:我是|I am|I'm)\s*(?P<identity>[^，。；！？!?]{2,40})",
    re.IGNORECASE,
)
_RULE_PATTERNS = (
    re.compile(
        r"(?:以后|之后|今后|默认|固定|统一)\s*(?:把|将)?\s*"
        r"(?P<counterparty>[A-Za-z0-9\u4e00-\u9fff &._/-]{2,40}?)\s*"
        r"(?:默认|固定|统一)?\s*(?:归类到|归到|记到|映射到)\s*PCG\s*(?P<pcg>\d{3,6})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:always|default)\s+(?:map|classify)\s+"
        r"(?P<counterparty>[A-Za-z0-9 &._/-]{2,40}?)\s+"
        r"(?:to|into)\s+PCG\s*(?P<pcg>\d{3,6})",
        re.IGNORECASE,
    ),
)
_WEAK_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")


@dataclass(frozen=True, slots=True)
class ChatTopicCandidate:
    """聊天 turn 中提取出的确定性 topic 候选。"""

    topic_type: str
    directory_name: str
    slug: str
    name: str
    description: str
    body: str
    tags: tuple[str, ...]
    source: str = "user"


@dataclass(frozen=True, slots=True)
class ChatTopicPromotionResult:
    """单条聊天 topic 晋升结果，供调用方与测试稳定观察。"""

    topic_type: str
    slug: str
    status: str


def extract_generic_chat_topic_candidates(user_message: str) -> tuple[ChatTopicCandidate, ...]:
    """提取可安全复用的 generic 聊天 topic 候选。

    中文注释：
    1. consolidation 需要从跨 session 的重复用户信号里做二次晋升，但不能重新发明
       一套与主聊天不同的候选提取规则；
    2. 这里公开 feedback / project / user 三类 generic 候选提取，复用与
       主聊天一致的 deterministic heuristics；
    3. `rule` 仍不通过这个 helper 暴露，因为 rule 晋升继续受显式模块 hint 与
       `memory.rule_write` 边界保护。
    """

    candidate_by_identity: dict[tuple[str, str], ChatTopicCandidate] = {}
    for candidate in (
        [
            *_extract_feedback_candidates(user_message),
            *_extract_project_candidates(user_message),
            *_extract_user_candidates(user_message),
        ]
    ):
        candidate_by_identity[(candidate.topic_type, candidate.slug)] = candidate
    return tuple(candidate_by_identity.values())


def upsert_generic_chat_topic_candidate(
    *,
    scope: MemoryScope,
    candidate: ChatTopicCandidate,
    actor_id: str,
    source_channel: str,
    occurred_at: str,
) -> None:
    """把单条 generic 聊天 topic 候选落成企业级 topic 文件。"""

    _upsert_generic_topic(
        scope=scope,
        candidate=candidate,
        actor_id=actor_id,
        source_channel=source_channel,
        occurred_at=occurred_at,
    )


def promote_chat_turn_topics(
    *,
    auth_context: AuthContext,
    scope: MemoryScope,
    user_message: str,
    request_context: Mapping[str, object],
    occurred_at: str,
) -> tuple[ChatTopicPromotionResult, ...]:
    """把单轮主聊天中的显式稳定信号晋升为 company-scoped topics。

    这里按 PRD10 做三道闸：
    1. share/reviewer working set 不参与自动晋升，避免分享态把裁剪上下文反写成长期事实；
    2. 弱语义 turn 不晋升，避免“ok/继续”一类噪音污染 topic 池；
    3. `rule` topic 仍要求当前 actor 具备 `memory.rule_write`，不绕过既有权限边界。
    """

    if auth_context.share_scope is not None:
        return ()
    if _is_weak_turn(user_message):
        return ()

    ensure_memory_workspace(scope)
    results: list[ChatTopicPromotionResult] = []
    candidate_by_identity: dict[tuple[str, str], ChatTopicCandidate] = {}
    for candidate in _extract_candidates(
        auth_context=auth_context,
        user_message=user_message,
        request_context=request_context,
    ):
        candidate_by_identity[(candidate.topic_type, candidate.slug)] = candidate

    for candidate in candidate_by_identity.values():
        if candidate.topic_type == "rule":
            counterparty = _extract_rule_counterparty(candidate.body)
            pcg_code = _extract_rule_pcg_code(candidate.body)
            upsert_rule_topic(
                scope,
                counterparty_name=counterparty,
                industry_type=None,
                pcg_code=pcg_code,
                reasoning=user_message.strip(),
                actor_id=auth_context.actor_id,
                source_channel=auth_context.channel.value,
                confidence=1.0,
                apply_to_future=True,
                source=candidate.source,
            )
            results.append(
                ChatTopicPromotionResult(
                    topic_type="rule",
                    slug=candidate.slug,
                    status="upserted",
                )
            )
            continue

        upsert_generic_chat_topic_candidate(
            scope=scope,
            candidate=candidate,
            actor_id=auth_context.actor_id,
            source_channel=auth_context.channel.value,
            occurred_at=occurred_at,
        )
        results.append(
            ChatTopicPromotionResult(
                topic_type=candidate.topic_type,
                slug=candidate.slug,
                status="upserted",
            )
        )

    return tuple(results)


def _extract_candidates(
    *,
    auth_context: AuthContext,
    user_message: str,
    request_context: Mapping[str, object],
) -> list[ChatTopicCandidate]:
    candidates: list[ChatTopicCandidate] = []
    candidates.extend(_extract_feedback_candidates(user_message))
    candidates.extend(_extract_project_candidates(user_message))
    candidates.extend(_extract_user_candidates(user_message))

    if "memory.rule_write" in auth_context.allowed_actions:
        module_hint = str(request_context.get("module_hint") or "").strip().lower()
        candidates.extend(
            _extract_rule_candidates(
                user_message,
                only_when_classification_hint=module_hint not in {"", "classification"},
            )
        )
    return candidates


def _extract_feedback_candidates(user_message: str) -> list[ChatTopicCandidate]:
    candidates: list[ChatTopicCandidate] = []
    if _mentions_chinese_response_preference(user_message):
        candidates.append(
            ChatTopicCandidate(
                topic_type="feedback",
                directory_name="feedback",
                slug="respond-in-chinese",
                name="Chinese response preference",
                description="User prefers Chinese responses",
                body=(
                    "Rule: Respond in Chinese for normal collaboration turns.\n"
                    "Why: The user explicitly requested Chinese answers in chat.\n"
                    "How to apply: Default to Chinese unless a later active topic overrides it."
                ),
                tags=("feedback", "language", "chinese", "chat_promoted"),
            )
        )
    if _mentions_terse_answer_preference(user_message):
        candidates.append(
            ChatTopicCandidate(
                topic_type="feedback",
                directory_name="feedback",
                slug="terse-answer-preference",
                name="Terse answer preference",
                description="User prefers concise answers",
                body=(
                    "Rule: Keep routine answers concise.\n"
                    "Why: The user explicitly asked for concise chat replies.\n"
                    "How to apply: Lead with outcome and avoid unnecessary explanation by default."
                ),
                tags=("feedback", "style", "concise", "chat_promoted"),
            )
        )
    if _mentions_no_trailing_summary_preference(user_message):
        candidates.append(
            ChatTopicCandidate(
                topic_type="feedback",
                directory_name="feedback",
                slug="no-trailing-summary",
                name="No trailing summary preference",
                description="Skip trailing summary recaps in normal replies",
                body=(
                    "Rule: Skip end-of-message summaries in routine collaboration turns.\n"
                    "Why: The user explicitly asked to avoid recap-style endings.\n"
                    "How to apply: Close with outcome or risk only unless a summary is requested."
                ),
                tags=("feedback", "style", "summary", "chat_promoted"),
            )
        )
    return candidates


def _extract_project_candidates(user_message: str) -> list[ChatTopicCandidate]:
    candidates: list[ChatTopicCandidate] = []
    for sentence in _split_sentences(user_message):
        if not any(marker in sentence for marker in _PROJECT_MARKERS):
            continue
        if not any(marker.lower() in sentence.lower() for marker in _PROJECT_CONSTRAINT_MARKERS):
            continue
        slug = f"project-{_hash_fragment(sentence)}"
        candidates.append(
            ChatTopicCandidate(
                topic_type="project",
                directory_name="project",
                slug=slug,
                name=_clip_text(sentence, limit=48),
                description=_clip_text(sentence, limit=120),
                body=(
                    f"Constraint: {sentence}\n"
                    "Why: The user stated this as a project-level constraint in chat.\n"
                    "How to apply: Treat it as an active project constraint until a later "
                    "topic replaces it."
                ),
                tags=("project", "constraint", "chat_promoted"),
            )
        )
    return candidates


def _extract_user_candidates(user_message: str) -> list[ChatTopicCandidate]:
    match = _USER_BACKGROUND_RE.search(user_message)
    if match is None:
        return []
    identity = match.group("identity").strip()
    lowered_identity = identity.lower()
    if not any(keyword.lower() in lowered_identity for keyword in _ROLE_KEYWORDS):
        return []
    return [
        ChatTopicCandidate(
            topic_type="user",
            directory_name="user",
            slug=f"user-background-{_hash_fragment(identity)}",
            name="User background",
            description=f"User identifies as {identity}",
            body=(
                f"Profile: The user described themselves as {identity}.\n"
                "Why: This helps calibrate depth, terminology, and onboarding detail.\n"
                "How to apply: Adapt explanations to the user's stated background when relevant."
            ),
            tags=("user", "background", "chat_promoted"),
        )
    ]


def _extract_rule_candidates(
    user_message: str,
    *,
    only_when_classification_hint: bool,
) -> list[ChatTopicCandidate]:
    if only_when_classification_hint:
        return []
    for pattern in _RULE_PATTERNS:
        match = pattern.search(user_message)
        if match is None:
            continue
        counterparty = _sanitize_counterparty(match.group("counterparty"))
        pcg_code = match.group("pcg")
        if not normalize_text(counterparty):
            continue
        normalized_counterparty = normalize_text(counterparty)
        rule_slug = f"rule-{_slug_fragment(normalized_counterparty)[:36]}-generic-chat"
        return [
            ChatTopicCandidate(
                topic_type="rule",
                directory_name="rules",
                slug=rule_slug,
                name=f"Rule for {normalized_counterparty}",
                description=f"{normalized_counterparty} defaults to PCG {pcg_code}",
                body=(
                    f"Rule: classify `{counterparty}` as `{pcg_code}`.\n"
                    "Industry scope: `generic`.\n"
                    "Last confirmed by chat turn auto-promotion."
                ),
                tags=("rule", _slug_fragment(normalized_counterparty), pcg_code, "chat_promoted"),
            )
        ]
    return []


def _upsert_generic_topic(
    *,
    scope: MemoryScope,
    candidate: ChatTopicCandidate,
    actor_id: str,
    source_channel: str,
    occurred_at: str,
) -> None:
    path = scope.topics_root / candidate.directory_name / f"{candidate.slug}.md"
    existing_metadata, _existing_body = parse_topic_file(path) if path.exists() else ({}, "")
    created_at = _metadata_str(existing_metadata, "created_at") or occurred_at
    metadata: list[tuple[str, object]] = [
        ("name", candidate.name),
        ("description", candidate.description),
        ("type", candidate.topic_type),
        ("company_id", scope.company_id),
        ("status", "active"),
        ("source", candidate.source),
        ("source_channel", source_channel),
        ("actor_id", actor_id),
        ("created_at", created_at),
        ("updated_at", occurred_at),
        ("tags", list(candidate.tags)),
    ]
    path.write_text(_render_topic_document(metadata, candidate.body), encoding="utf-8")
    _refresh_memory_section(scope, directory_name=candidate.directory_name)


def _refresh_memory_section(scope: MemoryScope, *, directory_name: str) -> None:
    memory_index_path = scope.company_root / "MEMORY.md"
    section_title = f"## {directory_name}"
    hook_by_path: dict[str, str] = {}
    for path in sorted((scope.topics_root / directory_name).glob("*.md")):
        metadata, _body = parse_topic_file(path)
        if _metadata_str(metadata, "status") != "active":
            continue
        relative_path = str(path.relative_to(scope.company_root))
        description = _metadata_str(metadata, "description") or path.stem
        hook_by_path[relative_path] = f"- {relative_path}: {description}"
    section_lines = [hook_by_path[key] for key in sorted(hook_by_path)] or ["- pending"]
    updated_contents = _replace_memory_section(
        memory_index_path.read_text(encoding="utf-8"),
        title=section_title,
        section_lines=section_lines,
    )
    memory_index_path.write_text(updated_contents, encoding="utf-8")


def _mentions_chinese_response_preference(user_message: str) -> bool:
    lowered = user_message.lower()
    return ("中文" in user_message or "chinese" in lowered) and any(
        marker in user_message or marker in lowered
        for marker in ("回答", "回复", "沟通", "输出", "answer", "reply", "respond")
    )


def _mentions_terse_answer_preference(user_message: str) -> bool:
    lowered = user_message.lower()
    return any(token in user_message for token in ("简洁", "简短", "简明", "精炼", "直接")) or any(
        token in lowered for token in ("concise", "brief", "short", "terse")
    )


def _mentions_no_trailing_summary_preference(user_message: str) -> bool:
    lowered = user_message.lower()
    chinese_markers = ("不要在结尾总结", "不要总结", "别总结", "不要复述")
    english_markers = ("skip summary", "no summary", "skip recap", "no recap")
    return any(token in user_message for token in chinese_markers) or any(
        token in lowered for token in english_markers
    )


def _sanitize_counterparty(counterparty: str) -> str:
    sanitized = counterparty.strip().strip("`'\"")
    for prefix in ("交易对手", "商户", "供应商", "counterparty", "vendor"):
        if sanitized.lower().startswith(prefix.lower()):
            sanitized = sanitized[len(prefix) :].strip()
    return sanitized


def _extract_rule_counterparty(body: str) -> str:
    match = re.search(r"Rule:\s+classify\s+`(?P<counterparty>[^`]+)`", body)
    if match is None:
        raise ValueError("rule candidate body is missing counterparty marker")
    return match.group("counterparty")


def _extract_rule_pcg_code(body: str) -> str:
    match = re.search(r"as\s+`(?P<pcg>\d{3,6})`", body)
    if match is None:
        raise ValueError("rule candidate body is missing pcg marker")
    return match.group("pcg")


def _split_sentences(user_message: str) -> Sequence[str]:
    return tuple(
        sentence.strip()
        for sentence in _SENTENCE_SPLIT_RE.split(user_message)
        if sentence.strip()
    )


def _is_weak_turn(user_message: str) -> bool:
    normalized = " ".join(token.lower() for token in _WEAK_TOKEN_RE.findall(user_message))
    if not normalized.strip():
        return True
    return normalized in _WEAK_INPUTS


def _clip_text(text: str, *, limit: int) -> str:
    clipped = text.strip()
    if len(clipped) <= limit:
        return clipped
    return clipped[:limit].rstrip() + "..."


def _hash_fragment(value: str) -> str:
    return hashlib.sha1(normalize_text(value).encode("utf-8")).hexdigest()[:10]


def _slug_fragment(value: str) -> str:
    lowered = normalize_text(value).lower()
    return _NON_SLUG_CHARS_RE.sub("-", lowered).strip("-") or "topic"


def _metadata_str(metadata: Mapping[str, str | list[str]], key: str) -> str | None:
    value = metadata.get(key)
    if isinstance(value, list):
        return None
    return value


def _render_topic_document(metadata: list[tuple[str, object]], body: str) -> str:
    lines = ["---"]
    for key, value in metadata:
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {item}")
            continue
        lines.append(f"{key}: {_format_scalar(value)}")
    lines.extend(["---", "", body.rstrip(), ""])
    return "\n".join(lines)


def _format_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _replace_memory_section(contents: str, *, title: str, section_lines: list[str]) -> str:
    lines = contents.splitlines()
    try:
        start_index = lines.index(title)
    except ValueError:
        return "\n".join([contents.rstrip("\n"), "", title, *section_lines, ""]).lstrip("\n")
    end_index = len(lines)
    for index in range(start_index + 1, len(lines)):
        if _SECTION_HEADER_RE.match(lines[index]):
            end_index = index
            break
    new_lines = lines[:start_index] + [title, *section_lines, ""] + lines[end_index:]
    return "\n".join(new_lines).rstrip() + "\n"
