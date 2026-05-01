"""公司设置与 Teams 同步 API 测试。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import app
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.teams.sync import (
    MicrosoftGraphTeamsSyncProvider,
    TeamsDirectoryMember,
    TeamsSyncProviderError,
)
from migrations.schema import (
    audit_logs,
    bank_accounts,
    companies,
    company_accounting_profiles,
    company_activation_invitations,
    company_teams_integrations,
    metadata,
    team_sync_runs,
    teams_user_bindings,
    user_company_access,
    users,
)


def _seed_settings_runtime_db(tmp_path: Path) -> str:
    """初始化设置页 API 测试需要的最小数据库。"""

    database_url = f"sqlite:///{tmp_path / 'settings_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert().values(
                id="company_demo",
                name="Demo Company",
                main_business_code="651",
                company_scale_code="10_50",
                default_locale="en-US",
            )
        )
        connection.execute(
            users.insert(),
            [
                {
                    "id": "user_owner_1",
                    "email": "owner@example.com",
                    "name": "Owner One",
                },
                {
                    "id": "user_finance_1",
                    "email": "finance@example.com",
                    "name": "Finance One",
                },
                {
                    "id": "user_employee_1",
                    "email": "employee@example.com",
                    "name": "Employee One",
                },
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
                    "id": "membership_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "sme_employee",
                },
            ],
        )
        connection.execute(
            metadata.tables["sessions"].insert(),
            [
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "share:settings:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-1",
                        "scope_code": "report_detail",
                        "permissions": ["task.view_self"],
                        "resource_ids": [],
                    },
                },
            ],
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_finance",
                company_id="company_demo",
                user_id="user_finance_1",
                teams_user_id="teams-finance",
                teams_tenant_id="tenant-1",
                teams_object_id="object-finance",
                teams_user_name="Finance One",
                binding_status="active",
                matched_by="tid_oid",
            )
        )
        connection.execute(
            company_activation_invitations.insert().values(
                id="invite_company_demo",
                company_id="company_demo",
                target_email="owner@example.com",
                invite_code_digest="AB12CD34",
                delivery_mode="manual_code",
                status="activated",
                expires_at=datetime(2026, 12, 31, tzinfo=UTC),
            )
        )
    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def settings_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_settings_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_SECRET_ENCRYPTION_KEY", "unit-test-secret")
    reset_engine_cache()
    yield
    reset_engine_cache()


def _owner_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:owner-session"}


def _finance_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:finance-session"}


def _employee_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:employee-session"}


def _share_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "share:settings:reviewer-session"}


def test_company_profile_get_and_patch() -> None:
    """
    测试说明：
    测试场景标识：
    test_company_profile_get_and_patch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    get_response = client.get("/company/profile", headers=_owner_headers())

    assert get_response.status_code == 200
    payload = get_response.json()
    assert payload["company_name"] == "Demo Company"
    assert payload["main_business_code"] == "651"
    assert payload["company_scale_code"] == "10_50"
    assert payload["default_locale"] == "en-US"
    assert payload["activation_invite_code"] == "AB12CD34"
    assert "personal_account" not in payload
    assert "locale_options" not in payload

    patch_response = client.patch(
        "/company/profile",
        headers=_owner_headers(),
        json={
            "company_name": "Updated Company",
            "main_business_code": "652",
            "company_scale_code": "50_250",
            "default_locale": "fr-FR",
        },
    )

    assert patch_response.status_code == 200
    patch_payload = patch_response.json()
    assert patch_payload["company_name"] == "Updated Company"
    assert patch_payload["main_business_code"] == "652"
    assert patch_payload["company_scale_code"] == "50_250"
    assert patch_payload["default_locale"] == "fr-FR"
    assert patch_payload["activation_invite_code"] == "AB12CD34"

