"""Teams 同步运行记录页 API 测试。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import app
from keeya_api.infra.database import get_engine, reset_engine_cache
from migrations.schema import (
    companies,
    company_teams_integrations,
    metadata,
    team_sync_runs,
    user_company_access,
    users,
)


def _seed_team_sync_runtime_db(tmp_path: Path) -> str:
    """初始化 Teams 同步运行记录测试所需的最小数据库。"""

    database_url = f"sqlite:///{tmp_path / 'team_sync_runs_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {
                    "id": "company_demo",
                    "name": "Demo Company",
                    "main_business_code": "651",
                    "company_scale_code": "10_50",
                    "default_locale": "en-US",
                },
                {
                    "id": "company_other",
                    "name": "Other Company",
                    "main_business_code": "652",
                    "company_scale_code": "10_50",
                    "default_locale": "fr-FR",
                },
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
    engine.dispose()
    return database_url


@pytest.fixture(autouse=True)
def team_sync_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_team_sync_runtime_db(tmp_path)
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


def test_team_sync_runs_requires_team_manage() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_sync_runs_requires_team_manage
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """

    client = TestClient(app)

    response = client.get("/settings/team/sync-runs", headers=_finance_headers())

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_team_sync_runs_returns_company_scoped_history_sorted_desc() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_sync_runs_returns_company_scoped_history_sorted_desc
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """

    client = TestClient(app)
    latest_started_at = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    latest_finished_at = datetime(2026, 4, 17, 12, 5, tzinfo=UTC)
    shared_started_at = datetime(2026, 4, 17, 10, 0, tzinfo=UTC)
    shared_finished_at = datetime(2026, 4, 17, 10, 6, tzinfo=UTC)

    with get_engine().begin() as connection:
        connection.execute(
            company_teams_integrations.insert().values(
                company_id="company_demo",
                teams_tenant_id="tenant-demo",
                client_id="client-demo",
                secret_ciphertext="ciphertext",
                secret_last_four="1234",
                connection_status="connected",
                last_synced_at=latest_finished_at,
                last_sync_error=None,
            )
        )
        connection.execute(
            team_sync_runs.insert(),
            [
                {
                    "id": "run-100",
                    "company_id": "company_demo",
                    "status": "running",
                    "started_at": latest_started_at,
                    "finished_at": None,
                    "imported_count": 3,
                    "updated_count": 0,
                    "failed_count": 0,
                    "error_message": None,
                },
                {
                    "id": "run-002",
                    "company_id": "company_demo",
                    "status": "failed",
                    "started_at": shared_started_at,
                    "finished_at": shared_finished_at,
                    "imported_count": 1,
                    "updated_count": 0,
                    "failed_count": 2,
                    "error_message": "graph timeout",
                },
                {
                    "id": "run-003",
                    "company_id": "company_demo",
                    "status": "success",
                    "started_at": shared_started_at,
                    "finished_at": shared_finished_at,
                    "imported_count": 4,
                    "updated_count": 1,
                    "failed_count": 0,
                    "error_message": None,
                },
                {
                    "id": "other-company-run",
                    "company_id": "company_other",
                    "status": "success",
                    "started_at": datetime(2026, 4, 18, 9, 0, tzinfo=UTC),
                    "finished_at": datetime(2026, 4, 18, 9, 3, tzinfo=UTC),
                    "imported_count": 9,
                    "updated_count": 4,
                    "failed_count": 0,
                    "error_message": None,
                },
            ],
        )

    response = client.get("/settings/team/sync-runs", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration"]["connection_status"] == "connected"
    assert payload["summary"] == {
        "failed_runs": 1,
        "running_runs": 1,
        "success_runs": 1,
        "total_runs": 3,
    }
    assert [run["id"] for run in payload["runs"]] == ["run-100", "run-003", "run-002"]
    assert payload["runs"][0]["finished_at"] is None
    assert payload["runs"][1]["status"] == "success"
    assert payload["runs"][2]["status"] == "failed"
    assert payload["runs"][2]["error_message"] == "graph timeout"
    assert all(run["id"] != "other-company-run" for run in payload["runs"])
    assert payload["runs"][1]["started_at"] == shared_started_at.replace(tzinfo=None).isoformat()
    assert payload["runs"][0]["started_at"] == latest_started_at.replace(tzinfo=None).isoformat()


def test_team_sync_runs_returns_empty_history_when_company_has_no_runs() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_sync_runs_returns_empty_history_when_company_has_no_runs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """

    client = TestClient(app)

    response = client.get("/settings/team/sync-runs", headers=_owner_headers())

    assert response.status_code == 200
    assert response.json() == {
        "integration": {
            "connection_status": "not_configured",
            "integration_block_reason": None,
            "integration_ready": True,
            "last_sync_error": None,
            "last_synced_at": None,
        },
        "runs": [],
        "summary": {
            "failed_runs": 0,
            "running_runs": 0,
            "success_runs": 0,
            "total_runs": 0,
        },
    }


def test_team_sync_runs_exposes_secret_storage_block_reason_when_encryption_key_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_sync_runs_exposes_secret_storage_block_reason_when_encryption_key_missing
    专用运行记录页虽然不负责保存 Teams secret，但仍要把“当前为什么不能重跑同步”
    直接返回给前端，避免页面继续放开 resync 按钮并制造新的 failed run 记录。
    """

    client = TestClient(app)
    monkeypatch.delenv("KEEYA_SECRET_ENCRYPTION_KEY", raising=False)
    # 中文注释：当前开发机已存在本地 `application-local.yml`，这里显式指向缺失文件，
    # 才能稳定覆盖“页面应该展示 secret storage 未配置原因”的 fail-closed 场景。
    monkeypatch.setenv(
        "KEEYA_APPLICATION_LOCAL_CONFIG_FILE",
        "/tmp/nonexistent-team-sync-local-config.yml",
    )

    response = client.get("/settings/team/sync-runs", headers=_owner_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["integration"]["integration_ready"] is False
    assert payload["integration"]["integration_block_reason"] == (
        "Teams secret storage is not configured. Set KEEYA_SECRET_ENCRYPTION_KEY "
        "or security.secret-encryption-key in config/application-local.yml."
    )


def test_team_sync_runs_degrades_when_integration_storage_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_sync_runs_degrades_when_integration_storage_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """

    client = TestClient(app)

    with get_engine().begin() as connection:
        connection.execute(
            team_sync_runs.insert().values(
                id="run-001",
                company_id="company_demo",
                status="success",
                started_at=datetime(2026, 4, 17, 8, 0, tzinfo=UTC),
                finished_at=datetime(2026, 4, 17, 8, 2, tzinfo=UTC),
                imported_count=2,
                updated_count=1,
                failed_count=0,
                error_message=None,
            )
        )
        company_teams_integrations.drop(connection)

    response = client.get("/settings/team/sync-runs", headers=_owner_headers())

    assert response.status_code == 200
    assert response.json()["integration"]["connection_status"] == "not_configured"
    assert response.json()["summary"]["total_runs"] == 1


def test_team_sync_runs_reports_missing_history_storage() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_sync_runs_reports_missing_history_storage
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """

    client = TestClient(app)

    with get_engine().begin() as connection:
        team_sync_runs.drop(connection)

    response = client.get("/settings/team/sync-runs", headers=_owner_headers())

    assert response.status_code == 503
    assert (
        response.json()["detail"]
        == "Team sync run history storage is not initialized. Run the latest backend migrations."
    )
