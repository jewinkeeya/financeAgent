from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine

from keeya_api.app import create_app
from keeya_api.config import MODEL_TOKEN_COST_USD_PER_1M
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.module_pipeline_telemetry import ModuleTelemetryCostManifestError
from keeya_api.infra.telemetry import build_verifier_telemetry_events, compute_cost_usd
from migrations.schema import (
    companies,
    user_company_access,
    metadata,
    sessions,
    users,
)

NOW = datetime.now(UTC).replace(microsecond=0)
TEST_METADATA = MetaData()
telemetry = Table(
    "telemetry",
    TEST_METADATA,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("metadata", JSON(), nullable=False),
)
telemetry_events_with_company_ref = Table(
    "telemetry_events",
    TEST_METADATA,
    Column("id", String(64), primary_key=True),
    Column("company_ref", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("metadata", JSON(), nullable=False),
)


@pytest.fixture(autouse=True)
def cost_aggregation_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成本聚合测试用临时 telemetry 表模拟外部既有表。

    生产代码不得创建 telemetry 表；这里的夹具只验证只读查询和租户过滤口径，
    避免测试为了通过而引入 migration 或修改正式 schema。
    """

    database_url = f"sqlite:///{tmp_path / 'cost_aggregation.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    telemetry.create(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_owner_1", "email": "owner@example.test"},
                {"id": "user_finance_1", "email": "finance@example.test"},
                {"id": "user_employee_1", "email": "employee@example.test"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                _membership("access_owner", "company_demo", "user_owner_1", "owner"),
                _membership(
                    "access_finance",
                    "company_demo",
                    "user_finance_1",
                    "finance",
                ),
                _membership(
                    "access_employee",
                    "company_demo",
                    "user_employee_1",
                    "employee",
                ),
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                _session("session_owner", "company_demo", "user_owner_1"),
                _session("session_finance", "company_demo", "user_finance_1"),
                _session("session_employee", "company_demo", "user_employee_1"),
                _session(
                    "session_share",
                    "company_demo",
                    "external_reviewer_1",
                    share_scope={
                        "share_link_id": "share_cost",
                        "scope_code": "cost_read",
                        "permissions": ["report.generate"],
                        "resource_ids": ["company_demo"],
                    },
                ),
            ],
        )
        _insert_telemetry_rows(connection)
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()


def test_compute_cost_usd_uses_configured_model_prices() -> None:
    """成本 helper 使用 config 中 USD/1M token 单价，避免各调用方重复换算。"""

    price = MODEL_TOKEN_COST_USD_PER_1M["claude-opus-4-6"]

    cost = compute_cost_usd("claude-opus-4-6", 1_000, 100)

    assert cost == (
        (Decimal(1_000) * price.input_usd + Decimal(100) * price.output_usd)
        / Decimal(1_000_000)
    ).quantize(Decimal("0.0000000001"))


def test_compute_cost_usd_fails_closed_for_unknown_model() -> None:
    """未知模型必须显式失败，不能用 fallback 单价制造错误成本事实。"""

    with pytest.raises(
        ModuleTelemetryCostManifestError,
        match=r"MODEL_TOKEN_COST_USD_PER_1M\[future-model-x\]\.input_usd/output_usd",
    ):
        compute_cost_usd("future-model-x", 100, 50)


def test_compute_cost_usd_fails_closed_for_missing_manifest_price_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """价格配置字段缺失必须指向 manifest 字段，避免测试或运行时吞错。"""

    class BrokenModelPrice:
        input_usd = Decimal("1.00")

    monkeypatch.setitem(
        cast(dict[str, Any], MODEL_TOKEN_COST_USD_PER_1M),
        "broken-model",
        BrokenModelPrice(),
    )

    with pytest.raises(
        ModuleTelemetryCostManifestError,
        match=r"MODEL_TOKEN_COST_USD_PER_1M\[broken-model\]\.input_usd/output_usd",
    ):
        compute_cost_usd("broken-model", 100, 50)


def test_telemetry_builder_adds_json_safe_cost_only_when_usage_is_complete() -> None:
    """只有模型与输入/输出 token 同时存在时才写 cost_usd，不补假值。"""

    completed = _verifier_completed_event(
        model_version="claude-opus-4-6",
        token_in=1_000,
        token_out=100,
    )
    missing_usage = _verifier_completed_event(
        model_version="claude-opus-4-6",
        token_in=None,
        token_out=100,
    )

    assert completed["cost_usd"] == "0.0075000000"
    assert "cost_usd" not in missing_usage


def test_cost_aggregation_endpoint_returns_current_company_default_window_only() -> None:
    """endpoint 只能聚合 AuthContext company，不接受 query 覆盖其它公司。"""

    client = TestClient(create_app())

    response = client.get(
        "/api/telemetry/cost/by-company?company_id=company_other",
        headers=_auth_headers("session_finance"),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["window_days"] == 7
    assert payload["items"] == [
        {
            "company_id": "company_demo",
            "model": "claude-opus-4-6",
            "total_token_in": 360,
            "total_token_out": 36,
            "total_cost_usd": "0.0027000000",
        },
        {
            "company_id": "company_demo",
            "model": "gemini-3-flash",
            "total_token_in": 100,
            "total_token_out": 10,
            "total_cost_usd": "0.0000800000",
        },
    ]


@pytest.mark.parametrize("session_id", ["session_owner", "session_finance"])
def test_cost_aggregation_endpoint_allows_owner_and_finance(session_id: str) -> None:
    """成本监控只开放给 owner / finance，且读取范围仍固定为当前公司。"""

    client = TestClient(create_app())

    response = client.get(
        "/api/telemetry/cost/by-company",
        headers=_auth_headers(session_id),
    )

    assert response.status_code == 200


@pytest.mark.parametrize("session_id", ["session_employee", "session_share"])
def test_cost_aggregation_endpoint_rejects_employee_and_share_sessions(session_id: str) -> None:
    """employee 与分享态会话都不能读取公司级成本面板。"""

    client = TestClient(create_app())

    response = client.get(
        "/api/telemetry/cost/by-company",
        headers=_auth_headers(session_id),
    )

    assert response.status_code == 403


@pytest.mark.parametrize("days", ["0", "-1", "91"])
def test_cost_aggregation_endpoint_rejects_invalid_days(days: str) -> None:
    """days 必须有上限，防止成本聚合变成无界历史扫描。"""

    client = TestClient(create_app())

    response = client.get(
        f"/api/telemetry/cost/by-company?days={days}",
        headers=_auth_headers("session_finance"),
    )

    assert response.status_code == 422


def test_cost_aggregation_endpoint_returns_503_when_telemetry_source_is_missing() -> None:
    """生产库没有既有 telemetry 表时必须显式不可用，不能伪造空成本。"""

    engine = create_engine(_database_url())
    with engine.begin() as connection:
        telemetry.drop(connection)
    engine.dispose()
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.get(
        "/api/telemetry/cost/by-company",
        headers=_auth_headers("session_finance"),
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "telemetry cost source is unavailable"


def test_cost_aggregation_endpoint_supports_company_ref_telemetry_source() -> None:
    """PRD telemetry 字段使用 company_ref，store 需兼容该既有表形态。"""

    engine = create_engine(_database_url())
    with engine.begin() as connection:
        telemetry.drop(connection)
        telemetry_events_with_company_ref.create(connection)
        connection.execute(
            telemetry_events_with_company_ref.insert(),
            [
                {
                    "id": "evt_company_ref_demo",
                    "company_ref": "company_demo",
                    "event_type": "prompt.completed",
                    "occurred_at": NOW - timedelta(hours=1),
                    "metadata": {
                        "model": "gemini-3-flash",
                        "token_in": 20,
                        "token_out": 2,
                        "cost_usd": "0.0000160000",
                    },
                },
                {
                    "id": "evt_company_ref_other",
                    "company_ref": "company_other",
                    "event_type": "prompt.completed",
                    "occurred_at": NOW - timedelta(hours=1),
                    "metadata": {
                        "model": "gemini-3-flash",
                        "token_in": 20_000,
                        "token_out": 2_000,
                        "cost_usd": "0.0160000000",
                    },
                },
            ],
        )
    engine.dispose()
    reset_engine_cache()
    client = TestClient(create_app())

    response = client.get(
        "/api/telemetry/cost/by-company",
        headers=_auth_headers("session_finance"),
    )

    assert response.status_code == 200
    assert response.json()["items"] == [
        {
            "company_id": "company_demo",
            "model": "gemini-3-flash",
            "total_token_in": 20,
            "total_token_out": 2,
            "total_cost_usd": "0.0000160000",
        }
    ]


def _insert_telemetry_rows(connection) -> None:
    connection.execute(
        telemetry.insert(),
        [
            _telemetry_row(
                "evt_demo_claude_1",
                "company_demo",
                NOW - timedelta(days=1),
                {
                    "model_version": "claude-opus-4-6",
                    "token_in": 100,
                    "token_out": 10,
                    "cost_usd": "0.0007500000",
                },
            ),
            _telemetry_row(
                "evt_demo_claude_2",
                "company_demo",
                NOW - timedelta(days=2),
                {
                    "module": "ocr",
                    "model_version": "claude-opus-4-6",
                    "token_in": 200,
                    "token_out": 20,
                    "cost_usd": "0.0015000000",
                },
            ),
            _telemetry_row(
                "evt_demo_classification",
                "company_demo",
                NOW - timedelta(hours=2),
                {
                    "module": "classification",
                    "model_version": "claude-opus-4-6",
                    "token_in": 10,
                    "token_out": 1,
                    "cost_usd": "0.0000750000",
                },
            ),
            _telemetry_row(
                "evt_demo_reconciliation",
                "company_demo",
                NOW - timedelta(hours=3),
                {
                    "module": "reconciliation",
                    "model_version": "claude-opus-4-6",
                    "token_in": 20,
                    "token_out": 2,
                    "cost_usd": "0.0001500000",
                },
            ),
            _telemetry_row(
                "evt_demo_approval",
                "company_demo",
                NOW - timedelta(hours=4),
                {
                    "module": "approval",
                    "model_version": "claude-opus-4-6",
                    "token_in": 30,
                    "token_out": 3,
                    "cost_usd": "0.0002250000",
                },
            ),
            _telemetry_row(
                "evt_demo_gemini",
                "company_demo",
                NOW - timedelta(days=3),
                {
                    "model_version": "gemini-3-flash",
                    "token_in": 100,
                    "token_out": 10,
                    "cost_usd": "0.0000800000",
                },
            ),
            _telemetry_row(
                "evt_demo_legacy_without_cost",
                "company_demo",
                NOW - timedelta(days=1),
                {
                    "model_version": "claude-opus-4-6",
                    "token_in": 9_999,
                    "token_out": 9_999,
                },
            ),
            _telemetry_row(
                "evt_demo_outside_window",
                "company_demo",
                NOW - timedelta(days=14),
                {
                    "model_version": "claude-opus-4-6",
                    "token_in": 1_000,
                    "token_out": 1_000,
                    "cost_usd": "0.0300000000",
                },
            ),
            _telemetry_row(
                "evt_demo_future",
                "company_demo",
                NOW + timedelta(days=1),
                {
                    "model_version": "claude-opus-4-6",
                    "token_in": 5_000,
                    "token_out": 5_000,
                    "cost_usd": "0.1500000000",
                },
            ),
            _telemetry_row(
                "evt_other_company",
                "company_other",
                NOW - timedelta(days=1),
                {
                    "model_version": "claude-opus-4-6",
                    "token_in": 10_000,
                    "token_out": 10_000,
                    "cost_usd": "0.3000000000",
                },
            ),
        ],
    )


def _telemetry_row(
    event_id: str,
    company_id: str,
    occurred_at: datetime,
    event_metadata: dict[str, object],
) -> dict[str, object]:
    return {
        "id": event_id,
        "company_id": company_id,
        "event_type": "prompt.completed",
        "occurred_at": occurred_at,
        "metadata": event_metadata,
    }


def _verifier_completed_event(
    *,
    model_version: str,
    token_in: int | None,
    token_out: int | None,
) -> dict[str, object]:
    events = build_verifier_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        tool_name="invoice_parse_checker",
        job_id="job_cost",
        business_ref_type="invoice",
        business_ref_id="invoice_cost",
        occurred_at=NOW.isoformat().replace("+00:00", "Z"),
        task_state="succeeded",
        verification_status="PASS",
        provider="anthropic",
        model_version=model_version,
        model_family="claude",
        prompt_id="verifier.prompt",
        prompt_version="v1",
        schema_version="invoice_verifier_v1",
        reason_code="verified",
        trigger_reason_code=None,
        latency_ms=120,
        token_in=token_in,
        token_out=token_out,
        evidence_hash="hash",
        provider_error_code=None,
    )
    return events[2]


def _membership(
    access_id: str,
    company_id: str,
    user_id: str,
    role: str,
) -> dict[str, object]:
    return {
        "id": access_id,
        "company_id": company_id,
        "user_id": user_id,
        "role": role,
    }


def _session(
    session_id: str,
    company_id: str,
    actor_id: str,
    *,
    share_scope: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "id": session_id,
        "company_id": company_id,
        "actor_id": actor_id,
        "actor_type": "user" if share_scope is None else "reviewer",
        "channel": "desktop",
        "share_scope": share_scope,
        "created_at": NOW,
    }


def _auth_headers(session_id: str) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _database_url() -> str:
    from os import environ

    return environ["KEEYA_DATABASE_URL"]