def test_legacy_settings_company_endpoint_is_not_available() -> None:
    """
    测试说明：
    测试场景标识：
    test_legacy_settings_company_endpoint_is_not_available
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get("/settings/company", headers=_owner_headers())

    assert response.status_code == 404


def test_company_settings_rejects_removed_chinese_locale() -> None:
    """
    测试说明：
    测试场景标识：
    test_company_settings_rejects_removed_chinese_locale
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.patch(
        "/company/profile",
        headers=_owner_headers(),
        json={
            "company_name": "Updated Company",
            "main_business_code": "652",
            "company_scale_code": "50_250",
            "default_locale": "zh-CN",
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "default locale is not supported"


def test_team_settings_requires_team_manage_for_writes() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_settings_requires_team_manage_for_writes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/settings/team/resync",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_team_settings_snapshot_degrades_when_integration_table_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_settings_snapshot_degrades_when_integration_table_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        company_teams_integrations.drop(connection)

    response = client.get("/settings/team", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["connection_status"] == "not_configured"
    assert payload["summary"]["total"] == 3
    assert sorted(member["email"] for member in payload["members"]) == [
        "employee@example.com",
        "finance@example.com",
        "owner@example.com",
    ]


def test_team_settings_snapshot_reports_secret_storage_readiness() -> None:
    client = TestClient(app)

    response = client.get("/settings/team", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration_ready"] is True
    assert payload["integration_block_reason"] is None


def test_team_settings_snapshot_reports_secret_storage_issue_when_key_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = TestClient(app)
    monkeypatch.delenv("KEEYA_SECRET_ENCRYPTION_KEY", raising=False)
    # 中文注释：开发机可能存在真实的 `backend/config/application-local.yml`。
    # 这个用例要验证“完全缺少 secret storage 配置”时的 fail-closed 行为，因此显式
    # 把本地配置文件路径指向一个不存在的位置，避免被开发机私有文件污染断言。
    monkeypatch.setenv(
        "KEEYA_APPLICATION_LOCAL_CONFIG_FILE",
        str(tmp_path / "missing-application-local.yml"),
    )
    monkeypatch.chdir(tmp_path)

    response = client.get("/settings/team", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration_ready"] is False
    assert payload["integration_block_reason"] == (
        "Teams secret storage is not configured. Set KEEYA_SECRET_ENCRYPTION_KEY "
        "or security.secret-encryption-key in config/application-local.yml."
    )


def test_team_integration_save_reports_missing_storage_table() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_integration_save_reports_missing_storage_table
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        company_teams_integrations.drop(connection)

    response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )

    assert response.status_code == 503
    assert (
        response.json()["detail"]
        == "Team settings storage is not initialized. Run the latest backend migrations."
    )


def test_team_integration_save_uses_local_config_secret_key_when_env_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = TestClient(app)
    monkeypatch.delenv("KEEYA_SECRET_ENCRYPTION_KEY", raising=False)
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "application-local.yml").write_text(
        'security:\n  secret-encryption-key: "local-config-secret"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["connection_status"] == "configured"
    assert payload["integration_ready"] is True


def test_team_integration_save_encrypts_secret_and_hides_it() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_integration_save_encrypts_secret_and_hides_it
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["connection_status"] == "configured"
    assert "super-secret-value" not in str(payload)

    with get_engine().begin() as connection:
        integration_row = connection.execute(select(company_teams_integrations)).mappings().one()

    assert integration_row["teams_tenant_id"] == "tenant-1"
    assert integration_row["client_id"] == "client-1"
    assert integration_row["secret_last_four"] == "alue"
    assert "super-secret-value" not in str(integration_row["secret_ciphertext"])


def test_team_integration_save_keeps_existing_secret_when_secret_field_is_blank() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_integration_save_keeps_existing_secret_when_secret_field_is_blank
    确认已配置集成在只更新 tenant/client 元数据时可以保留既有 secret，
    避免前端抽屉每次编辑都强制管理员重新粘贴敏感值。
    """
    client = TestClient(app)

    first_response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )
    assert first_response.status_code == 200

    with get_engine().begin() as connection:
        original_row = connection.execute(select(company_teams_integrations)).mappings().one()

    second_response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-2",
            "client_id": "client-2",
            "client_secret": "",
        },
    )

    assert second_response.status_code == 200

    with get_engine().begin() as connection:
        updated_row = connection.execute(select(company_teams_integrations)).mappings().one()

    assert updated_row["teams_tenant_id"] == "tenant-2"
    assert updated_row["client_id"] == "client-2"
    assert updated_row["secret_last_four"] == "alue"
    assert updated_row["secret_ciphertext"] == original_row["secret_ciphertext"]


def test_team_resync_imports_members_idempotently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_resync_imports_members_idempotently
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )

    class FakeProvider:
        def fetch_members(
            self,
            *,
            teams_tenant_id: str,
            client_id: str,
            client_secret: str,
        ) -> list[TeamsDirectoryMember]:
            assert teams_tenant_id == "tenant-1"
            assert client_id == "client-1"
            assert client_secret == "super-secret-value"
            return [
                TeamsDirectoryMember(
                    email="finance@example.com",
                    display_name="Finance Synced",
                    teams_user_id="teams-finance",
                    teams_tenant_id="tenant-1",
                    teams_object_id="object-finance",
                ),
                TeamsDirectoryMember(
                    email="employee@example.com",
                    display_name="Employee Synced",
                    teams_user_id="teams-employee",
                    teams_tenant_id="tenant-1",
                    teams_object_id="object-employee",
                ),
            ]

    monkeypatch.setattr(
        "keeya_api.settings.service.get_teams_sync_provider",
        lambda: FakeProvider(),
    )

    first_response = client.post("/settings/team/resync", headers=_owner_headers())
    second_response = client.post("/settings/team/resync", headers=_owner_headers())

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    second_payload = second_response.json()
    assert second_payload["summary"]["total"] == 3
    assert sorted(member["email"] for member in second_payload["members"]) == [
        "employee@example.com",
        "finance@example.com",
        "owner@example.com",
    ]

    with get_engine().begin() as connection:
        sync_runs = connection.execute(select(team_sync_runs)).mappings().all()
        employee_user = connection.execute(
            select(users).where(users.c.email == "employee@example.com")
        ).mappings().one()
        employee_user_company_access = connection.execute(
            select(user_company_access).where(user_company_access.c.user_id == employee_user["id"])
        ).mappings().all()

    assert [cast(str, run["status"]) for run in sync_runs] == ["success", "success"]
    assert len(employee_user_company_access) == 1


def test_team_resync_derives_department_head_from_manager_relationships(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_resync_derives_department_head_from_manager_relationships
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )

    class FakeProvider:
        def fetch_members(
            self,
            *,
            teams_tenant_id: str,
            client_id: str,
            client_secret: str,
        ) -> list[TeamsDirectoryMember]:
            assert teams_tenant_id == "tenant-1"
            assert client_id == "client-1"
            assert client_secret == "super-secret-value"
            return [
                TeamsDirectoryMember(
                    email="manager@example.com",
                    display_name="Manager Synced",
                    teams_user_id="teams-manager",
                    teams_tenant_id="tenant-1",
                    teams_object_id="object-manager",
                ),
                TeamsDirectoryMember(
                    email="employee@example.com",
                    display_name="Employee Synced",
                    teams_user_id="teams-employee",
                    teams_tenant_id="tenant-1",
                    teams_object_id="object-employee",
                    manager_teams_user_id="teams-manager",
                    manager_name="Manager Synced",
                    manager_email="manager@example.com",
                ),
            ]

    monkeypatch.setattr(
        "keeya_api.settings.service.get_teams_sync_provider",
        lambda: FakeProvider(),
    )

    response = client.post("/settings/team/resync", headers=_owner_headers())

    assert response.status_code == 200

    with get_engine().begin() as connection:
        manager_user = connection.execute(
            select(users).where(users.c.email == "manager@example.com")
        ).mappings().one()
        employee_user = connection.execute(
            select(users).where(users.c.email == "employee@example.com")
        ).mappings().one()
        manager_membership = connection.execute(
            select(user_company_access).where(user_company_access.c.user_id == manager_user["id"])
        ).mappings().one()
        employee_membership = connection.execute(
            select(user_company_access).where(user_company_access.c.user_id == employee_user["id"])
        ).mappings().one()

    assert manager_membership["role"] == "department_head"
    assert employee_membership["role"] == "employee"


def test_team_resync_persists_schema_safe_binding_ids_for_long_provider_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_resync_persists_schema_safe_binding_ids_for_long_provider_ids
    Graph user id 和 company id 都可能比 demo 样例长。
    resync 生成 `teams_user_bindings.id` 时必须满足表结构的 `varchar(64)` 约束，
    不能再直接把原始标识整段拼进主键。
    """

    client = TestClient(app)
    save_response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )
    assert save_response.status_code == 200

    long_teams_user_id = "teams-user-" + ("x" * 80)

    class FakeProvider:
        def fetch_members(
            self,
            *,
            teams_tenant_id: str,
            client_id: str,
            client_secret: str,
        ) -> list[TeamsDirectoryMember]:
            return [
                TeamsDirectoryMember(
                    email="long-id@example.com",
                    display_name="Long Id User",
                    teams_user_id=long_teams_user_id,
                    teams_tenant_id="tenant-1",
                    teams_object_id="object-long-id",
                )
            ]

    monkeypatch.setattr(
        "keeya_api.settings.service.get_teams_sync_provider",
        lambda: FakeProvider(),
    )

    response = client.post("/settings/team/resync", headers=_owner_headers())

    assert response.status_code == 200
    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_user_id == long_teams_user_id,
            )
        ).mappings().one()

    assert len(cast(str, binding_row["id"])) <= 64


def test_microsoft_graph_provider_fetches_and_normalizes_users() -> None:
    """
    测试说明：
    测试场景标识：
    test_microsoft_graph_provider_fetches_and_normalizes_users
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    requests_seen: list[httpx.Request] = []

    def handle_graph_request(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        if request.url.path == "/tenant-1/oauth2/v2.0/token":
            body = request.content.decode()
            assert "grant_type=client_credentials" in body
            assert "client_id=client-1" in body
            assert "scope=https%3A%2F%2Fgraph.microsoft.com%2F.default" in body
            return httpx.Response(200, json={"access_token": "graph-token"})
        if request.url.path == "/v1.0/users" and request.url.query.startswith(b"%24select="):
            assert request.headers["authorization"] == "Bearer graph-token"
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "graph-user-1",
                            "displayName": "Graph Finance",
                            "mail": "Finance@Example.com",
                            "userPrincipalName": "finance-upn@example.com",
                            "department": "Finance",
                            "jobTitle": "Finance Manager",
                            "officeLocation": "Paris",
                            "employeeId": "EMP-001",
                            "accountEnabled": True,
                        },
                        {
                            "id": "graph-user-2",
                            "displayName": "",
                            "mail": None,
                            "userPrincipalName": "employee@example.com",
                            "department": "Operations",
                            "jobTitle": "Analyst",
                            "officeLocation": "Lyon",
                            "employeeId": "EMP-002",
                            "accountEnabled": False,
                        },
                        {"id": "missing-email", "displayName": "No Email"},
                    ],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/users?page=2",
                },
            )
        if request.url == "https://graph.microsoft.com/v1.0/users?page=2":
            return httpx.Response(
                200,
                json={
                    "value": [
                        {
                            "id": "graph-user-3",
                            "displayName": "Graph Owner",
                            "mail": "owner@example.com",
                            "userPrincipalName": "owner-upn@example.com",
                            "department": "Leadership",
                            "jobTitle": "Owner",
                            "officeLocation": "Marseille",
                            "employeeId": "EMP-003",
                            "accountEnabled": True,
                        }
                    ]
                },
            )
        if request.url.path == "/v1.0/users/graph-user-1/manager":
            return httpx.Response(
                200,
                json={
                    "id": "graph-manager-1",
                    "displayName": "Finance Director",
                    "mail": "director@example.com",
                    "userPrincipalName": "director-upn@example.com",
                },
            )
        if request.url.path == "/v1.0/users/graph-user-2/manager":
            return httpx.Response(404, json={"error": "not found"})
        if request.url.path == "/v1.0/users/graph-user-3/manager":
            return httpx.Response(
                200,
                json={
                    "id": "graph-manager-2",
                    "displayName": "CEO",
                    "mail": "ceo@example.com",
                    "userPrincipalName": "ceo-upn@example.com",
                },
            )
        if request.url.path == "/v1.0/users/graph-user-1/photo/$value":
            return httpx.Response(
                200,
                content=b"graph-user-1-photo",
                headers={"content-type": "image/jpeg"},
            )
        if request.url.path in {
            "/v1.0/users/graph-user-2/photo/$value",
            "/v1.0/users/graph-user-3/photo/$value",
        }:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(404, json={"error": "unexpected request"})

    http_client = httpx.Client(transport=httpx.MockTransport(handle_graph_request))
    provider = MicrosoftGraphTeamsSyncProvider(http_client=http_client)

    members = provider.fetch_members(
        teams_tenant_id="tenant-1",
        client_id="client-1",
        client_secret="secret-1",
    )

    assert [member.email for member in members] == [
        "finance@example.com",
        "employee@example.com",
        "owner@example.com",
    ]
    assert members[0].display_name == "Graph Finance"
    assert members[1].display_name == "employee@example.com"
    assert members[0].teams_object_id == "graph-user-1"
    assert members[0].teams_email == "finance@example.com"
    assert members[0].teams_user_principal_name == "finance-upn@example.com"
    assert members[0].teams_department == "Finance"
    assert members[0].teams_job_title == "Finance Manager"
    assert members[0].manager_binding_id == "tenant-1:graph-manager-1"
    assert members[0].manager_name == "Finance Director"
    assert members[0].manager_email == "director@example.com"
    assert members[0].teams_account_enabled is True
    assert members[0].teams_office_location == "Paris"
    assert members[0].teams_employee_id == "EMP-001"
    assert members[0].photo_bytes == b"graph-user-1-photo"
    assert members[0].photo_content_type == "image/jpeg"
    assert members[1].teams_department == "Operations"
    assert members[1].manager_binding_id is None
    assert members[1].photo_bytes is None
    assert members[1].teams_account_enabled is False
    assert len(requests_seen) == 9


def test_team_resync_persists_extended_teams_profile_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_resync_persists_extended_teams_profile_fields
    Teams 目录同步除了建立绑定关系，还必须把审批/展示依赖的用户画像快照
    一并落到 `teams_user_bindings`。否则后续审批链、头像展示和组织信息读取
    仍要回源 Graph，设置页和审批 runtime 都无法把这张表当作本地事实缓存。
    """

    monkeypatch.setenv(
        "KEEYA_TEAMS_PROFILE_ASSET_DIR",
        str(tmp_path / "teams_profile_assets"),
    )
    client = TestClient(app)
    save_response = client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )
    assert save_response.status_code == 200

    class FakeProvider:
        def fetch_members(
            self,
            *,
            teams_tenant_id: str,
            client_id: str,
            client_secret: str,
        ) -> list[TeamsDirectoryMember]:
            return [
                TeamsDirectoryMember(
                    email="employee@example.com",
                    display_name="Employee Synced",
                    teams_user_id="teams-employee",
                    teams_tenant_id="tenant-1",
                    teams_object_id="object-employee",
                    teams_email="employee@example.com",
                    teams_user_principal_name="employee-upn@example.com",
                    teams_department="Operations",
                    teams_job_title="Analyst",
                    manager_binding_id="tenant-1:manager-1",
                    manager_teams_user_id="manager-1",
                    manager_name="Line Manager",
                    manager_email="manager@example.com",
                    teams_account_enabled=True,
                    teams_office_location="Paris",
                    teams_employee_id="EMP-002",
                    photo_bytes=b"avatar-bytes",
                    photo_content_type="image/png",
                )
            ]

    monkeypatch.setattr(
        "keeya_api.settings.service.get_teams_sync_provider",
        lambda: FakeProvider(),
    )

    response = client.post("/settings/team/resync", headers=_owner_headers())

    assert response.status_code == 200
    with get_engine().begin() as connection:
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.teams_user_id == "teams-employee",
            )
        ).mappings().one()

    assert binding_row["binding_id"] == "tenant-1:object-employee"
    assert binding_row["teams_email"] == "employee@example.com"
    assert binding_row["teams_user_principal_name"] == "employee-upn@example.com"
    assert binding_row["teams_department"] == "Operations"
    assert binding_row["teams_job_title"] == "Analyst"
    assert binding_row["manager_binding_id"] == "tenant-1:manager-1"
    assert binding_row["manager_teams_user_id"] == "manager-1"
    assert binding_row["manager_name"] == "Line Manager"
    assert binding_row["manager_email"] == "manager@example.com"
    assert binding_row["teams_account_enabled"] is True
    assert binding_row["teams_office_location"] == "Paris"
    assert binding_row["teams_employee_id"] == "EMP-002"
    assert binding_row["teams_profile_synced_at"] is not None
    assert binding_row["teams_photo_storage_key"] is not None
    assert (
        Path(str(tmp_path / "teams_profile_assets"))
        / str(binding_row["teams_photo_storage_key"])
    ).exists()


