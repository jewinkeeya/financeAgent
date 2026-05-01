from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update

from keeya_api.app import create_app
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.memory.files import ensure_memory_workspace, read_working_set_payload
from keeya_api.memory.scope import build_memory_scope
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
from migrations.schema import companies, user_company_access, metadata, sessions, users


def _create_app() -> FastAPI:
    return create_app()


def _seed_memory_auth_runtime_db(tmp_path: Path) -> str:
    """为 memory 集成测试准备真实 session 鉴权数据。"""

    database_url = f"sqlite:///{tmp_path / 'memory_auth_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_owner_1", "email": "owner@example.com"},
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                    "share_scope": None,
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                    "share_scope": None,
                },
                {
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                    "share_scope": None,
                },
                {
                    "id": "share:approval:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-1",
                        "scope_code": "approval_context_only",
                        "permissions": ["task.view_self"],
                        "reviewer_email": "reviewer@example.com",
                        "resource_ids": [],
                    },
                },
                {
                    "id": "share:report:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-1",
                        "scope_code": "report_detail",
                        "permissions": ["task.view_self"],
                        "reviewer_email": "reviewer@example.com",
                        "resource_ids": [],
                    },
                },
            ],
        )
    engine.dispose()
    return database_url


def _update_share_session_scope(
    database_url: str,
    *,
    session_id: str,
    share_link_id: str,
    scope_code: str,
    permissions: list[str],
) -> None:
    """更新 share session 的持久化 scope，模拟同一会话在不同分享链接下的恢复结果。"""

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 这里直接改 session 行，是为了让 API 仍然走“从数据库恢复 share_scope”
        # 的真实链路，而不是回退到请求级环境变量覆盖。
        connection.execute(
            update(sessions)
            .where(sessions.c.id == session_id)
            .values(
                share_scope={
                    "share_link_id": share_link_id,
                    "scope_code": scope_code,
                    "permissions": permissions,
                    "reviewer_email": "reviewer@example.com",
                    "resource_ids": [],
                }
            )
        )
    engine.dispose()


