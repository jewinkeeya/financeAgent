from __future__ import annotations

from pathlib import Path

from keeya_api.auth.policy import parse_session_identifier
from keeya_api.memory.config import load_memory_settings
from keeya_api.memory.files import (
    append_recent_turn,
    ensure_memory_workspace,
    read_working_set_payload,
    rewrite_request_context,
    rewrite_session_memory,
)
from keeya_api.memory.scope import build_company_maintenance_scope, build_memory_scope
from keeya_contracts.auth import AuthContext, ShareScopeContract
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
    actor_id: str = "user_owner_1",
    user_id: str = "user_owner_1",
    role: AppRole = AppRole.OWNER,
    channel: Channel = Channel.DESKTOP,
    session_raw: str = "web:desktop:session-1",
    share_scope: ShareScopeContract | None = None,
) -> AuthContext:
    return AuthContext(
        user_id=user_id,
        actor_id=actor_id,
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=channel,
        session_id=parse_session_identifier(session_raw, channel),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=share_scope,
    )


def test_build_memory_scope_uses_role_and_share_scope_to_isolate_session_path(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_build_memory_scope_uses_role_and_share_scope_to_isolate_session_path
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    owner_scope = build_memory_scope(
        _build_auth_context(role=AppRole.OWNER),
        root=tmp_path,
    )
    reviewer_scope = build_memory_scope(
        _build_auth_context(
            role=AppRole.EXTERNAL_REVIEWER,
            share_scope=ShareScopeContract(
                share_link_id="share_link_1",
                scope_code="approval_context_only",
                permissions=["task.view_self"],
            ),
        ),
        root=tmp_path,
    )

    assert owner_scope.company_root == tmp_path / "companies" / "company_demo"
    assert owner_scope.session_root != reviewer_scope.session_root
    assert owner_scope.scope_key != reviewer_scope.scope_key
    assert owner_scope.session_root.parent.name == Channel.DESKTOP.value


def test_build_memory_scope_uses_actor_id_to_isolate_same_session_id(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_build_memory_scope_uses_actor_id_to_isolate_same_session_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first_scope = build_memory_scope(
        _build_auth_context(
            actor_id="user_owner_1",
            user_id="user_owner_1",
            session_raw="web:desktop:shared-session",
        ),
        root=tmp_path,
    )
    second_scope = build_memory_scope(
        _build_auth_context(
            actor_id="user_owner_2",
            user_id="user_owner_2",
            session_raw="web:desktop:shared-session",
        ),
        root=tmp_path,
    )

    assert first_scope.company_root == second_scope.company_root
    assert first_scope.topics_root == second_scope.topics_root
    assert first_scope.scope_key != second_scope.scope_key
    assert first_scope.session_root != second_scope.session_root


def test_build_company_maintenance_scope_uses_system_session_without_polluting_user_paths(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_build_company_maintenance_scope_uses_system_session_without_polluting_user_paths
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    maintenance_scope = build_company_maintenance_scope("company_demo", root=tmp_path)

    ensure_memory_workspace(maintenance_scope)

    assert maintenance_scope.actor_id == "memory_scheduler"
    assert maintenance_scope.role == AppRole.SYSTEM.value
    assert maintenance_scope.channel == Channel.SYSTEM.value
    assert maintenance_scope.session_root.parent.name == Channel.SYSTEM.value
    assert not (maintenance_scope.company_root / "sessions" / Channel.DESKTOP.value).exists()


def test_ensure_workspace_initializes_index_topics_and_working_set_files(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ensure_workspace_initializes_index_topics_and_working_set_files
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)

    ensure_memory_workspace(scope)

    assert (scope.company_root / "MEMORY.md").exists()
    assert (scope.topics_root / "rules").is_dir()
    assert (scope.topics_root / "vendors").is_dir()
    assert (scope.topics_root / "archived").is_dir()
    assert (scope.session_root / "recent-turns.md").exists()
    assert (scope.session_root / "request-context.md").exists()
    assert (scope.session_root / "session-memory.md").exists()
    assert (scope.session_root / "recalled-memory.md").exists()


def test_recent_turns_are_trimmed_to_latest_fifteen_entries(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_recent_turns_are_trimmed_to_latest_fifteen_entries
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)

    for turn_index in range(20):
        append_recent_turn(
            scope,
            actor="user",
            summary=f"turn-{turn_index}",
            occurred_at=f"2026-04-14T10:{turn_index:02d}:00Z",
        )

    payload = read_working_set_payload(scope.session_root / "recent-turns.md")

    assert [entry["summary"] for entry in payload] == [
        f"turn-{turn_index}" for turn_index in range(5, 20)
    ]


def test_request_context_and_session_memory_are_rewritten_for_current_scope(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_request_context_and_session_memory_are_rewritten_for_current_scope
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path)
    ensure_memory_workspace(scope)

    rewrite_request_context(
        scope,
        {
            "page": "dashboard",
            "artifact_id": "artifact_1",
            "selected_ids": ["txn_1"],
        },
    )
    rewrite_session_memory(
        scope,
        {
            "open_questions": ["which supplier was corrected"],
            "surfaced_topic_slugs": ["rule-amazon-ads"],
        },
    )

    request_context = read_working_set_payload(scope.session_root / "request-context.md")
    session_memory = read_working_set_payload(scope.session_root / "session-memory.md")

    assert request_context["artifact_id"] == "artifact_1"
    assert session_memory["surfaced_topic_slugs"] == ["rule-amazon-ads"]


def test_default_memory_root_uses_runtime_directory_instead_of_repository_memory_root(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_default_memory_root_uses_runtime_directory_instead_of_repository_memory_root
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    settings = load_memory_settings(env={}, cwd=tmp_path)
    scope = build_memory_scope(_build_auth_context(), root=settings.root)

    ensure_memory_workspace(scope)

    assert settings.root == tmp_path / ".keeya-runtime" / "memory"
    assert scope.company_root.exists()
    assert not (tmp_path / "memory").exists()
