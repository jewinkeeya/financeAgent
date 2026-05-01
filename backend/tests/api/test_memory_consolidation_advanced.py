from __future__ import annotations

from pathlib import Path

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.consolidation import consolidate_company_memory
from keeya_api.memory.files import (
    ensure_memory_workspace,
    write_working_set_payload,
)
from keeya_api.memory.scope import (
    build_company_maintenance_scope,
    build_memory_scope,
)
from keeya_api.memory.topics import parse_topic_file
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


def _build_auth_context(
    *,
    company_id: str = "company_demo",
    session_raw: str = "local:desktop:owner-1",
) -> AuthContext:
    return AuthContext(
        user_id="user_owner_1",
        actor_id="user_owner_1",
        actor_type=ActorType.USER,
        company_id=company_id,
        role=AppRole.OWNER,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query", "memory.rule_write"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier(session_raw, Channel.DESKTOP),
        request_source=RequestSource.CHAT,
        share_scope=None,
    )


def _write_session_signal(
    root: Path,
    *,
    session_raw: str,
    user_summary: str,
    occurred_at: str,
) -> None:
    scope = build_memory_scope(
        _build_auth_context(session_raw=session_raw),
        root=root,
    )
    ensure_memory_workspace(scope)
    write_working_set_payload(
        scope.session_root / "recent-turns.md",
        title="Recent Turns",
        payload=[
            {
                "actor": "user",
                "summary": user_summary,
                "occurred_at": occurred_at,
            }
        ],
    )
    write_working_set_payload(
        scope.session_root / "session-memory.md",
        title="Session Memory",
        payload={
            "last_request_at": occurred_at,
            "last_user_query": user_summary,
        },
    )


def _write_generic_topic(
    path: Path,
    *,
    topic_type: str,
    description: str,
    body: str,
    updated_at: str,
    tags: tuple[str, ...] = (),
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {path.stem}",
        f"description: {description}",
        f"type: {topic_type}",
        "company_id: company_demo",
        "status: active",
        "source: user",
        "source_channel: desktop",
        "actor_id: user_owner_1",
        "created_at: 2026-04-14T08:00:00Z",
        f"updated_at: {updated_at}",
    ]
    if tags:
        lines.append("tags:")
        for tag in tags:
            lines.append(f"  - {tag}")
    lines.extend(["---", "", body, ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def test_consolidation_promotes_repeated_feedback_signal_from_distinct_sessions(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_promotes_repeated_feedback_signal_from_distinct_sessions
    确认企业级 consolidation 可以从多个 session 中重复出现的稳定用户信号
    晋升出中期 topic，而不是只会做重复 topic 归档。
    """
    _write_session_signal(
        tmp_path,
        session_raw="local:desktop:owner-1",
        user_summary="以后请用中文回答。",
        occurred_at="2026-04-14T09:00:00Z",
    )
    _write_session_signal(
        tmp_path,
        session_raw="local:desktop:owner-2",
        user_summary="之后继续用中文回复。",
        occurred_at="2026-04-15T09:00:00Z",
    )
    maintenance_scope = build_company_maintenance_scope("company_demo", root=tmp_path)

    summary = consolidate_company_memory(maintenance_scope)

    promoted_path = maintenance_scope.topics_root / "feedback" / "respond-in-chinese.md"
    assert "promoted 1 session-signal topics" in summary
    assert promoted_path.exists() is True
    metadata, body = parse_topic_file(promoted_path)
    assert metadata["type"] == "feedback"
    assert metadata["status"] == "active"
    assert metadata["source_channel"] == "system"
    assert "Respond in Chinese" in body
    memory_index = (maintenance_scope.company_root / "MEMORY.md").read_text(encoding="utf-8")
    assert "respond-in-chinese.md" in memory_index


def test_consolidation_normalizes_relative_dates_in_topic_text(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_normalizes_relative_dates_in_topic_text
    确认 consolidation 会把 topic 中的相对时间改写成绝对日期/绝对月份，
    避免长期记忆随时间漂移。
    """
    maintenance_scope = build_company_maintenance_scope("company_demo", root=tmp_path)
    ensure_memory_workspace(maintenance_scope)
    topic_path = maintenance_scope.topics_root / "project" / "project-freeze-merge.md"
    _write_generic_topic(
        topic_path,
        topic_type="project",
        description="Freeze merge this month",
        body=(
            "Constraint: Freeze merge this month.\n"
            "Why: The release branch should ship tomorrow."
        ),
        updated_at="2026-04-14T10:00:00Z",
        tags=("project", "constraint"),
    )

    summary = consolidate_company_memory(maintenance_scope)

    metadata, body = parse_topic_file(topic_path)
    assert "normalized 1 relative-date topics" in summary
    assert "this month" not in body
    assert "tomorrow" not in body
    assert "2026-04" in body
    assert "2026-04-15" in body
    assert "2026-04" in str(metadata["description"])


def test_consolidation_archives_older_conflicting_project_topics(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_consolidation_archives_older_conflicting_project_topics
    确认 consolidation 会对同一项目约束的冲突 topic 做确定性收敛：
    保留较新的 active 版本，并把较旧版本归档。
    """
    maintenance_scope = build_company_maintenance_scope("company_demo", root=tmp_path)
    ensure_memory_workspace(maintenance_scope)
    older_path = maintenance_scope.topics_root / "project" / "project-freeze-merge-april.md"
    newer_path = maintenance_scope.topics_root / "project" / "project-freeze-merge-may.md"
    _write_generic_topic(
        older_path,
        topic_type="project",
        description="Freeze merge this month",
        body="Constraint: Freeze merge this month.",
        updated_at="2026-04-14T10:00:00Z",
        tags=("project", "constraint"),
    )
    _write_generic_topic(
        newer_path,
        topic_type="project",
        description="Freeze merge next month",
        body="Constraint: Freeze merge next month.",
        updated_at="2026-04-20T10:00:00Z",
        tags=("project", "constraint"),
    )

    summary = consolidate_company_memory(maintenance_scope)

    older_metadata, _ = parse_topic_file(older_path)
    newer_metadata, newer_body = parse_topic_file(newer_path)
    assert "archived 1 conflicting topics" in summary
    assert older_metadata["status"] == "archived"
    assert newer_metadata["status"] == "active"
    assert "2026-05" in newer_body