def test_microsoft_graph_provider_reports_controlled_errors() -> None:
    """
    测试说明：
    测试场景标识：
    test_microsoft_graph_provider_reports_controlled_errors
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    def handle_graph_request(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/v2.0/token"):
            return httpx.Response(401, json={"error": "invalid_client"})
        return httpx.Response(500)

    provider = MicrosoftGraphTeamsSyncProvider(
        http_client=httpx.Client(transport=httpx.MockTransport(handle_graph_request)),
    )

    with pytest.raises(TeamsSyncProviderError, match="status 401"):
        provider.fetch_members(
            teams_tenant_id="tenant-1",
            client_id="client-1",
            client_secret="secret-1",
        )


def test_team_resync_marks_run_failed_for_unclassified_provider_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_resync_marks_run_failed_for_unclassified_provider_error
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )

    class BrokenProvider:
        def fetch_members(
            self,
            *,
            teams_tenant_id: str,
            client_id: str,
            client_secret: str,
        ) -> list[TeamsDirectoryMember]:
            raise RuntimeError("graph sdk crashed")

    monkeypatch.setattr(
        "keeya_api.settings.service.get_teams_sync_provider",
        lambda: BrokenProvider(),
    )

    response = client.post("/settings/team/resync", headers=_owner_headers())

    assert response.status_code == 503
    assert response.json()["detail"] == "Teams sync failed"
    with get_engine().begin() as connection:
        sync_run = connection.execute(select(team_sync_runs)).mappings().one()
    assert sync_run["status"] == "failed"
    assert sync_run["error_message"] == "graph sdk crashed"


def test_team_resync_rejects_missing_secret_key_before_creating_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_resync_rejects_missing_secret_key_before_creating_run
    secret storage 未就绪时，这次调用连 provider 都无法安全启动，因此不应先写一条
    `running -> failed` 的历史记录污染 run history；前端阻断之外，后端也要守住这个边界。
    """

    client = TestClient(app)
    client.post(
        "/settings/team/integration",
        headers=_owner_headers(),
        json={
            "teams_tenant_id": "tenant-1",
            "client_id": "client-1",
            "client_secret": "super-secret-value",
        },
    )
    monkeypatch.delenv("KEEYA_SECRET_ENCRYPTION_KEY", raising=False)
    # 中文注释：这里同样要屏蔽开发机真实存在的本地配置文件，否则测试会读到
    # repo 内的 `backend/config/application-local.yml`，导致“未配置”场景失真。
    monkeypatch.setenv(
        "KEEYA_APPLICATION_LOCAL_CONFIG_FILE",
        str(tmp_path / "missing-application-local.yml"),
    )
    monkeypatch.chdir(tmp_path)

    response = client.post("/settings/team/resync", headers=_owner_headers())

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Teams secret storage is not configured. Set KEEYA_SECRET_ENCRYPTION_KEY "
        "or security.secret-encryption-key in config/application-local.yml."
    )
    with get_engine().begin() as connection:
        sync_runs = connection.execute(select(team_sync_runs)).mappings().all()
    assert sync_runs == []


