from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import app
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import (
    bank_accounts,
    companies,
    company_accounting_profiles,
    metadata,
    sessions,
    user_company_access,
    users,
)


def _seed_bank_account_settings_runtime_db(tmp_path: Path) -> str:
    """准备银行账户设置页测试需要的最小运行时数据库。

    中文注释：
    这里故意只灌入 settings 路由会直接碰到的 auth / company / bank_accounts 最小集合，
    让测试专注于 bank account settings 自己的权限、隔离和诊断语义，而不是依赖
    其他页的初始化副作用。
    """

    database_url = f"sqlite:///{tmp_path / 'bank_account_settings_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company", "country_code": "FR"},
                {"id": "company_other", "name": "Other Company", "country_code": "FR"},
            ],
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
                    "id": "user_other_owner_1",
                    "email": "other-owner@example.com",
                    "name": "Other Owner",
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
                    "id": "access_other_owner_1",
                    "company_id": "company_other",
                    "user_id": "user_other_owner_1",
                    "role": "owner",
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
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:other-owner-session",
                    "company_id": "company_other",
                    "actor_id": "user_other_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            bank_accounts.insert(),
            [
                {
                    "id": "bank_demo_1",
                    "company_id": "company_demo",
                    "display_name": "Demo BNP",
                    "enterprise_type": "petite",
                    "country_code": "fr",
                },
                {
                    "id": "bank_other_1",
                    "company_id": "company_other",
                    "display_name": "Other SG",
                    "enterprise_type": "grande",
                    "country_code": "FR",
                },
            ],
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime="abrege",
                industry_type="service",
                functional_currency="EUR",
                fiscal_year_start="2025-01-01",
                notes="profile for diagnostics",
                is_active=True,
            )
        )
    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def bank_account_settings_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个测试用例提供独立的 settings 数据库，避免并行测试互相污染。"""

    database_url = _seed_bank_account_settings_runtime_db(tmp_path)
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


def _other_owner_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:other-owner-session"}


def test_bank_account_settings_get_requires_team_manage() -> None:
    """确认只读列表也受 `team.manage` 统一门禁保护。"""

    client = TestClient(app)

    response = client.get("/settings/bank-accounts", headers=_finance_headers())

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_bank_account_settings_get_returns_accounts_and_routing_summary() -> None:
    """确认 GET 会按 company 隔离返回账户列表，并给出只读路由诊断。"""

    client = TestClient(app)

    response = client.get("/settings/bank-accounts", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert [account["id"] for account in payload["accounts"]] == ["bank_demo_1"]
    assert payload["accounts"][0]["country_code"] == "FR"
    assert payload["accounts"][0]["enterprise_type"] == "petite"
    assert payload["routing_summary"]["template_route_enterprise_type"] == "petite"
    assert payload["routing_summary"]["template_route_expected_report_regime"] == "abrege"
    assert payload["routing_summary"]["report_regime"] == "abrege"
    assert payload["routing_summary"]["warnings"] == []


def test_bank_account_settings_post_normalizes_country_code_and_allows_null_enterprise_type(
) -> None:
    """确认创建接口会把账户基础字段落到 `bank_accounts`，并规范化国家码。"""

    client = TestClient(app)

    response = client.post(
        "/settings/bank-accounts",
        headers=_owner_headers(),
        json={
            "display_name": "  New Qonto  ",
            "enterprise_type": None,
            "country_code": "fr",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    created_account = next(
        account for account in payload["accounts"] if account["display_name"] == "New Qonto"
    )
    assert created_account["enterprise_type"] is None
    assert created_account["country_code"] == "FR"
    assert payload["routing_summary"]["warnings"] == []

    with get_engine().begin() as connection:
        row = connection.execute(
            select(bank_accounts).where(bank_accounts.c.display_name == "New Qonto")
        ).mappings().one()

    assert row["company_id"] == "company_demo"
    assert row["enterprise_type"] is None
    assert row["country_code"] == "FR"


def test_bank_account_settings_patch_updates_row_and_can_clear_enterprise_type() -> None:
    """确认 PATCH 只更新本公司账户，且允许把 enterprise_type 清空。"""

    client = TestClient(app)

    response = client.patch(
        "/settings/bank-accounts/bank_demo_1",
        headers=_owner_headers(),
        json={
            "display_name": "Demo BNP Updated",
            "enterprise_type": None,
            "country_code": "fr",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    updated_account = next(
        account for account in payload["accounts"] if account["id"] == "bank_demo_1"
    )
    assert updated_account["display_name"] == "Demo BNP Updated"
    assert updated_account["enterprise_type"] is None
    assert updated_account["country_code"] == "FR"

    with get_engine().begin() as connection:
        row = connection.execute(
            select(bank_accounts).where(bank_accounts.c.id == "bank_demo_1")
        ).mappings().one()

    assert row["display_name"] == "Demo BNP Updated"
    assert row["enterprise_type"] is None
    assert row["country_code"] == "FR"


def test_bank_account_settings_patch_rejects_cross_company_update() -> None:
    """确认跨企业修改不会透过 `bank_account_id` 泄漏到别的 company。"""

    client = TestClient(app)

    response = client.patch(
        "/settings/bank-accounts/bank_other_1",
        headers=_owner_headers(),
        json={
            "display_name": "Should Not Work",
            "enterprise_type": "micro",
            "country_code": "FR",
        },
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "bank account not found"


@pytest.mark.parametrize(
    ("payload", "expected_detail_fragment"),
    [
        (
            {
                "display_name": "Invalid Enterprise",
                "enterprise_type": "giant",
                "country_code": "FR",
            },
            "enterprise_type",
        ),
        (
            {
                "display_name": "   ",
                "enterprise_type": "micro",
                "country_code": "FR",
            },
            "display_name",
        ),
        (
            {
                "display_name": "Invalid Country",
                "enterprise_type": "micro",
                "country_code": "FRA",
            },
            "country_code",
        ),
    ],
)
def test_bank_account_settings_rejects_invalid_field_values(
    payload: dict[str, object],
    expected_detail_fragment: str,
) -> None:
    """确认字段校验会在入库前拦截非法 enterprise_type / display_name / country_code。"""

    client = TestClient(app)

    response = client.post(
        "/settings/bank-accounts",
        headers=_owner_headers(),
        json=payload,
    )

    assert response.status_code == 400
    assert expected_detail_fragment in response.json()["detail"]


def test_bank_account_settings_get_returns_503_when_bank_accounts_table_is_missing() -> None:
    """确认 bank_accounts 缺表时不会伪造空列表，而是明确返回迁移提示。"""

    engine = get_engine()
    with engine.begin() as connection:
        bank_accounts.drop(connection)

    client = TestClient(app)

    response = client.get("/settings/bank-accounts", headers=_owner_headers())

    assert response.status_code == 503
    assert "bank_accounts" in response.json()["detail"]


def test_bank_account_settings_get_degrades_routing_summary_when_profile_row_is_missing() -> None:
    """确认 company_accounting_profiles 缺行时只降级 diagnostics，不阻断主列表。"""

    engine = get_engine()
    with engine.begin() as connection:
        connection.execute(
            company_accounting_profiles.delete().where(
                company_accounting_profiles.c.company_id == "company_demo"
            )
        )

    client = TestClient(app)

    response = client.get("/settings/bank-accounts", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["routing_summary"]["report_regime"] is None
    assert payload["routing_summary"]["warnings"][0]["code"] == "missing_accounting_profile_context"


def test_bank_account_settings_get_degrades_routing_summary_when_profile_table_is_missing() -> None:
    """确认 company_accounting_profiles 缺表时也只降级 diagnostics。"""

    engine = get_engine()
    with engine.begin() as connection:
        company_accounting_profiles.drop(connection)

    client = TestClient(app)

    response = client.get("/settings/bank-accounts", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["routing_summary"]["report_regime"] is None
    assert payload["routing_summary"]["warnings"][0]["code"] == "missing_accounting_profile_context"
