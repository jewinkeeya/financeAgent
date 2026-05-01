"""分类链路使用的 rule topic 工具。

本模块只负责 `topics/rules/*.md` 的读写与精确命中，
供分类飞轮使用；不会复用 prompt recall 的排序逻辑，从而把
“规则精确命中”和“topic 相关性召回”两条路径明确分离。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.scope import MemoryScope
from keeya_api.memory.topics import parse_topic_file
from keeya_api.utils.text import normalize_text

_RULES_SECTION_TITLE = "## rules"
_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)
_SLUG_SANITIZE_RE = re.compile(r"[^a-z0-9]+")
_FRONTMATTER_DELIMITER = "---\n"
_FRONTMATTER_STATUS_RE = re.compile(r"^(status:\s*)([^\n]+)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class RuleTopicRecord:
    slug: str
    path: Path
    relative_path: str
    name: str
    description: str
    company_id: str
    status: str
    source: str
    source_channel: str
    counterparty_normalized: str
    industry_type: str
    pcg_code: str
    apply_to_future: bool
    confidence: float
    hit_count: int
    created_at: str
    updated_at: str
    tags: tuple[str, ...]
    body: str


@dataclass(frozen=True, slots=True)
class RuleTopicStatusMutationResult:
    """rule topic 生命周期变更结果。

    这里把 `changed` 和 `rule` 一起返回，是为了让 router 不必重复比较旧状态，
    同时也让 archive/reactivate 的幂等语义在 helper 层一次性收口。
    """

    changed: bool
    rule: RuleTopicRecord


@dataclass(frozen=True, slots=True)
class RuleTopicMutationResult:
    """rule topic create/update 的统一返回结果。"""

    created: bool
    updated: bool
    rule: RuleTopicRecord


def find_active_rule_topic(
    scope: MemoryScope,
    *,
    counterparty_name: str | None,
    industry_type: str | None,
) -> RuleTopicRecord | None:
    """查找当前企业与行业维度下精确匹配的 active rule topic。"""

    counterparty_normalized = normalize_text(counterparty_name)
    if not counterparty_normalized:
        return None
    normalized_industry = _normalize_industry_type(industry_type)
    candidates: list[RuleTopicRecord] = []
    for path in sorted((scope.topics_root / "rules").glob("*.md")):
        try:
            record = parse_rule_topic_file(path, expected_company_id=scope.company_id)
        except ValueError:
            continue
        if record.status != "active":
            continue
        if record.counterparty_normalized != counterparty_normalized:
            continue
        if record.industry_type != normalized_industry:
            continue
        candidates.append(record)
    if not candidates:
        return None
    return sorted(candidates, key=lambda item: (item.updated_at, item.slug), reverse=True)[0]


def list_rule_topics(
    scope: MemoryScope,
    *,
    status: str | None = None,
) -> list[RuleTopicRecord]:
    """列出供管理面使用的 rule topic。

    管理面需要同时看到 `active` 与 `archived`，以便做最小生命周期闭环；
    但 recall / classification 仍只消费 active，所以这里不能复用
    `find_active_rule_topic()` 的过滤语义。
    """

    normalized_status = _normalize_rule_status_filter(status)
    records: list[RuleTopicRecord] = []
    for path in sorted((scope.topics_root / "rules").glob("*.md")):
        try:
            record = parse_rule_topic_file(path, expected_company_id=scope.company_id)
        except ValueError:
            # 这里故意对列表查询保持 fail-closed 的温和降级：单个坏文件不应让整页管理面
            # 崩溃，但 detail / mutation 访问到具体 slug 时会显式报错，避免坏 topic 被静默“修复”。
            continue
        if normalized_status is not None and record.status != normalized_status:
            continue
        records.append(record)
    return sorted(records, key=lambda item: (item.updated_at, item.slug), reverse=True)


def get_rule_topic(scope: MemoryScope, *, slug: str) -> RuleTopicRecord:
    """读取单个 rule topic，供管理面查看或做生命周期操作。"""

    path = scope.topics_root / "rules" / f"{slug}.md"
    if not path.is_file():
        raise FileNotFoundError(slug)
    return parse_rule_topic_file(path, expected_company_id=scope.company_id)


def archive_rule_topic(scope: MemoryScope, *, slug: str) -> RuleTopicStatusMutationResult:
    """通过原地切换 frontmatter `status` 把 rule topic 归档。"""

    return set_rule_topic_status(scope, slug=slug, next_status="archived")


def reactivate_rule_topic(scope: MemoryScope, *, slug: str) -> RuleTopicStatusMutationResult:
    """通过原地切换 frontmatter `status` 重新启用归档的 rule topic。"""

    return set_rule_topic_status(scope, slug=slug, next_status="active")


def set_rule_topic_status(
    scope: MemoryScope,
    *,
    slug: str,
    next_status: str,
) -> RuleTopicStatusMutationResult:
    """只变更生命周期状态，不移动文件，也不重写其它业务字段。

    merge-plan 明确要求 archive/reactivate 只能在原文件原地切换 frontmatter `status`，
    不能把归档实现成目录迁移，也不能顺手修改其它业务字段。因此这里做三件事：
    1. 先严格读取并校验目标 slug 的现状；
    2. 只替换 frontmatter 中的 `status:` 行；
    3. 每次都刷新 `MEMORY.md` rules hook，确保 recall / rule memory 语义同步。
    """

    normalized_next_status = _normalize_rule_status(next_status)
    current_record = get_rule_topic(scope, slug=slug)
    if current_record.status == normalized_next_status:
        refresh_rules_memory_hook(scope)
        return RuleTopicStatusMutationResult(changed=False, rule=current_record)

    path = current_record.path
    contents = path.read_text(encoding="utf-8")
    updated_contents = _replace_frontmatter_status(contents, next_status=normalized_next_status)
    path.write_text(updated_contents, encoding="utf-8")
    refresh_rules_memory_hook(scope)
    return RuleTopicStatusMutationResult(
        changed=True,
        rule=parse_rule_topic_file(path, expected_company_id=scope.company_id),
    )


def upsert_rule_topic(
    scope: MemoryScope,
    *,
    counterparty_name: str | None,
    industry_type: str | None,
    pcg_code: str,
    reasoning: str | None,
    actor_id: str,
    source_channel: str,
    confidence: float,
    apply_to_future: bool = True,
    source: str = "manual_correction",
) -> RuleTopicRecord:
    """创建或更新可复用的确定性 rule topic，供未来分类沿用。"""

    ensure_memory_workspace(scope)
    counterparty_normalized = normalize_text(counterparty_name)
    if not counterparty_normalized:
        raise ValueError("counterparty_name is required to write a rule topic")
    normalized_industry = _normalize_industry_type(industry_type)
    existing = find_active_rule_topic(
        scope,
        counterparty_name=counterparty_name,
        industry_type=normalized_industry,
    )
    slug = (
        existing.slug
        if existing is not None
        else build_rule_topic_slug(
            counterparty_normalized=counterparty_normalized,
            industry_type=normalized_industry,
        )
    )
    path = scope.topics_root / "rules" / f"{slug}.md"
    return _persist_rule_topic(
        scope,
        path=path,
        counterparty_normalized=counterparty_normalized,
        industry_type=normalized_industry,
        pcg_code=pcg_code,
        reasoning=reasoning,
        actor_id=actor_id,
        source_channel=source_channel,
        confidence=confidence,
        apply_to_future=apply_to_future,
        source=source,
        created_at=existing.created_at if existing is not None else None,
        hit_count=existing.hit_count if existing is not None else 0,
    )


def create_rule_topic(
    scope: MemoryScope,
    *,
    counterparty_name: str,
    industry_type: str | None,
    pcg_code: str,
    reasoning: str | None,
    actor_id: str,
    source_channel: str,
    confidence: float,
    apply_to_future: bool = True,
    source: str = "manual_rule_library",
) -> RuleTopicMutationResult:
    """供管理面显式新增 rule topic；同 identity 已存在时收敛为 update。"""

    existing = find_active_rule_topic(
        scope,
        counterparty_name=counterparty_name,
        industry_type=industry_type,
    )
    rule = upsert_rule_topic(
        scope,
        counterparty_name=counterparty_name,
        industry_type=industry_type,
        pcg_code=pcg_code,
        reasoning=reasoning,
        actor_id=actor_id,
        source_channel=source_channel,
        confidence=confidence,
        apply_to_future=apply_to_future,
        source=source,
    )
    return RuleTopicMutationResult(
        created=existing is None,
        updated=existing is not None,
        rule=rule,
    )


def update_rule_topic(
    scope: MemoryScope,
    *,
    slug: str,
    counterparty_name: str,
    industry_type: str | None,
    pcg_code: str,
    reasoning: str | None,
    actor_id: str,
    source_channel: str,
    confidence: float,
    apply_to_future: bool = True,
    source: str = "manual_rule_library",
) -> RuleTopicMutationResult:
    """按 slug 更新已有 rule topic，并允许在 identity 变化时保留旧 topic 归档线索。"""

    current_rule = get_rule_topic(scope, slug=slug)
    normalized_counterparty = normalize_text(counterparty_name)
    if not normalized_counterparty:
        raise ValueError("counterparty_name is required to update a rule topic")
    normalized_industry = _normalize_industry_type(industry_type)
    if (
        current_rule.counterparty_normalized == normalized_counterparty
        and current_rule.industry_type == normalized_industry
    ):
        target_slug = current_rule.slug
    else:
        target_slug = build_rule_topic_slug(
            counterparty_normalized=normalized_counterparty,
            industry_type=normalized_industry,
        )
    target_path = scope.topics_root / "rules" / f"{target_slug}.md"
    target_existing = None
    if target_path.exists():
        target_existing = parse_rule_topic_file(target_path, expected_company_id=scope.company_id)
    # 当 slug/identity 发生变化时，要优先继承目标 identity 已存在记录的
    # created_at / hit_count，避免管理面编辑把既有长期规则统计重置成新 topic。
    base_rule = (
        current_rule
        if target_existing is None or target_existing.slug == current_rule.slug
        else target_existing
    )
    rule = _persist_rule_topic(
        scope,
        path=target_path,
        counterparty_normalized=normalized_counterparty,
        industry_type=normalized_industry,
        pcg_code=pcg_code,
        reasoning=reasoning,
        actor_id=actor_id,
        source_channel=source_channel,
        confidence=confidence,
        apply_to_future=apply_to_future,
        source=source,
        created_at=base_rule.created_at,
        hit_count=base_rule.hit_count,
    )
    if current_rule.slug != rule.slug and current_rule.status == "active":
        # identity 变更后，旧 slug 不能继续保持 active，
        # 否则 recall / deterministic lookup 会同时命中新旧两条规则。
        set_rule_topic_status(scope, slug=current_rule.slug, next_status="archived")
    return RuleTopicMutationResult(created=False, updated=True, rule=rule)


def parse_rule_topic_file(
    path: Path,
    *,
    expected_company_id: str | None = None,
) -> RuleTopicRecord:
    """解析并校验 rule topic 的 frontmatter。"""

    metadata, body = parse_topic_file(path)
    if _require_str(metadata, "type") != "rule":
        raise ValueError(f"topic is not a rule topic: {path}")
    company_id = _require_str(metadata, "company_id")
    if expected_company_id is not None and company_id != expected_company_id:
        raise ValueError(f"rule topic company mismatch: {path}")
    return RuleTopicRecord(
        slug=path.stem,
        path=path,
        relative_path=str(path.relative_to(path.parents[2])),
        name=_require_str(metadata, "name"),
        description=_require_str(metadata, "description"),
        company_id=company_id,
        status=_normalize_rule_status(_require_str(metadata, "status")),
        source=_require_str(metadata, "source"),
        source_channel=_require_str(metadata, "source_channel"),
        # 这里在读取侧再次做标准化，是为了兼容历史 topic 或测试 fixture 中可能存在的
        # “已写入值不是 canonical normalize_text 结果”的情况；否则 lifecycle API
        # 改完状态后，lookup 仍可能因为旧文件大小写差异而失效，造成语义假阴性。
        counterparty_normalized=normalize_text(_require_str(metadata, "counterparty_normalized")),
        industry_type=_normalize_industry_type(_require_str(metadata, "industry_type")),
        pcg_code=_require_str(metadata, "pcg_code"),
        apply_to_future=_parse_bool(_require_str(metadata, "apply_to_future")),
        confidence=_parse_float(_require_str(metadata, "confidence")),
        hit_count=_parse_int(_require_str(metadata, "hit_count")),
        created_at=_require_str(metadata, "created_at"),
        updated_at=_require_str(metadata, "updated_at"),
        tags=tuple(_read_list(metadata, "tags")),
        body=body.strip(),
    )


def refresh_rules_memory_hook(scope: MemoryScope) -> Path:
    """用 active rule topic hook 刷新 `MEMORY.md` 中的 rules 区段。"""

    ensure_memory_workspace(scope)
    memory_index_path = scope.company_root / "MEMORY.md"
    active_rules = [
        parse_rule_topic_file(path, expected_company_id=scope.company_id)
        for path in sorted((scope.topics_root / "rules").glob("*.md"))
        if path.is_file()
    ]
    active_rules = [rule for rule in active_rules if rule.status == "active"]
    rule_lines = [f"- {rule.relative_path}: {rule.description}" for rule in active_rules]
    if not rule_lines:
        rule_lines = ["- pending"]
    updated_contents = _replace_memory_section(
        memory_index_path.read_text(encoding="utf-8"),
        title=_RULES_SECTION_TITLE,
        section_lines=rule_lines,
    )
    memory_index_path.write_text(updated_contents, encoding="utf-8")
    return memory_index_path


def build_rule_topic_slug(
    *,
    counterparty_normalized: str,
    industry_type: str,
) -> str:
    """构造稳定 slug，使同一对手方规则在 PCG 更新后仍可复用同一标识。"""

    slug_fragment = _slug_fragment(counterparty_normalized) or "counterparty"
    digest = hashlib.sha1(f"{counterparty_normalized}|{industry_type}".encode()).hexdigest()[:8]
    return f"rule-{slug_fragment[:36]}-{industry_type}-{digest}"


def _normalize_industry_type(industry_type: str | None) -> str:
    normalized = (industry_type or "generic").strip().lower()
    return normalized or "generic"


def _slug_fragment(value: str) -> str:
    return _SLUG_SANITIZE_RE.sub("-", value.lower()).strip("-")


def _build_rule_body(
    *,
    counterparty_normalized: str,
    industry_type: str,
    pcg_code: str,
    reasoning: str | None,
    actor_id: str,
) -> str:
    lines = [
        f"Rule: classify `{counterparty_normalized}` as `{pcg_code}`.",
        f"Industry scope: `{industry_type}`.",
        f"Last confirmed by: `{actor_id}`.",
    ]
    if reasoning:
        lines.append(f"Reasoning: {reasoning}")
    return "\n".join(lines)


def _persist_rule_topic(
    scope: MemoryScope,
    *,
    path: Path,
    counterparty_normalized: str,
    industry_type: str,
    pcg_code: str,
    reasoning: str | None,
    actor_id: str,
    source_channel: str,
    confidence: float,
    apply_to_future: bool,
    source: str,
    created_at: str | None,
    hit_count: int,
) -> RuleTopicRecord:
    """把规范化 rule payload 写回目标文件，并统一刷新 rules hook。"""

    now = datetime.now(tz=UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    effective_created_at = created_at or now
    body = _build_rule_body(
        counterparty_normalized=counterparty_normalized,
        industry_type=industry_type,
        pcg_code=pcg_code,
        reasoning=reasoning,
        actor_id=actor_id,
    )
    tags = (
        "rule",
        _slug_fragment(counterparty_normalized),
        industry_type,
        pcg_code,
    )
    metadata: list[tuple[str, object]] = [
        ("name", f"Rule for {counterparty_normalized}"),
        ("description", f"{counterparty_normalized} defaults to PCG {pcg_code}"),
        ("type", "rule"),
        ("company_id", scope.company_id),
        ("status", "active"),
        ("source", source),
        ("source_channel", source_channel),
        ("counterparty_normalized", counterparty_normalized),
        ("industry_type", industry_type),
        ("pcg_code", pcg_code),
        ("apply_to_future", apply_to_future),
        ("confidence", confidence),
        ("hit_count", hit_count),
        ("created_at", effective_created_at),
        ("updated_at", now),
        ("tags", list(tags)),
    ]
    path.write_text(_render_topic_document(metadata, body), encoding="utf-8")
    refresh_rules_memory_hook(scope)
    return parse_rule_topic_file(path, expected_company_id=scope.company_id)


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
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _replace_memory_section(contents: str, *, title: str, section_lines: list[str]) -> str:
    lines = contents.splitlines()
    try:
        start_index = lines.index(title)
    except ValueError:
        rebuilt = contents.rstrip("\n")
        return "\n".join([rebuilt, "", title, *section_lines, ""]).lstrip("\n")
    end_index = len(lines)
    for index in range(start_index + 1, len(lines)):
        if _SECTION_HEADER_RE.match(lines[index]):
            end_index = index
            break
    new_lines = lines[:start_index] + [title, *section_lines, ""] + lines[end_index:]
    return "\n".join(new_lines).rstrip() + "\n"


def _replace_frontmatter_status(contents: str, *, next_status: str) -> str:
    """只替换 frontmatter 的 `status` 行，并保持文件其余内容原样不动。

    这里不走“重新渲染整个 frontmatter”路径，是为了遵守本包的硬边界：
    archive/reactivate 只改 `status`，不借机改写 `updated_at`、排序、注释或正文格式。
    """

    if not contents.startswith(_FRONTMATTER_DELIMITER):
        raise ValueError("rule topic frontmatter is invalid")
    parts = contents.split(_FRONTMATTER_DELIMITER, maxsplit=2)
    if len(parts) != 3:
        raise ValueError("rule topic frontmatter is invalid")
    prefix, frontmatter_block, suffix = parts
    if prefix:
        raise ValueError("rule topic frontmatter is invalid")
    if _FRONTMATTER_STATUS_RE.search(frontmatter_block) is None:
        raise ValueError("rule topic metadata is missing status")
    updated_frontmatter, replacements = _FRONTMATTER_STATUS_RE.subn(
        rf"\g<1>{next_status}",
        frontmatter_block,
        count=1,
    )
    if replacements != 1:
        raise ValueError("rule topic frontmatter is invalid")
    return f"{_FRONTMATTER_DELIMITER}{updated_frontmatter}{_FRONTMATTER_DELIMITER}{suffix}"


def _require_str(metadata: dict[str, str | list[str]], key: str) -> str:
    value = metadata.get(key)
    if isinstance(value, list) or value is None:
        raise ValueError(f"rule topic metadata is missing {key}")
    return str(value)


def _read_list(metadata: dict[str, str | list[str]], key: str) -> list[str]:
    value = metadata.get(key)
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"true", "yes", "1", "on"}:
        return True
    if normalized in {"false", "no", "0", "off"}:
        return False
    raise ValueError(f"invalid boolean value: {value}")


def _parse_float(value: str) -> float:
    return float(value)


def _parse_int(value: str) -> int:
    return int(value)


def _normalize_rule_status_filter(status: str | None) -> str | None:
    if status is None:
        return None
    return _normalize_rule_status(status)


def _normalize_rule_status(status: str) -> str:
    normalized = status.strip().lower()
    if normalized not in {"active", "archived"}:
        raise ValueError(f"invalid rule topic status: {status}")
    return normalized