def test_team_member_patch_updates_role_and_keeps_binding_status_out_of_editor_flow() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_member_patch_updates_role_and_keeps_binding_status_out_of_editor_flow
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/team/members/access_finance_1",
        headers=_owner_headers(),
        json={
            "role": "department_head",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    finance_member = next(
        member for member in payload["members"] if member["id"] == "access_finance_1"
    )
    # 中文注释：成员编辑现在只维护 company access 的 canonical role；
    # Teams binding 状态仍由同步/诊断链路负责，不能从普通编辑抽屉里被误改。
    assert finance_member["role"] == "department_head"
    assert finance_member["binding_status"] == "Bound"
    with get_engine().begin() as connection:
        access_row = connection.execute(
            select(user_company_access).where(user_company_access.c.id == "access_finance_1")
        ).mappings().one()
    assert access_row["role"] == "department_head"


def test_team_member_patch_rejects_non_customer_facing_roles() -> None:
    """
    测试说明：
    设置页成员编辑只能选择客户侧 4 个正式角色。
    若失败通常说明 system / external reviewer 等内部角色被错误开放到客户成员治理。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/team/members/access_finance_1",
        headers=_owner_headers(),
        json={
            "role": "system",
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "team member role is not supported"


def test_team_member_create_adds_manual_pending_member_without_teams_binding() -> None:
    """
    测试说明：
    管理员在成员管理区手动补录企业成员时，只能写入 users 与当前公司的
    user_company_access；Teams 身份绑定必须继续由同步/补绑链路维护。
    若失败通常说明手动补录误造了 Teams binding，或没有落到当前租户成员关系。
    """
    client = TestClient(app)

    response = client.post(
        "/settings/team/members",
        headers=_owner_headers(),
        json={
            "email": "manual.member@example.com",
            "name": "Manual Member",
            "role": "employee",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    manual_member = next(
        member for member in payload["members"] if member["email"] == "manual.member@example.com"
    )
    assert manual_member["name"] == "Manual Member"
    assert manual_member["role"] == "employee"
    assert manual_member["binding_status"] == "Pending"
    assert payload["summary"]["total"] == 4
    assert payload["summary"]["pending"] == 3
    with get_engine().begin() as connection:
        user_row = connection.execute(
            select(users).where(users.c.email == "manual.member@example.com")
        ).mappings().one()
        access_row = connection.execute(
            select(user_company_access).where(
                user_company_access.c.company_id == "company_demo",
                user_company_access.c.user_id == user_row["id"],
            )
        ).mappings().one()
        binding_row = connection.execute(
            select(teams_user_bindings).where(
                teams_user_bindings.c.company_id == "company_demo",
                teams_user_bindings.c.user_id == user_row["id"],
            )
        ).mappings().one_or_none()
        audit_row = connection.execute(
            select(audit_logs).where(
                audit_logs.c.company_id == "company_demo",
                audit_logs.c.action == "settings.team_member.created",
                audit_logs.c.object_id == access_row["id"],
            )
        ).mappings().one()
    assert access_row["role"] == "employee"
    assert access_row["invited_by"] == "user_owner_1"
    assert binding_row is None
    assert audit_row["actor_id"] == "user_owner_1"


def test_team_member_create_rejects_existing_company_member_email() -> None:
    """
    测试说明：
    手动补录同企业已有成员必须返回稳定冲突错误，避免重复点击或大小写邮箱
    造成第二条 user_company_access。
    """
    client = TestClient(app)

    response = client.post(
        "/settings/team/members",
        headers=_owner_headers(),
        json={
            "email": "FINANCE@example.com",
            "name": "Finance Again",
            "role": "finance",
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "team member already exists"


def test_team_member_create_requires_team_manage() -> None:
    """
    测试说明：
    手动新增成员会改变企业授权边界，必须继续复用 team.manage 门禁。
    """
    client = TestClient(app)

    response = client.post(
        "/settings/team/members",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        json={
            "email": "manual.member@example.com",
            "name": "Manual Member",
            "role": "employee",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_team_binding_diagnostics_requires_team_manage() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_binding_diagnostics_requires_team_manage
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get(
        "/settings/team/binding-diagnostics",
        headers=_finance_headers(),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_team_binding_diagnostics_returns_raw_states_and_latest_sync_snapshot() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_binding_diagnostics_returns_raw_states_and_latest_sync_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    last_synced_at = datetime(2026, 4, 17, 11, 0, tzinfo=UTC)
    old_started_at = datetime(2026, 4, 16, 9, 0, tzinfo=UTC)
    old_finished_at = datetime(2026, 4, 16, 9, 5, tzinfo=UTC)
    latest_started_at = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)
    latest_finished_at = datetime(2026, 4, 17, 10, 5, tzinfo=UTC)

    with get_engine().begin() as connection:
        connection.execute(
            company_teams_integrations.insert().values(
                company_id="company_demo",
                teams_tenant_id="tenant-1",
                client_id="client-1",
                secret_ciphertext="ciphertext",
                secret_last_four="7890",
                connection_status="connected",
                last_synced_at=last_synced_at,
                last_sync_error=None,
            )
        )
        connection.execute(
            team_sync_runs.insert(),
            [
                {
                    "id": "team_sync_old",
                    "company_id": "company_demo",
                    "status": "failed",
                    "started_at": old_started_at,
                    "finished_at": old_finished_at,
                    "imported_count": 0,
                    "updated_count": 0,
                    "failed_count": 1,
                    "error_message": "old failure",
                },
                {
                    "id": "team_sync_latest",
                    "company_id": "company_demo",
                    "status": "success",
                    "started_at": latest_started_at,
                    "finished_at": latest_finished_at,
                    "imported_count": 2,
                    "updated_count": 1,
                    "failed_count": 0,
                    "error_message": None,
                },
            ],
        )
        connection.execute(
            companies.insert().values(
                id="company_other",
                name="Other Company",
                main_business_code="652",
                company_scale_code="10_50",
                default_locale="en-US",
            )
        )
        connection.execute(
            users.insert(),
            [
                {
                    "id": "user_temp_1",
                    "email": "temp@example.com",
                    "name": "Temp User",
                },
                {
                    "id": "user_manual_1",
                    "email": "manual@example.com",
                    "name": "Manual User",
                },
                {
                    "id": "user_email_resolved_1",
                    "email": "resolved@example.com",
                    "name": "Resolved User",
                },
                {
                    "id": "user_orphan_1",
                    "email": "orphan@example.com",
                    "name": "Orphan User",
                },
                {
                    "id": "user_other_1",
                    "email": "other@example.com",
                    "name": "Other User",
                },
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_temp_1",
                    "company_id": "company_demo",
                    "user_id": "user_temp_1",
                    "role": "employee",
                },
                {
                    "id": "access_manual_1",
                    "company_id": "company_demo",
                    "user_id": "user_manual_1",
                    "role": "employee",
                },
                {
                    "id": "access_email_resolved_1",
                    "company_id": "company_demo",
                    "user_id": "user_email_resolved_1",
                    "role": "finance",
                },
                {
                    "id": "access_other_1",
                    "company_id": "company_other",
                    "user_id": "user_other_1",
                    "role": "owner",
                },
            ],
        )
        connection.execute(
            teams_user_bindings.insert(),
            [
                {
                    "id": "binding_temp_1",
                    "company_id": "company_demo",
                    "user_id": "user_temp_1",
                    "teams_user_id": "teams-temp",
                    "teams_tenant_id": None,
                    "teams_object_id": None,
                    "teams_conversation_id": "conversation-temp",
                    "teams_user_name": "Temp Teams User",
                    "conversation_reference": {
                        "service_url": "https://service.example.test",
                        "conversation": {"id": "conv-temp"},
                        "bot": {"id": "bot-temp"},
                    },
                    "binding_status": "temporary_email_match",
                    "matched_by": "email",
                },
                {
                    "id": "binding_manual_1",
                    "company_id": "company_demo",
                    "user_id": "user_manual_1",
                    "teams_user_id": "teams-manual",
                    "teams_tenant_id": None,
                    "teams_object_id": None,
                    "teams_conversation_id": None,
                    "teams_user_name": "Manual Teams User",
                    "conversation_reference": None,
                    "binding_status": "manual_review_required",
                    "matched_by": "none",
                },
                {
                    "id": "binding_email_resolved_1",
                    "company_id": "company_demo",
                    "user_id": "user_email_resolved_1",
                    "teams_user_id": "teams-resolved",
                    "teams_tenant_id": "tenant-1",
                    "teams_object_id": "object-resolved",
                    "teams_conversation_id": "conversation-resolved",
                    "teams_user_name": "Resolved Teams User",
                    "conversation_reference": None,
                    "binding_status": "active",
                    "matched_by": "email",
                },
                {
                    "id": "binding_orphan_1",
                    "company_id": "company_demo",
                    "user_id": "user_orphan_1",
                    "teams_user_id": "teams-orphan",
                    "teams_tenant_id": "tenant-1",
                    "teams_object_id": "object-orphan",
                    "teams_conversation_id": None,
                    "teams_user_name": "Orphan Teams User",
                    "conversation_reference": None,
                    "binding_status": "active",
                    "matched_by": "tid_oid",
                },
                {
                    "id": "binding_other_1",
                    "company_id": "company_other",
                    "user_id": "user_other_1",
                    "teams_user_id": "teams-other",
                    "teams_tenant_id": "tenant-other",
                    "teams_object_id": "object-other",
                    "teams_conversation_id": None,
                    "teams_user_name": "Other Teams User",
                    "conversation_reference": None,
                    "binding_status": "active",
                    "matched_by": "tid_oid",
                },
            ],
        )

    response = client.get(
        "/settings/team/binding-diagnostics",
        headers=_owner_headers(),
    )

    assert response.status_code == 200
    payload = response.json()

    assert payload["integration"]["connection_status"] == "connected"
    assert payload["integration"]["teams_tenant_id"] == "tenant-1"
    assert payload["integration"]["client_id"] == "client-1"
    assert payload["integration"]["secret_last_four"] == "7890"
    assert payload["integration"]["latest_sync_run"]["status"] == "success"
    assert payload["integration"]["latest_sync_run"]["imported_count"] == 2
    assert payload["integration"]["latest_sync_run"]["updated_count"] == 1
    assert payload["summary"] == {
        "total_members": 6,
        "healthy_members": 2,
        "attention_members": 5,
        "stable_bindings": 2,
        "temporary_email_matches": 1,
        "manual_review_required": 1,
        "pending_bindings": 0,
        "missing_bindings": 2,
        "orphan_bindings": 1,
    }

    members = {member["email"]: member for member in payload["members"]}
    assert set(members) == {
        "finance@example.com",
        "employee@example.com",
        "manual@example.com",
        "owner@example.com",
        "resolved@example.com",
        "temp@example.com",
    }
    assert "other@example.com" not in members

    assert members["finance@example.com"]["diagnosis_code"] == "stable"
    assert members["finance@example.com"]["binding_status_raw"] == "active"
    assert members["finance@example.com"]["matched_by"] == "tid_oid"

    assert members["resolved@example.com"]["diagnosis_code"] == "stable"
    assert members["resolved@example.com"]["binding_status_raw"] == "active"
    assert members["resolved@example.com"]["matched_by"] == "email"

    assert members["temp@example.com"]["diagnosis_code"] == "temporary_email_match"
    assert members["temp@example.com"]["binding_status_raw"] == "temporary_email_match"
    assert members["temp@example.com"]["conversation_reference_summary"] == {
        "service_url": "https://service.example.test",
        "conversation_id": "conv-temp",
        "bot_id": "bot-temp",
    }

    assert members["manual@example.com"]["diagnosis_code"] == "manual_review_required"
    assert members["manual@example.com"]["binding_status_raw"] == "manual_review_required"
    assert members["owner@example.com"]["diagnosis_code"] == "missing_binding"
    assert members["owner@example.com"]["binding_status_raw"] is None

    assert payload["orphan_bindings"] == [
        {
            "binding_id": "binding_orphan_1",
            "company_id": "company_demo",
            "user_id": "user_orphan_1",
            "name": "Orphan User",
            "email": "orphan@example.com",
            "teams_user_name": "Orphan Teams User",
            "teams_user_id": "teams-orphan",
            "teams_tenant_id": "tenant-1",
            "teams_object_id": "object-orphan",
            "teams_conversation_id": None,
            "has_conversation_reference": False,
            "conversation_reference_summary": None,
            "binding_status_raw": "active",
            "matched_by": "tid_oid",
            "diagnosis_code": "orphan_binding",
            "diagnosis_level": "critical",
            "action_required": True,
            "binding_created_at": payload["orphan_bindings"][0]["binding_created_at"],
            "binding_updated_at": payload["orphan_bindings"][0]["binding_updated_at"],
        }
    ]


def test_team_binding_diagnostics_degrades_when_optional_settings_tables_are_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_binding_diagnostics_degrades_when_optional_settings_tables_are_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        company_teams_integrations.drop(connection)
        team_sync_runs.drop(connection)

    response = client.get(
        "/settings/team/binding-diagnostics",
        headers=_owner_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration"]["connection_status"] == "not_configured"
    assert payload["integration"]["teams_tenant_id"] is None
    assert payload["integration"]["latest_sync_run"] is None
    assert payload["summary"]["total_members"] == 3


def test_team_binding_diagnostics_exposes_secret_storage_block_reason_when_encryption_key_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_binding_diagnostics_exposes_secret_storage_block_reason_when_encryption_key_missing
    绑定诊断页同样允许管理员点击 resync，因此必须拿到与 company/team 设置页一致的
    secret storage 可用性结论，才能在前端做 fail-closed。
    """

    client = TestClient(app)
    monkeypatch.delenv("KEEYA_SECRET_ENCRYPTION_KEY", raising=False)
    # 中文注释：绑定诊断页的“未配置”断言也必须脱离开发机私有文件，确保 CI、
    # 新同学机器以及当前本地环境看到的是同一个缺失配置语义。
    monkeypatch.setenv(
        "KEEYA_APPLICATION_LOCAL_CONFIG_FILE",
        str(tmp_path / "missing-application-local.yml"),
    )

    response = client.get(
        "/settings/team/binding-diagnostics",
        headers=_owner_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration"]["integration_ready"] is False
    assert payload["integration"]["integration_block_reason"] == (
        "Teams secret storage is not configured. Set KEEYA_SECRET_ENCRYPTION_KEY "
        "or security.secret-encryption-key in config/application-local.yml."
    )


def test_team_binding_diagnostics_reports_missing_identity_storage() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_binding_diagnostics_reports_missing_identity_storage
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        teams_user_bindings.drop(connection)

    response = client.get(
        "/settings/team/binding-diagnostics",
        headers=_owner_headers(),
    )

    assert response.status_code == 503
    assert (
        response.json()["detail"]
        == "Team binding diagnostics storage is not initialized. Run the latest backend migrations."
    )


def test_team_binding_diagnostics_marks_pending_and_unknown_status_as_attention() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_binding_diagnostics_marks_pending_and_unknown_status_as_attention
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            teams_user_bindings.update()
            .where(teams_user_bindings.c.id == "binding_finance")
            .values(
                binding_status="pending",
                matched_by="email",
                teams_tenant_id=None,
                teams_object_id=None,
            )
        )
        connection.execute(
            users.insert().values(
                id="user_unknown_1",
                email="unknown@example.com",
                name="Unknown User",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_unknown_1",
                company_id="company_demo",
                user_id="user_unknown_1",
                role="employee",
            )
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_unknown_1",
                company_id="company_demo",
                user_id="user_unknown_1",
                teams_user_id="teams-unknown",
                teams_user_name="Unknown Teams User",
                binding_status="legacy_weird_status",
                matched_by="email",
            )
        )

    response = client.get(
        "/settings/team/binding-diagnostics",
        headers=_owner_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    members = {member["email"]: member for member in payload["members"]}

    assert members["finance@example.com"]["diagnosis_code"] == "pending_binding"
    assert members["finance@example.com"]["diagnosis_level"] == "warning"
    assert members["unknown@example.com"]["diagnosis_code"] == "unknown_binding_status"
    assert members["unknown@example.com"]["diagnosis_level"] == "warning"
    assert payload["summary"]["pending_bindings"] == 1
    assert payload["summary"]["attention_members"] >= 2


def test_accounting_profile_get_returns_legacy_snapshot_for_authenticated_member() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_get_returns_legacy_snapshot_for_authenticated_member
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get("/settings/accounting-profile", headers=_finance_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["country_code"] == "FR"
    assert payload["accounting_standard"] == "PCG_2026"
    assert payload["chart_version"] == "2026.01"
    assert payload["report_regime"] == "abrege"
    assert payload["profile_exists"] is False
    assert payload["industry_type_raw"] == "651"
    assert payload["industry_type_canonical"] == "service"
    assert payload["industry_type_is_legacy"] is True
    assert payload["template_route_enterprise_type"] is None
    assert payload["template_route_expected_report_regime"] is None
    assert [warning["code"] for warning in payload["warnings"]] == ["missing_enterprise_type"]


def test_accounting_profile_get_does_not_mutate_profile_or_audit_log_when_row_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_get_does_not_mutate_profile_or_audit_log_when_row_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        profile_before = connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == "company_demo"
            )
        ).mappings().one_or_none()
        audit_count_before = connection.execute(select(audit_logs)).mappings().all()

    response = client.get("/settings/accounting-profile", headers=_owner_headers())

    assert response.status_code == 200

    with get_engine().begin() as connection:
        profile_after = connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == "company_demo"
            )
        ).mappings().one_or_none()
        audit_count_after = connection.execute(select(audit_logs)).mappings().all()

    assert profile_before is None
    assert profile_after is None
    assert len(audit_count_before) == len(audit_count_after)


