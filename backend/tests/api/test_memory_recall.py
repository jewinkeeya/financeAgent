from __future__ import annotations

from pathlib import Path

from pytest import mark

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.files import ensure_memory_workspace, read_working_set_payload
from keeya_api.memory.recall import recall_topics, write_recalled_memory
from keeya_api.memory.rule_topics import (
    find_active_rule_topic,
    upsert_rule_topic,
)
from keeya_api.memory.scope import build_memory_scope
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


def _build_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_owner_1",
        actor_id="user_owner_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.OWNER,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:session-1", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _write_topic(path: Path, *, slug: str, description: str, status: str = "active") -> None:
    path.write_text(
        "\n".join(
            [
                "---",
                f"name: {slug}",
                f"description: {description}",
                "type: rule",
                "company_id: company_demo",
                f"status: {status}",
                "source: reviewer",
                "source_channel: share",
                "created_at: 2026-04-14T08:00:00Z",
                "updated_at: 2026-04-14T09:00:00Z",
                "tags:",
                "  - marketing",
                "  - amazon",
                "---",
                "",
                "Rule: map Amazon Ads spend to PCG 623400.",
                "Why: reviewer confirmed this mapping in the last finance review.",
                "How to apply: use for recurring marketing spend only.",
            ]
        ),
        encoding="utf-8",
    )


def test_recall_prefers_active_matching_topics_and_skips_archived_or_surfaced_items(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recall_prefers_active_matching_topics_and_skips_archived_or_surfaced_items
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    _write_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        description="Amazon Ads marketing spend should map to PCG 623400",
    )
    _write_topic(
        scope.topics_root / "rules" / "rule-office-supplies.md",
        slug="rule-office-supplies",
        description="Office stationery defaults to PCG 6064",
    )
    _write_topic(
        scope.topics_root / "rules" / "rule-archived.md",
        slug="rule-archived",
        description="Archived topic should not be recalled",
        status="archived",
    )

    hits = recall_topics(
        scope,
        query="How should we classify recurring Amazon Ads spend this month?",
        already_surfaced={"rule-office-supplies"},
        top_k=5,
    )

    assert [hit.slug for hit in hits] == ["rule-amazon-ads"]
    assert "PCG 623400" in hits[0].excerpt


def test_recall_skips_weak_input_and_writes_empty_recalled_memory(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recall_skips_weak_input_and_writes_empty_recalled_memory
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    _write_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        description="Amazon Ads marketing spend should map to PCG 623400",
    )

    hits = recall_topics(
        scope,
        query="ok",
        already_surfaced=set(),
        top_k=5,
    )
    write_recalled_memory(scope, hits)

    payload = read_working_set_payload(scope.session_root / "recalled-memory.md")

    assert hits == []
    assert payload == []


