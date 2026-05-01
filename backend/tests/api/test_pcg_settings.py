"""PCG 科目设置管理 API 测试。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import app
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import metadata, pcg_categories, user_company_access, users


def _seed_pcg_settings_runtime_db(tmp_path: Path) -> str:
    """初始化 PCG 设置页测试需要的最小数据库。"""

    database_url = f"sqlite:///{tmp_path / 'pcg_settings_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            metadata.tables["companies"].insert().values(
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
            ],
        )
        connection.execute(
            pcg_categories.insert(),
            [
                {
                    "pcg_code": "6064",
                    "pcg_class": 6,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Fournitures administratives",
                    "label_en": "Office Supplies",
                    "label_zh": "办公用品",
                    "display_name_sme": "Office Supplies",
                    "display_name_fr": "Fournitures administratives",
                    "display_name_en": "Office Supplies",
                    "display_name_zh": "办公用品",
                    "balance_direction": "DEBIT",
                    "needs_invoice": True,
                    "industry_scope": ["generic"],
                    "report_bucket": "office_supplies",
                    "allow_manual_classification": True,
                    "legal_ref": "PCG 2026 Classe 6",
                    "icon": "archive",
                    "color": "#d97706",
                    "is_active": True,
                },
                {
                    "pcg_code": "706",
                    "pcg_class": 7,
                    "accounting_standard": "PCG_2026",
                    "chart_version": "2026.01",
                    "label_fr": "Prestations de services",
                    "label_en": "Service Revenue",
                    "label_zh": "服务收入",
                    "display_name_sme": "Service Revenue",
                    "display_name_fr": "Prestations de services",
                    "display_name_en": "Service Revenue",
                    "display_name_zh": "服务收入",
                    "balance_direction": "CREDIT",
                    "needs_invoice": False,
                    "industry_scope": ["generic", "service"],
                    "report_bucket": "service_revenue",
                    "allow_manual_classification": True,
                    "legal_ref": "PCG 2026 Classe 7",
                    "icon": "briefcase-business",
                    "color": "#15803d",
                    "is_active": False,
                },
            ],
        )
    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def pcg_settings_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个用例切换到独立的 sqlite 数据库。"""

    database_url = _seed_pcg_settings_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_SECRET_ENCRYPTION_KEY", "unit-test-secret")
    reset_engine_cache()
    yield
    reset_engine_cache()


def _owner_headers() -> dict[str, str]:
    return {"X-Keeya-Session-Id": "web:desktop:owner-session"}


def test_pcg_settings_list_returns_full_catalog_including_inactive_rows() -> None:
    """
    测试说明：
    测试场景标识：
    test_pcg_settings_list_returns_full_catalog_including_inactive_rows
    确认管理页读取的是完整主数据，而不是前台分类下拉那种“按行业过滤且只看启用”的目录。
    """

    client = TestClient(app)

    response = client.get("/settings/pcg-categories", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 2
    assert [item["pcg_code"] for item in payload["items"]] == ["6064", "706"]
    assert payload["items"][1]["is_active"] is False


def test_pcg_settings_create_inserts_new_category_with_normalized_industry_scope() -> None:
    """
    测试说明：
    测试场景标识：
    test_pcg_settings_create_inserts_new_category_with_normalized_industry_scope
    确认创建接口会把页面输入落到正式 `pcg_categories`，并把行业列表做去空白去重归一。
    """

    client = TestClient(app)

    response = client.post(
        "/settings/pcg-categories",
        headers=_owner_headers(),
        json={
            "pcg_code": "627",
            "pcg_class": 6,
            "accounting_standard": "PCG_2026",
            "chart_version": "2026.01",
            "label_fr": "Services bancaires et assimiles",
            "label_en": "Bank Fees",
            "label_zh": "银行手续费",
            "display_name_sme": "Bank Fees",
            "display_name_fr": "Services bancaires et assimiles",
            "display_name_en": "Bank Fees",
            "display_name_zh": "银行手续费",
            "balance_direction": "DEBIT",
            "needs_invoice": False,
            "industry_scope": [" generic ", "generic", "service"],
            "report_bucket": "bank_fees",
            "allow_manual_classification": True,
            "legal_ref": "PCG 2026 Classe 6",
            "icon": "landmark",
            "color": "#0891b2",
            "is_active": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["item"]["pcg_code"] == "627"
    assert payload["item"]["industry_scope"] == ["generic", "service"]

    with get_engine().begin() as connection:
        row = connection.execute(
            select(pcg_categories).where(pcg_categories.c.pcg_code == "627")
        ).mappings().one()

    assert row["label_en"] == "Bank Fees"
    assert row["industry_scope"] == ["generic", "service"]


def test_pcg_settings_patch_updates_existing_category_without_changing_primary_key() -> None:
    """
    测试说明：
    测试场景标识：
    test_pcg_settings_patch_updates_existing_category_without_changing_primary_key
    确认维护页只能更新既有科目属性，不能在编辑态篡改主键编码。
    """

    client = TestClient(app)

    response = client.patch(
        "/settings/pcg-categories/6064",
        headers=_owner_headers(),
        json={
            "pcg_class": 6,
            "accounting_standard": "PCG_2026",
            "chart_version": "2026.02",
            "label_fr": "Fournitures administratives et bureautiques",
            "label_en": "Office and Admin Supplies",
            "label_zh": "办公与行政用品",
            "display_name_sme": "Office Supplies",
            "display_name_fr": "Fournitures administratives",
            "display_name_en": "Office Supplies",
            "display_name_zh": "办公用品",
            "balance_direction": "DEBIT",
            "needs_invoice": True,
            "industry_scope": ["generic", "retail"],
            "report_bucket": "office_supplies",
            "allow_manual_classification": False,
            "legal_ref": "Updated legal ref",
            "icon": "archive",
            "color": "#f59e0b",
            "is_active": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["item"]["pcg_code"] == "6064"
    assert payload["item"]["chart_version"] == "2026.02"
    assert payload["item"]["allow_manual_classification"] is False

    with get_engine().begin() as connection:
        row = connection.execute(
            select(pcg_categories).where(pcg_categories.c.pcg_code == "6064")
        ).mappings().one()

    assert row["label_fr"] == "Fournitures administratives et bureautiques"
    assert row["chart_version"] == "2026.02"
    assert row["allow_manual_classification"] is False


def test_pcg_settings_requires_team_manage_permission() -> None:
    """
    测试说明：
    测试场景标识：
    test_pcg_settings_requires_team_manage_permission
    确认 PCG 主数据维护继续复用现有 settings 管理权限，不向普通财务成员开放。
    """

    client = TestClient(app)

    response = client.get(
        "/settings/pcg-categories",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"