def test_accounting_profile_get_rejects_share_scoped_session() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_get_rejects_share_scoped_session
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get("/settings/accounting-profile", headers=_share_headers())

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


def test_accounting_profile_patch_rejects_employee_without_finance_or_manage_access() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_patch_rejects_employee_without_finance_or_manage_access
    会计画像写入口必须拒绝普通员工，避免只靠前端隐藏入口导致直接 API 越权。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/accounting-profile",
        headers=_employee_headers(),
        json={
            "country_code": "FR",
            "accounting_standard": "PCG_2026",
            "chart_version": "2026.01",
            "report_regime": "base",
            "industry_type": "service",
            "functional_currency": "EUR",
            "fiscal_year_start": "2025-01-01",
            "notes": "employee cannot write",
            "is_active": True,
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required accounting profile permission is not allowed"


def test_accounting_profile_patch_allows_finance_access() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_patch_allows_finance_access
    财务角色负责行业映射和报表默认值维护，必须能保存会计画像设置。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/accounting-profile",
        headers=_finance_headers(),
        json={
            "country_code": "FR",
            "accounting_standard": "PCG_2026",
            "chart_version": "2026.01",
            "report_regime": "base",
            "industry_type": "service",
            "functional_currency": "EUR",
            "fiscal_year_start": "2025-01-01",
            "notes": "finance can write",
            "is_active": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["notes"] == "finance can write"


def test_accounting_profile_patch_upserts_profile_and_writes_audit_log() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_patch_upserts_profile_and_writes_audit_log
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/accounting-profile",
        headers=_owner_headers(),
        json={
            "country_code": "FR",
            "accounting_standard": "PCG_2026",
            "chart_version": "2026.01",
            "report_regime": "base",
            "industry_type": "retail",
            "functional_currency": "EUR",
            "fiscal_year_start": "2025-01-01",
            "notes": "normalized from legacy profile",
            "is_active": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["industry_type_raw"] == "retail"
    assert payload["industry_type_canonical"] == "retail"
    assert payload["industry_type_is_legacy"] is False
    with get_engine().begin() as connection:
        profile_row = connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == "company_demo"
            )
        ).mappings().one()
        audit_row = connection.execute(
            select(audit_logs)
            .where(
                audit_logs.c.company_id == "company_demo",
                audit_logs.c.action == "settings.accounting_profile.updated",
            )
            .order_by(audit_logs.c.created_at.desc())
        ).mappings().one()

    assert profile_row["industry_type"] == "retail"
    assert profile_row["report_regime"] == "base"
    assert profile_row["accounting_standard"] == "PCG_2026"
    assert profile_row["chart_version"] == "2026.01"
    assert profile_row["functional_currency"] == "EUR"
    assert profile_row["notes"] == "normalized from legacy profile"
    assert profile_row["is_active"] is True
    assert profile_row["created_at"] is not None
    assert profile_row["updated_at"] is not None
    assert audit_row["object_type"] == "company_accounting_profile"
    assert audit_row["object_id"] == "company_demo"
    reason = json.loads(str(audit_row["reason"]))
    assert reason["before"]["industry_type_raw"] == "651"
    assert reason["after"]["industry_type_canonical"] == "retail"


def test_accounting_profile_patch_rejects_share_scoped_session() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_patch_rejects_share_scoped_session
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/accounting-profile",
        headers=_share_headers(),
        json={
            "country_code": "FR",
            "accounting_standard": "PCG_2026",
            "chart_version": "2026.01",
            "report_regime": "base",
            "industry_type": "service",
            "functional_currency": "EUR",
            "fiscal_year_start": "2025-01-01",
            "notes": None,
            "is_active": True,
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


def test_accounting_profile_get_keeps_existing_legacy_row_readable() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_get_keeps_existing_legacy_row_readable
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime="abrege",
                industry_type="524",
                functional_currency="EUR",
                fiscal_year_start="2025-01-01",
                notes="legacy retail code",
                is_active=True,
            )
        )

    response = client.get("/settings/accounting-profile", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["industry_type_raw"] == "524"
    assert payload["industry_type_canonical"] == "retail"
    assert payload["industry_type_is_legacy"] is True


def test_accounting_profile_get_reports_enterprise_type_conflict_warning() -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_get_reports_enterprise_type_conflict_warning
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            bank_accounts.insert(),
            [
                {
                    "id": "bank_demo_1",
                    "company_id": "company_demo",
                    "display_name": "BNP Demo",
                    "enterprise_type": "petite",
                },
                {
                    "id": "bank_demo_2",
                    "company_id": "company_demo",
                    "display_name": "Credit Agricole Demo",
                    "enterprise_type": "moyenne",
                },
            ],
        )

    response = client.get("/settings/accounting-profile", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["template_route_enterprise_type"] is None
    assert [warning["code"] for warning in payload["warnings"]] == ["conflicting_enterprise_type"]


@pytest.mark.parametrize(
    ("field_name", "payload"),
    [
        (
            "country_code",
            {
                "country_code": "DE",
                "accounting_standard": "PCG_2026",
                "chart_version": "2026.01",
                "report_regime": "base",
                "industry_type": "service",
                "functional_currency": "EUR",
                "fiscal_year_start": "2025-01-01",
                "notes": None,
                "is_active": True,
            },
        ),
        (
            "functional_currency",
            {
                "country_code": "FR",
                "accounting_standard": "PCG_2026",
                "chart_version": "2026.01",
                "report_regime": "base",
                "industry_type": "service",
                "functional_currency": "USD",
                "fiscal_year_start": "2025-01-01",
                "notes": None,
                "is_active": True,
            },
        ),
        (
            "report_regime",
            {
                "country_code": "FR",
                "accounting_standard": "PCG_2026",
                "chart_version": "2026.01",
                "report_regime": "strict",
                "industry_type": "service",
                "functional_currency": "EUR",
                "fiscal_year_start": "2025-01-01",
                "notes": None,
                "is_active": True,
            },
        ),
        (
            "fiscal_year_start",
            {
                "country_code": "FR",
                "accounting_standard": "PCG_2026",
                "chart_version": "2026.01",
                "report_regime": "base",
                "industry_type": "service",
                "functional_currency": "EUR",
                "fiscal_year_start": "2025/01/01",
                "notes": None,
                "is_active": True,
            },
        ),
    ],
)
def test_accounting_profile_patch_rejects_invalid_field_values(
    field_name: str,
    payload: dict[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_accounting_profile_patch_rejects_invalid_field_values
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.patch(
        "/settings/accounting-profile",
        headers=_owner_headers(),
        json=payload,
    )

    assert response.status_code == 400
    assert field_name in response.json()["detail"]