@mark.parametrize("query", ["TVA", "AWS", "税率"])
def test_recall_keeps_short_but_semantic_queries(
    tmp_path: Path,
    query: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recall_keeps_short_but_semantic_queries
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    _write_topic(
        scope.topics_root / "rules" / "rule-short-query.md",
        slug="rule-short-query",
        description=f"{query} should keep semantic recall behavior",
    )

    hits = recall_topics(
        scope,
        query=query,
        already_surfaced=set(),
        top_k=5,
    )

    assert [hit.slug for hit in hits] == ["rule-short-query"]


def test_recall_does_not_mutate_topic_files_when_building_working_set(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recall_does_not_mutate_topic_files_when_building_working_set
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    topic_path = scope.topics_root / "rules" / "rule-amazon-ads.md"
    _write_topic(
        topic_path,
        slug="rule-amazon-ads",
        description="Amazon Ads marketing spend should map to PCG 623400",
    )
    before_mtime = topic_path.stat().st_mtime_ns

    hits = recall_topics(
        scope,
        query="Amazon Ads spend",
        already_surfaced=set(),
        top_k=5,
    )
    write_recalled_memory(scope, hits)

    assert topic_path.stat().st_mtime_ns == before_mtime


def test_recall_skips_invalid_topic_metadata_without_failing_the_whole_query(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recall_skips_invalid_topic_metadata_without_failing_the_whole_query
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    _write_topic(
        scope.topics_root / "rules" / "rule-valid.md",
        slug="rule-valid",
        description="Valid topic should still be recalled",
    )
    (
        scope.topics_root / "rules" / "rule-invalid-updated-at.md"
    ).write_text(
        "\n".join(
            [
                "---",
                "name: invalid-updated-at",
                "description: Invalid updated_at should not break recall",
                "type: rule",
                "company_id: company_demo",
                "status: active",
                "updated_at: not-a-date",
                "---",
                "",
                "Rule: bad timestamp payload.",
            ]
        ),
        encoding="utf-8",
    )
    (scope.topics_root / "rules" / "rule-bad-frontmatter.md").write_text(
        "---\nname: broken\ndescription: broken topic without terminator\n",
        encoding="utf-8",
    )

    hits = recall_topics(
        scope,
        query="Valid topic should still be recalled",
        already_surfaced=set(),
        top_k=5,
    )

    assert any(hit.slug == "rule-valid" for hit in hits)


def test_rule_topic_upsert_refreshes_memory_index_and_still_supports_prompt_recall(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_upsert_refreshes_memory_index_and_still_supports_prompt_recall
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)

    first_topic = upsert_rule_topic(
        scope,
        counterparty_name="Amazon Ads Europe",
        industry_type="service",
        pcg_code="623400",
        reasoning="Recurring Amazon Ads spend belongs in the marketing bucket.",
        actor_id="user_owner_1",
        source_channel="desktop",
        confidence=1.0,
    )
    second_topic = upsert_rule_topic(
        scope,
        counterparty_name="Amazon Ads Europe",
        industry_type="service",
        pcg_code="623401",
        reasoning="Updated finance rule: same counterparty now maps to a narrower sub-account.",
        actor_id="user_owner_1",
        source_channel="desktop",
        confidence=1.0,
    )

    rule_files = sorted((scope.topics_root / "rules").glob("*.md"))
    assert len(rule_files) == 1
    assert first_topic.slug == second_topic.slug
    assert second_topic.pcg_code == "623401"
    assert "623401" in rule_files[0].read_text(encoding="utf-8")

    memory_index = (scope.company_root / "MEMORY.md").read_text(encoding="utf-8")
    assert "## rules" in memory_index
    assert second_topic.relative_path in memory_index

    hits = recall_topics(
        scope,
        query="How should we classify recurring Amazon Ads spend?",
        already_surfaced=set(),
        top_k=5,
    )

    assert [hit.slug for hit in hits] == [second_topic.slug]


def test_rule_topic_lookup_ignores_archived_and_cross_company_topics(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_lookup_ignores_archived_and_cross_company_topics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)

    active_topic = upsert_rule_topic(
        scope,
        counterparty_name="BNP PARIBAS",
        industry_type="service",
        pcg_code="626",
        reasoning="Company demo override.",
        actor_id="user_owner_1",
        source_channel="desktop",
        confidence=1.0,
    )
    active_path = scope.topics_root / "rules" / f"{active_topic.slug}.md"
    archived_contents = active_path.read_text(encoding="utf-8").replace(
        "status: active",
        "status: archived",
        1,
    )
    active_path.write_text(archived_contents, encoding="utf-8")

    other_scope = build_memory_scope(
        _build_auth_context().model_copy(update={"company_id": "company_other"}),
        root=tmp_path,
    )
    ensure_memory_workspace(other_scope)
    upsert_rule_topic(
        other_scope,
        counterparty_name="BNP PARIBAS",
        industry_type="service",
        pcg_code="627",
        reasoning="Other company rule.",
        actor_id="user_owner_1",
        source_channel="desktop",
        confidence=1.0,
    )

    hit = find_active_rule_topic(
        scope,
        counterparty_name="BNP PARIBAS",
        industry_type="service",
    )

    assert hit is None


def test_recall_reads_excerpt_only_for_final_selected_topics(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recall_reads_excerpt_only_for_final_selected_topics
    确认 recall 先按 metadata 排序，再只对最终入选的少量 topic 读取正文摘录，
    避免在候选筛选阶段批量读取大量 topic body。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)
    _write_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        description="Amazon Ads recurring marketing spend maps to PCG 623400",
    )
    _write_topic(
        scope.topics_root / "rules" / "rule-amazon-aws.md",
        slug="rule-amazon-aws",
        description="Amazon AWS cloud invoice handling rule",
    )
    _write_topic(
        scope.topics_root / "rules" / "rule-amazon-marketplace.md",
        slug="rule-amazon-marketplace",
        description="Amazon marketplace office supplies rule",
    )
    excerpt_reads: list[str] = []

    def _record_excerpt(path: Path, *, max_lines: int = 40, max_bytes: int = 4096) -> str:
        """记录被读取正文的 topic，确保两段式 recall 只触达最终入选项。"""

        excerpt_reads.append(path.stem)
        return f"excerpt for {path.stem} / lines={max_lines} / bytes={max_bytes}"

    monkeypatch.setattr("keeya_api.memory.recall.read_topic_excerpt", _record_excerpt)

    hits = recall_topics(
        scope,
        query="Amazon Ads recurring marketing spend",
        already_surfaced=set(),
        top_k=1,
    )

    assert [hit.slug for hit in hits] == ["rule-amazon-ads"]
    assert excerpt_reads == ["rule-amazon-ads"]
    assert hits[0].excerpt.startswith("excerpt for rule-amazon-ads")
