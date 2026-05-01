from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_api.memory.files import ensure_memory_workspace, read_working_set_payload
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
from migrations.schema import companies, metadata, sessions, user_company_access, users


def _create_app() -> FastAPI:
    return create_app()


def _seed_memory_auth_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'memory_generic_topics_auth.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_owner_1", "email": "owner@example.com"},
                {"id": "user_finance_1", "email": "finance@example.com"},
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
            ],
        )
    engine.dispose()
    return database_url


def _memory_auth_headers(session_id: str = "web:desktop:owner-session") -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _build_auth_context(
    *,
    actor_id: str = "user_owner_1",
    user_id: str = "user_owner_1",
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
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier(session_raw, Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _write_generic_topic(
    path: Path,
    *,
    slug: str,
    topic_type: str,
    description: str,
    body: str,
    extra_metadata: dict[str, str] | None = None,
) -> None:
    metadata_lines = [
        "---",
        f"name: {slug}",
        f"description: {description}",
        f"type: {topic_type}",
        "company_id: company_demo",
        "status: active",
        "source: verifier",
        "source_channel: system",
        "actor_id: memory_scheduler",
        "created_at: 2026-04-22T08:00:00Z",
        "updated_at: 2026-04-22T09:00:00Z",
        "tags:",
        f"  - {topic_type}",
    ]
    for key, value in (extra_metadata or {}).items():
        metadata_lines.append(f"{key}: {value}")
    metadata_lines.extend(["---", "", body, ""])
    path.write_text("\n".join(metadata_lines), encoding="utf-8")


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


def test_reference_topic_route_supports_create_detail_recall_and_lifecycle(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_reference_topic_route_supports_create_detail_recall_and_lifecycle
    确认 reference topic 已经具备正式支持闭环：
    可以通过管理面创建、读取详情、被 recall 命中，并完成 archive/reactivate 生命周期操作。
    """

    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    client = TestClient(_create_app())

    create_response = client.post(
        "/api/memory/topics",
        headers=_memory_auth_headers(),
        json={
            "topic_type": "reference",
            "name": "Bank CSV import reference",
            "description": "Reference for monthly bank CSV import expectations",
            "body": (
                "Reference: Monthly bank CSV imports must preserve booked date, "
                "currency, and amount columns before downstream matching."
            ),
            "tags": ["reference", "bank", "import"],
            "metadata": {"origin": "finance_playbook"},
        },
    )

    assert create_response.status_code == 201
    created_topic = create_response.json()["topic"]
    assert create_response.json()["created"] is True
    assert created_topic["topic_type"] == "reference"
    assert created_topic["directory_name"] == "reference"
    assert created_topic["metadata"]["origin"] == "finance_playbook"

    detail_response = client.get(
        f"/api/memory/topics/reference/{created_topic['slug']}",
        headers=_memory_auth_headers(),
    )

    assert detail_response.status_code == 200
    assert "Monthly bank CSV imports" in detail_response.json()["topic"]["body"]

    recall_response = client.post(
        "/api/memory/recall",
        headers=_memory_auth_headers(),
        json={
            "query": "bank csv import reference",
            "top_k": 5,
            "already_surfaced": [],
            "surfaced_bytes": 0,
        },
    )

    assert recall_response.status_code == 200
    assert any(hit["topic_type"] == "reference" for hit in recall_response.json()["hits"])

    archive_response = client.post(
        f"/api/memory/topics/reference/{created_topic['slug']}/archive",
        headers=_memory_auth_headers(),
    )
    assert archive_response.status_code == 200
    assert archive_response.json()["topic"]["status"] == "archived"

    reactivate_response = client.post(
        f"/api/memory/topics/reference/{created_topic['slug']}/reactivate",
        headers=_memory_auth_headers(),
    )
    assert reactivate_response.status_code == 200
    assert reactivate_response.json()["topic"]["status"] == "active"


@pytest.mark.parametrize(
    ("topic_type", "name", "description", "body"),
    [
        (
            "feedback",
            "Chinese reply preference",
            "User prefers Chinese collaboration replies",
            "Rule: Respond in Chinese for normal collaboration turns.",
        ),
        (
            "project",
            "April close freeze",
            "Project requires accounting close freeze before posting",
            "Constraint: Freeze posting changes during accounting close week.",
        ),
        (
            "user",
            "User background",
            "User identifies as finance manager",
            "Profile: The user described themselves as a finance manager.",
        ),
    ],
)
def test_manual_generic_topics_support_create_and_refresh_pinned_profile(
    tmp_path: Path,
    topic_type: str,
    name: str,
    description: str,
    body: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_manual_generic_topics_support_create_and_refresh_pinned_profile
    确认 feedback / project / user 三类 generic topic 不再只有自动晋升，
    也可以由正式管理面写入，并且会同步刷新 pinned profile。
    """

    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    client = TestClient(_create_app())

    response = client.post(
        "/api/memory/topics",
        headers=_memory_auth_headers(),
        json={
            "topic_type": topic_type,
            "name": name,
            "description": description,
            "body": body,
            "tags": [topic_type, "manual_library"],
        },
    )

    assert response.status_code == 201
    topic_payload = response.json()["topic"]
    pinned_profile = read_working_set_payload(scope.company_root / "pinned" / "stable-profile.md")

    assert topic_payload["topic_type"] == topic_type
    assert any(entry["slug"] == topic_payload["slug"] for entry in pinned_profile[topic_type])


def test_writeback_managed_topics_are_listable_and_lifecycle_mutable_but_reject_manual_create(
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_writeback_managed_topics_are_listable_and_lifecycle_mutable_but_reject_manual_create
    确认 vendors / invoices / banks 三类 topic 已有正式管理闭环：
    可以在管理面查看和做 archive/reactivate，但仍然拒绝任意人工创建，
    保持 OCR/checker 的受控写回边界不被绕开。
    """

    scope = build_memory_scope(_build_auth_context(), root=tmp_path / "runtime-memory")
    ensure_memory_workspace(scope)
    _write_generic_topic(
        scope.topics_root / "vendors" / "vendor-amazon-alias.md",
        slug="vendor-amazon-alias",
        topic_type="vendor_alias",
        description="Amazon alias should map to the canonical vendor name",
        body="Alias: AMZN Mktp EU -> Amazon Marketplace Europe.",
        extra_metadata={
            "vendor_name": "Amazon Marketplace Europe",
            "normalized_alias": "AMZN Mktp EU",
            "confidence": "0.99",
        },
    )
    _write_generic_topic(
        scope.topics_root / "invoices" / "invoice-layout-demo.md",
        slug="invoice-layout-demo",
        topic_type="invoice_layout",
        description="Known invoice layout for demo supplier",
        body="Layout: The VAT number appears in the upper-right corner.",
        extra_metadata={
            "siret": "55210055400013",
            "layout_signature": "demo-layout-signature",
        },
    )
    _write_generic_topic(
        scope.topics_root / "banks" / "bank-format-demo.md",
        slug="bank-format-demo",
        topic_type="bank_format",
        description="Known bank CSV format for demo bank",
        body="Format: booked_at, description, amount columns are mandatory.",
        extra_metadata={
            "bank_brand": "Demo Bank",
            "account_pattern": "FR76****1234",
            "header_signature": "date,description,amount",
            "parser_used": "csv_v1",
        },
    )
    client = TestClient(_create_app())

    list_response = client.get(
        "/api/memory/topics",
        headers=_memory_auth_headers(),
        params={"topic_type": "vendor_alias"},
    )

    assert list_response.status_code == 200
    assert [item["slug"] for item in list_response.json()["items"]] == ["vendor-amazon-alias"]

    archive_response = client.post(
        "/api/memory/topics/vendors/vendor-amazon-alias/archive",
        headers=_memory_auth_headers(),
    )

    assert archive_response.status_code == 200
    assert archive_response.json()["topic"]["status"] == "archived"

    reactivate_response = client.post(
        "/api/memory/topics/vendors/vendor-amazon-alias/reactivate",
        headers=_memory_auth_headers(),
    )

    assert reactivate_response.status_code == 200
    assert reactivate_response.json()["topic"]["status"] == "active"

    create_response = client.post(
        "/api/memory/topics",
        headers=_memory_auth_headers(),
        json={
            "topic_type": "vendor_alias",
            "name": "Illegal vendor alias",
            "description": "This should be rejected because vendor_alias is writeback-only",
            "body": "Alias: demo alias",
            "tags": ["vendor_alias"],
        },
    )

    assert create_response.status_code == 400
    assert "manual mutation" in create_response.json()["detail"]
