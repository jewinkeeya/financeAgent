from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.memory.files import ensure_memory_workspace
from keeya_api.memory.recall import recall_topics
from keeya_api.memory.rule_topics import find_active_rule_topic
from keeya_api.memory.scope import build_memory_scope
from keeya_api.utils.text import normalize_text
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
from migrations.schema import companies, user_company_access, metadata, sessions, users


def _create_app() -> FastAPI:
    return create_app()


def _seed_memory_auth_runtime_db(tmp_path: Path) -> str:
    """为 rule topic 集成测试准备真实 session 鉴权数据。"""

    database_url = f"sqlite:///{tmp_path / 'memory_rule_topics_auth.db'}"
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
                        "resource_ids": [],
                    },
                },
            ],
        )
    engine.dispose()
    return database_url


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


def _write_rule_topic(
    path: Path,
    *,
    slug: str,
    counterparty_normalized: str,
    pcg_code: str,
    status: str = "active",
    industry_type: str = "service",
) -> None:
    normalized_counterparty = normalize_text(counterparty_normalized)
    path.write_text(
        "\n".join(
            [
                "---",
                f"name: {slug}",
                f"description: {counterparty_normalized} defaults to PCG {pcg_code}",
                "type: rule",
                "company_id: company_demo",
                f"status: {status}",
                "source: reviewer",
                "source_channel: share",
                f"counterparty_normalized: {normalized_counterparty}",
                f"industry_type: {industry_type}",
                f"pcg_code: {pcg_code}",
                "apply_to_future: true",
                "confidence: 1",
                "hit_count: 0",
                "created_at: 2026-04-14T08:00:00Z",
                "updated_at: 2026-04-14T09:00:00Z",
                "tags:",
                "  - marketing",
                "  - amazon",
                "---",
                "",
                f"Rule: classify `{normalized_counterparty}` as `{pcg_code}`.",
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


def test_rule_topic_list_and_detail_expose_active_and_archived_records(
    tmp_path: Path,
) -> None:
    # 这里先把 active / archived 两种形态都写进同一企业目录，保证后续 API 设计
    # 不是只围绕 happy path 的 active topic，而是真正支撑管理面的最小可见性矩阵。
    """
    测试说明：
    测试场景标识：
    test_rule_topic_list_and_detail_expose_active_and_archived_records
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="active",
    )
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-archived.md",
        slug="rule-archived",
        counterparty_normalized="office supplies",
        pcg_code="606400",
        status="archived",
    )

    client = TestClient(_create_app())

    list_response = client.get("/api/memory/rules", headers=_memory_auth_headers())

    assert list_response.status_code == 200
    list_payload = list_response.json()
    assert {(item["slug"], item["status"]) for item in list_payload["items"]} == {
        ("rule-amazon-ads", "active"),
        ("rule-archived", "archived"),
    }

    archived_response = client.get(
        "/api/memory/rules",
        headers=_memory_auth_headers(),
        params={"status": "archived"},
    )

    assert archived_response.status_code == 200
    archived_payload = archived_response.json()
    assert [item["slug"] for item in archived_payload["items"]] == ["rule-archived"]

    detail_response = client.get(
        "/api/memory/rules/rule-archived",
        headers=_memory_auth_headers(),
    )

    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["rule"]["status"] == "archived"
    assert "Rule: classify `OFFICE SUPPLIES` as `606400`." in detail_payload["rule"]["body"]


def test_rule_topic_create_route_writes_new_rule_and_refreshes_memory_hook(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_create_route_writes_new_rule_and_refreshes_memory_hook
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/rules",
        headers=_memory_auth_headers(),
        json={
            "counterparty_name": "Amazon Ads Europe",
            "industry_type": "service",
            "pcg_code": "623400",
            "reasoning": "Finance wants the library rule to default recurring Amazon Ads charges.",
            "confidence": 1.0,
            "apply_to_future": True,
        },
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["created"] is True
    assert payload["updated"] is False
    assert payload["rule"]["pcg_code"] == "623400"
    created_path = scope.topics_root / "rules" / f"{payload['rule']['slug']}.md"
    assert created_path.exists() is True
    memory_index = (scope.company_root / "MEMORY.md").read_text(encoding="utf-8")
    assert f"topics/rules/{payload['rule']['slug']}.md" in memory_index


def test_rule_topic_update_route_overwrites_existing_mapping_and_body(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_update_route_overwrites_existing_mapping_and_body
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="active",
    )
    client = TestClient(_create_app())

    response = client.put(
        "/api/memory/rules/rule-amazon-ads",
        headers=_memory_auth_headers(),
        json={
            "counterparty_name": "Amazon Ads Europe",
            "industry_type": "service",
            "pcg_code": "626000",
            "reasoning": "Updated chart mapping after finance review.",
            "confidence": 0.95,
            "apply_to_future": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["created"] is False
    assert payload["updated"] is True
    assert payload["rule"]["slug"] == "rule-amazon-ads"
    assert payload["rule"]["pcg_code"] == "626000"
    assert "Updated chart mapping after finance review." in payload["rule"]["body"]


def test_archive_rule_topic_hides_it_from_lookup_recall_and_memory_hook(
    tmp_path: Path,
) -> None:
    # 这个测试守护的不是“接口返回 200”，而是 archive 之后整个 rule topic 生效语义
    # 都要一起变化：lookup、prompt recall 和 MEMORY 索引都必须同步失效。
    """
    测试说明：
    测试场景标识：
    test_archive_rule_topic_hides_it_from_lookup_recall_and_memory_hook
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="active",
    )
    memory_index_path = scope.company_root / "MEMORY.md"
    memory_index_path.write_text(
        "# Memory Index\n\n## rules\n- topics/rules/rule-amazon-ads.md: Amazon Ads default rule\n",
        encoding="utf-8",
    )

    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/rules/rule-amazon-ads/archive",
        headers=_memory_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["changed"] is True
    assert payload["rule"]["status"] == "archived"
    assert (
        find_active_rule_topic(
            scope,
            counterparty_name="Amazon Ads Europe",
            industry_type="service",
        )
        is None
    )
    assert (
        recall_topics(
            scope,
            query="How should we classify recurring Amazon Ads spend?",
            already_surfaced=set(),
            top_k=5,
        )
        == []
    )
    assert "topics/rules/rule-amazon-ads.md" not in memory_index_path.read_text(encoding="utf-8")


def test_reactivate_rule_topic_restores_lookup_recall_and_memory_hook(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_reactivate_rule_topic_restores_lookup_recall_and_memory_hook
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="archived",
    )

    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/rules/rule-amazon-ads/reactivate",
        headers=_memory_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["changed"] is True
    assert payload["rule"]["status"] == "active"

    lookup_hit = find_active_rule_topic(
        scope,
        counterparty_name="Amazon Ads Europe",
        industry_type="service",
    )
    assert lookup_hit is not None
    assert lookup_hit.slug == "rule-amazon-ads"

    recall_hits = recall_topics(
        scope,
        query="How should we classify recurring Amazon Ads spend?",
        already_surfaced=set(),
        top_k=5,
    )
    assert [hit.slug for hit in recall_hits] == ["rule-amazon-ads"]
    memory_index = (scope.company_root / "MEMORY.md").read_text(encoding="utf-8")
    assert "topics/rules/rule-amazon-ads.md" in memory_index


def test_rule_topic_archive_and_reactivate_are_idempotent(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_archive_and_reactivate_are_idempotent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="active",
    )

    client = TestClient(_create_app())

    first_archive = client.post(
        "/api/memory/rules/rule-amazon-ads/archive",
        headers=_memory_auth_headers(),
    )
    second_archive = client.post(
        "/api/memory/rules/rule-amazon-ads/archive",
        headers=_memory_auth_headers(),
    )

    assert first_archive.status_code == 200
    assert second_archive.status_code == 200
    assert first_archive.json()["changed"] is True
    assert second_archive.json()["changed"] is False

    first_reactivate = client.post(
        "/api/memory/rules/rule-amazon-ads/reactivate",
        headers=_memory_auth_headers(),
    )
    second_reactivate = client.post(
        "/api/memory/rules/rule-amazon-ads/reactivate",
        headers=_memory_auth_headers(),
    )

    assert first_reactivate.status_code == 200
    assert second_reactivate.status_code == 200
    assert first_reactivate.json()["changed"] is True
    assert second_reactivate.json()["changed"] is False


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/memory/rules"),
        ("get", "/api/memory/rules/rule-amazon-ads"),
        ("post", "/api/memory/rules/rule-amazon-ads/archive"),
        ("post", "/api/memory/rules/rule-amazon-ads/reactivate"),
    ],
)
def test_rule_topic_routes_deny_share_scoped_session(
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_routes_deny_share_scoped_session
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="active",
    )
    client = TestClient(_create_app())

    response = getattr(
        client,
        method,
    )(path, headers=_memory_auth_headers(actor_id="reviewer@example.com"))

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/memory/rules"),
        ("get", "/api/memory/rules/rule-amazon-ads"),
        ("post", "/api/memory/rules/rule-amazon-ads/archive"),
        ("post", "/api/memory/rules/rule-amazon-ads/reactivate"),
    ],
)
def test_rule_topic_routes_deny_employee_role(
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_routes_deny_employee_role
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_rule_topic(
        scope.topics_root / "rules" / "rule-amazon-ads.md",
        slug="rule-amazon-ads",
        counterparty_normalized="amazon ads europe",
        pcg_code="623400",
        status="active",
    )
    client = TestClient(_create_app())

    response = getattr(client, method)(
        path,
        headers=_memory_auth_headers(
            actor_id="user_employee_1",
            user_id="user_employee_1",
            role="employee",
        ),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/memory/rules/rule-missing"),
        ("post", "/api/memory/rules/rule-missing/archive"),
        ("post", "/api/memory/rules/rule-missing/reactivate"),
    ],
)
def test_rule_topic_routes_return_404_for_missing_slug(
    method: str,
    path: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_rule_topic_routes_return_404_for_missing_slug
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(_create_app())

    response = getattr(client, method)(path, headers=_memory_auth_headers())

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/memory/rules/rule-broken"),
        ("post", "/api/memory/rules/rule-broken/archive"),
        ("post", "/api/memory/rules/rule-broken/reactivate"),
    ],
)
def test_rule_topic_detail_and_mutation_fail_closed_when_frontmatter_is_invalid(
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    # 这条回归专门锁定 reviewer 提醒的坏 frontmatter 分支，避免后续有人把
    # detail/mutation 改成静默跳过或“顺手修复”坏文件，破坏 fail-closed 约束。
    """
    测试说明：
    测试场景标识：
    test_rule_topic_detail_and_mutation_fail_closed_when_frontmatter_is_invalid
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    (scope.topics_root / "rules" / "rule-broken.md").write_text(
        "---\nname: broken\ndescription: missing rule metadata\nstatus: active\n---\n",
        encoding="utf-8",
    )
    client = TestClient(_create_app())

    response = getattr(client, method)(path, headers=_memory_auth_headers())

    assert response.status_code == 409


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/memory/rules/rule-broken"),
        ("post", "/api/memory/rules/rule-broken/archive"),
    ],
)
def test_rule_topic_routes_fail_closed_for_invalid_frontmatter(
    tmp_path: Path,
    method: str,
    path: str,
) -> None:
    # 这里专门守护 merge-plan 的 fail-closed 边界：topic 文件坏了时，管理面必须显式报错，
    # 不能静默跳过、自动补建或偷偷修复，否则 reviewer 无法分辨是“没有 topic”还是“topic 已损坏”。
    """
    测试说明：
    测试场景标识：
    test_rule_topic_routes_fail_closed_for_invalid_frontmatter
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    (scope.topics_root / "rules" / "rule-broken.md").write_text(
        "\n".join(
            [
                "---",
                "name: rule-broken",
                "description: broken topic missing status",
                "type: rule",
                "company_id: company_demo",
                "source: reviewer",
                "source_channel: share",
                "counterparty_normalized: amazon ads europe",
                "industry_type: service",
                "pcg_code: 623400",
                "apply_to_future: true",
                "confidence: 1",
                "hit_count: 0",
                "created_at: 2026-04-14T08:00:00Z",
                "updated_at: 2026-04-14T09:00:00Z",
                "---",
                "",
                "Rule: malformed topic without lifecycle status.",
            ]
        ),
        encoding="utf-8",
    )

    client = TestClient(_create_app())
    response = getattr(client, method)(path, headers=_memory_auth_headers())

    assert response.status_code == 409