def _memory_auth_headers(
    *,
    actor_id: str = "user_owner_1",
    user_id: str = "user_owner_1",
    role: str = "owner",
    channel: str = "desktop",
    company_id: str = "company_demo",
    session_id: str | None = None,
) -> dict[str, str]:
    del user_id, role, channel, company_id
    resolved_session_id = session_id
    if resolved_session_id is None:
        resolved_session_id = {
            "user_owner_1": "web:desktop:owner-session",
            "user_finance_1": "web:desktop:finance-session",
            "user_employee_1": "web:desktop:employee-session",
            "reviewer@example.com": "share:approval:reviewer-session",
        }[actor_id]
    return {
        "X-Keeya-Session-Id": resolved_session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _build_auth_context(
    *,
    actor_id: str = "user_owner_1",
    user_id: str = "user_owner_1",
    channel: Channel = Channel.DESKTOP,
    session_raw: str = "web:desktop:owner-session",
) -> AuthContext:
    return AuthContext(
        user_id=user_id,
        actor_id=actor_id,
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.OWNER,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query", "memory.rule_write"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=channel,
        session_id=parse_session_identifier(session_raw, channel),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _build_share_auth_context(
    *,
    session_raw: str,
    permissions: list[str],
    scope_code: str,
    share_link_id: str = "share-link-1",
) -> AuthContext:
    return AuthContext(
        user_id="reviewer@example.com",
        actor_id="reviewer@example.com",
        actor_type=ActorType.REVIEWER,
        company_id="company_demo",
        role=AppRole.EXTERNAL_REVIEWER,
        data_scope=DataScope.SHARE_LIMITED,
        allowed_actions=permissions,
        llm_view_scope=LlmViewScope.SHARE_LIMITED,
        masking_policy=MaskingPolicy.STRICT_MASK,
        channel=Channel.SHARE,
        session_id=parse_session_identifier(session_raw, Channel.SHARE),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=ShareScopeContract(
            share_link_id=share_link_id,
            scope_code=scope_code,
            permissions=permissions,
            reviewer_email="reviewer@example.com",
        ),
    )


def _write_topic(path: Path, *, slug: str, description: str) -> None:
    path.write_text(
        "\n".join(
            [
                "---",
                f"name: {slug}",
                f"description: {description}",
                "type: rule",
                "company_id: company_demo",
                "status: active",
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
                "Internal note: only finance members should see the raw file path.",
            ]
        ),
        encoding="utf-8",
    )


@pytest.fixture(autouse=True)
def _memory_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = _seed_memory_auth_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "runtime-memory"))
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_memory_runtime_status_route_returns_effective_settings() -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_runtime_status_route_returns_effective_settings
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(_create_app())

    response = client.get("/api/memory/runtime", headers=_memory_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["settings"]["enabled"] is True
    assert payload["settings"]["recall_enabled"] is True
    assert payload["settings"]["scheduler_interval_minutes"] == 10
    assert payload["scope"]["company_id"] == "company_demo"
    assert payload["scope"]["actor_id"] == "user_owner_1"


def test_memory_runtime_routes_allow_finance_role() -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_runtime_routes_allow_finance_role
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(_create_app())

    response = client.get(
        "/api/memory/runtime",
        headers=_memory_auth_headers(
            actor_id="user_finance_1",
            user_id="user_finance_1",
            role="finance",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["scope"]["actor_id"] == "user_finance_1"


def test_memory_recall_route_short_circuits_when_recall_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_recall_route_short_circuits_when_recall_disabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    session_id = "web:desktop:owner-session"
    os_path = tmp_path / "runtime-memory"
    expected_scope = build_memory_scope(
        _build_auth_context(session_raw=session_id),
        root=os_path,
    )
    assert expected_scope.session_root.exists() is False

    monkeypatch.setenv("KEEYA_MEMORY_RECALL_ENABLED", "false")
    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(session_id=session_id),
        json={"query": "Amazon Ads spend", "top_k": 5},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["executed"] is False
    assert payload["blocked_by"] == "recall_disabled"
    assert payload["hits"] == []
    assert expected_scope.session_root.exists() is False


def test_memory_recall_route_writes_recalled_memory_for_owner_session(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_recall_route_writes_recalled_memory_for_owner_session
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    session_id = "web:desktop:owner-session"
    runtime_root = tmp_path / "runtime-memory"
    scope = build_memory_scope(
        _build_auth_context(session_raw=session_id),
        root=runtime_root,
    )
    ensure_memory_workspace(scope)
    _write_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        description="Amazon Ads marketing spend should map to PCG 623400",
    )

    client = TestClient(_create_app())
    response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(session_id=session_id),
        json={"query": "How should we classify recurring Amazon Ads spend?", "top_k": 5},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["executed"] is True
    assert [hit["slug"] for hit in payload["hits"]] == ["rule-amazon-ads"]
    recalled_payload = read_working_set_payload(scope.session_root / "recalled-memory.md")
    assert [hit["slug"] for hit in recalled_payload] == ["rule-amazon-ads"]


def test_memory_recall_route_allows_approval_context_share_session_and_writes_isolated_working_set(
    tmp_path: Path,
) -> None:
    # 这个场景守护的是第二包的唯一 allow-path：share scoped reviewer 只在
    # `approval_context_only` 下能做 recall，而且命中结果必须写进自己的 scope，
    # 不能泄露内部路径或复用 member working set。
    """
    测试说明：
    测试场景标识：
    test_memory_recall_route_allows_approval_context_share_session_and_writes_isolated_working_set
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    session_id = "share:approval:reviewer-session"
    runtime_root = tmp_path / "runtime-memory"
    owner_scope = build_memory_scope(_build_auth_context(), root=runtime_root)
    reviewer_scope = build_memory_scope(
        _build_share_auth_context(
            session_raw=session_id,
            permissions=["task.view_self"],
            scope_code="approval_context_only",
        ),
        root=runtime_root,
    )
    ensure_memory_workspace(reviewer_scope)
    _write_topic(
        reviewer_scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        description="Amazon Ads marketing spend should map to PCG 623400",
    )
    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(
            actor_id="reviewer@example.com",
            user_id="reviewer@example.com",
            session_id=session_id,
        ),
        json={"query": "How should we classify recurring Amazon Ads spend?", "top_k": 5},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["executed"] is True
    assert payload["scope"]["session_root"] == str(reviewer_scope.session_root)
    assert owner_scope.session_root != reviewer_scope.session_root
    assert [hit["slug"] for hit in payload["hits"]] == ["rule-amazon-ads"]
    assert payload["hits"][0]["relative_path"] == ""
    assert "Internal note:" not in payload["hits"][0]["excerpt"]
    recalled_payload = read_working_set_payload(reviewer_scope.session_root / "recalled-memory.md")
    assert [hit["slug"] for hit in recalled_payload] == ["rule-amazon-ads"]
    assert recalled_payload[0]["relative_path"] == ""
    assert "Internal note:" not in recalled_payload[0]["excerpt"]
    assert owner_scope.session_root.exists() is False


def test_memory_recall_route_denies_non_approval_share_scope(
) -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_recall_route_denies_non_approval_share_scope
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(
            actor_id="reviewer@example.com",
            user_id="reviewer@example.com",
            session_id="share:report:reviewer-session",
        ),
        json={"query": "Amazon Ads spend", "top_k": 5},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scope is not allowed for memory recall"


def test_memory_recall_route_isolates_working_set_between_different_share_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 这里守护的是 merge-plan 要求的第二层隔离：即使 reviewer 沿用同一个 raw session_id，
    # 只要 share scope 发生变化，系统也必须切到新的 working set 目录，避免不同分享链接
    # 在 `recalled-memory.md` 上相互覆盖。测试通过两次 recall 直接验证最终落盘路径，
    # 比只断言 scope digest 更能防止未来有人把 share_scope 从 scope key 中移除。
    """
    测试说明：
    测试场景标识：
    test_memory_recall_route_isolates_working_set_between_different_share_links
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    session_id = "share:approval:reviewer-session"
    runtime_root = tmp_path / "runtime-memory"
    first_scope = build_memory_scope(
        _build_share_auth_context(
            session_raw=session_id,
            permissions=["task.view_self"],
            scope_code="approval_context_only",
            share_link_id="share-link-1",
        ),
        root=runtime_root,
    )
    second_scope = build_memory_scope(
        _build_share_auth_context(
            session_raw=session_id,
            permissions=["task.view_self"],
            scope_code="approval_context_only",
            share_link_id="share-link-2",
        ),
        root=runtime_root,
    )
    ensure_memory_workspace(first_scope)
    _write_topic(
        first_scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        description="Amazon Ads marketing spend should map to PCG 623400",
    )
    client = TestClient(_create_app())

    database_url = os.environ["KEEYA_DATABASE_URL"]
    _update_share_session_scope(
        database_url,
        session_id=session_id,
        share_link_id="share-link-1",
        scope_code="approval_context_only",
        permissions=["task.view_self"],
    )
    first_response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(
            actor_id="reviewer@example.com",
            user_id="reviewer@example.com",
            session_id=session_id,
        ),
        json={"query": "How should we classify recurring Amazon Ads spend?", "top_k": 5},
    )

    _update_share_session_scope(
        database_url,
        session_id=session_id,
        share_link_id="share-link-2",
        scope_code="approval_context_only",
        permissions=["task.view_self"],
    )
    second_response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(
            actor_id="reviewer@example.com",
            user_id="reviewer@example.com",
            session_id=session_id,
        ),
        json={"query": "How should we classify recurring Amazon Ads spend?", "top_k": 5},
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert first_scope.session_root != second_scope.session_root
    assert first_response.json()["scope"]["session_root"] == str(first_scope.session_root)
    assert second_response.json()["scope"]["session_root"] == str(second_scope.session_root)
    assert (first_scope.session_root / "recalled-memory.md").exists() is True
    assert (second_scope.session_root / "recalled-memory.md").exists() is True


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/memory/runtime", None),
        ("POST", "/api/memory/maintenance/tick", {"force": False}),
        ("GET", "/api/memory/rules", None),
        ("GET", "/api/memory/rules/rule-amazon-ads", None),
        ("POST", "/api/memory/rules/rule-amazon-ads/archive", None),
        ("POST", "/api/memory/rules/rule-amazon-ads/reactivate", None),
    ],
)
def test_memory_management_routes_deny_share_scoped_session(
    method: str,
    path: str,
    body: dict[str, object] | None,
) -> None:
    # recall 是本包唯一允许的 share 例外；runtime、tick、rules 和 rules detail
    # 继续必须由统一 `share_mode=deny` 拦下。这里用参数化一次性覆盖管理面入口，
    # 防止后续有人为 recall 开洞时误把整个 `/api/memory/**` 一并放松。
    """
    测试说明：
    测试场景标识：
    test_memory_management_routes_deny_share_scoped_session
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(_create_app())

    response = client.request(
        method,
        path,
        headers=_memory_auth_headers(
            actor_id="reviewer@example.com",
            session_id="share:approval:reviewer-session",
        ),
        json=body,
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


def test_memory_runtime_routes_deny_employee_role() -> None:
    """
    测试说明：
    测试场景标识：
    test_memory_runtime_routes_deny_employee_role
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(_create_app())

    response = client.get(
        "/api/memory/runtime",
        headers=_memory_auth_headers(
            actor_id="user_employee_1",
            user_id="user_employee_1",
            role="employee",
        ),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"
