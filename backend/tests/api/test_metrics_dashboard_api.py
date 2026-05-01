from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    audit_logs,
    classifications,
    companies,
    job_check_results,
    jobs,
    user_company_access,
    metadata,
    sessions,
    users,
)

NOW = datetime(2026, 4, 17, 10, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def metrics_api_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API 测试必须经过真实 app 挂载，不直接 include 新 router。"""

    database_url = f"sqlite:///{tmp_path / 'metrics_api_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(
            users.insert().values(id="user_finance_1", email="finance@example.com")
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_finance_1",
                company_id="company_demo",
                user_id="user_finance_1",
                role="finance",
            )
        )
        connection.execute(
            sessions.insert().values(
                id="web:desktop:finance-session",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_type="user",
                channel="desktop",
            )
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification_auto",
                    "company_id": "company_demo",
                    "transaction_id": "txn_auto",
                    "classification_status": "auto_classified",
                    "status": "auto_classified",
                    "created_by": "system",
                },
                {
                    "id": "classification_manual",
                    "company_id": "company_demo",
                    "transaction_id": "txn_manual",
                    "classification_status": "user_corrected",
                    "status": "user_corrected",
                    "created_by": "user_finance_1",
                },
            ],
        )
        _insert_jobs(connection)
        _insert_checks(connection)
        _insert_audit_logs(connection)
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    reset_engine_cache()


def test_get_quality_metrics_returns_four_metrics_and_governance() -> None:
    """质量 API 的 company_id 必须来自本地 auth header，而不是 query。"""

    client = TestClient(create_app())

    response = client.get("/api/metrics/quality", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert set(payload["metrics"]) == {"FCA", "HCR", "OCR-CR", "RGR"}
    assert payload["metrics"]["FCA"]["value"] == 0.5
    assert payload["metrics"]["HCR"]["value"] == 0.5
    assert payload["metrics"]["RGR"]["value"] == 1.0
    assert payload["metrics"]["RGR"]["governance"]["release_gate"] == "release_gate"
    assert payload["metrics"]["FCA"]["governance"]["source"] == "business_table:classifications"

    deferred_codes = {item["code"] for item in payload["deferred_metrics"]}
    assert {"IRA", "FSR", "BCA", "GIR"} <= deferred_codes
    assert "GIR" not in payload["metrics"]
    assert all("value" not in item for item in payload["deferred_metrics"])


def test_quality_metrics_ignore_client_company_override() -> None:
    """租户边界来自 AuthContext，query company_id 不能覆盖服务端身份。"""

    client = TestClient(create_app())

    response = client.get(
        "/api/metrics/quality?company_id=company_other",
        headers=_auth_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["metrics"]["FCA"]["denominator"] == 2


def test_dashboard_returns_four_panels_with_role_channel_split() -> None:
    """Dashboard 四板块要分清 audit 源和 jobs 源，不能跨源混算。"""

    client = TestClient(create_app())

    response = client.get("/api/metrics/dashboard", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) >= {"company_id", "quality", "risk", "operations", "human_machine"}

    quality_breakdown = payload["quality"]["role_channel_breakdown"]
    assert quality_breakdown["employee+team_bot"]["count"] == 1
    assert quality_breakdown["finance+desktop"]["count"] == 1
    assert quality_breakdown["owner+team_bot"]["count"] == 1
    assert quality_breakdown["owner+desktop"]["count"] == 1
    assert quality_breakdown["unsupported"]["employee+desktop"]["count"] == 1
    assert {item["code"] for item in payload["quality"]["deferred_metrics"]} == {"IRA"}

    risk = payload["risk"]
    assert risk["verification_status_distribution"] == {"FAIL": 1, "PASS": 2, "WARN": 1}
    assert risk["metrics"]["GIR"]["value"] is None
    assert risk["metrics"]["GIR"]["governance"]["release_gate"] is True
    assert {item["code"] for item in risk["deferred_metrics"]} == {"FSR", "BCA"}
    assert "value" not in risk["deferred_metrics"][0]

    operations = payload["operations"]
    assert operations["task_state_distribution"] == {
        "requires_user_action": 1,
        "running": 1,
        "succeeded": 3,
    }
    assert operations["segments"]["finance+desktop"]["count"] == 1
    assert operations["segments"]["employee+team_bot"]["count"] == 1
    assert operations["segments"]["owner+team_bot"]["count"] == 1
    assert operations["segments"]["owner+desktop"]["count"] == 1
    assert {item["code"] for item in operations["deferred_metrics"]} == {
        "p95_latency",
        "retry_rate",
        "timeout_rate",
        "token_cost",
    }

    human_machine = payload["human_machine"]
    assert human_machine["requires_user_action_distribution"]["employee+team_bot"] == 1
    assert human_machine["hcr"]["code"] == "HCR"
    assert {item["code"] for item in human_machine["deferred_metrics"]} == {
        "approval_duration",
    }
    for panel_name in ("quality", "risk", "operations", "human_machine"):
        for deferred in payload[panel_name]["deferred_metrics"]:
            assert "value" not in deferred
            assert "numerator" not in deferred
            assert "denominator" not in deferred


def test_dashboard_does_not_double_count_same_job_across_audit_and_jobs() -> None:
    """同一 job_id 同时进入 audit/job 表时，各板块只能按自己的事实源计数。"""

    client = TestClient(create_app())

    response = client.get("/api/metrics/dashboard", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["quality"]["role_channel_breakdown"]["finance+desktop"]["count"] == 1
    assert payload["operations"]["segments"]["finance+desktop"]["count"] == 1
    assert payload["risk"]["segments"]["finance+desktop"]["count"] == 1


def test_get_dashboard_gate_status_returns_seven_module_release_verdicts() -> None:
    """统一发布门禁端点必须只读聚合七个模块的 PASS/WARN/FAIL 状态。"""

    client = TestClient(create_app())

    response = client.get("/api/dashboard/gate-status", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert payload["overall_verdict"] == "FAIL"
    assert set(payload["modules"]) == {
        "classification",
        "reconciliation",
        "approval",
        "reporting",
        "ingestion",
        "L10",
        "verifier_live",
    }
    assert payload["modules"]["reporting"]["verdict"] == "PASS"
    assert payload["modules"]["ingestion"]["source"] == "business_table:job_check_results"
    assert payload["modules"]["verifier_live"]["verdict"] in {"FAIL", "WARN"}
    assert payload["modules"]["verifier_live"]["reason_code"] in {
        "live_evidence_missing",
        "missing_live_credentials",
    }
    for module_payload in payload["modules"].values():
        assert module_payload["refresh_cadence"]
        assert module_payload["ci_threshold"]


def _auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": "web:desktop:finance-session",
        "X-Keeya-Request-Source": "page_action",
    }


def _insert_jobs(connection) -> None:
    # 四个正常 role/channel 组合和一个运行中任务覆盖 Dashboard 分桶。
    connection.execute(
        jobs.insert(),
        [
            _job(
                "job_employee_bot",
                "company_demo",
                "invoice_ocr",
                "team_bot",
                "employee",
                "requires_user_action",
                "WARN",
            ),
            _job(
                "job_finance_desktop",
                "company_demo",
                "report_generation",
                "desktop",
                "finance",
                "succeeded",
                "PASS",
            ),
            _job(
                "job_owner_bot",
                "company_demo",
                "approval",
                "team_bot",
                "owner",
                "succeeded",
                "PASS",
            ),
            _job(
                "job_owner_desktop",
                "company_demo",
                "report_view",
                "desktop",
                "owner",
                "succeeded",
                "PASS",
            ),
            _job(
                "job_running",
                "company_demo",
                "classification",
                "system",
                None,
                "running",
                "pending",
            ),
            _job(
                "job_other_company",
                "company_other",
                "report_generation",
                "desktop",
                "finance",
                "succeeded",
                "PASS",
            ),
        ],
    )


def _insert_checks(connection) -> None:
    connection.execute(
        job_check_results.insert(),
        [
            _check("check_employee_bot", "job_employee_bot", "WARN", "legal_risk:siret_missing"),
            _check("check_finance_desktop", "job_finance_desktop", "PASS", None),
            _check("check_owner_bot", "job_owner_bot", "PASS", None),
            _check("check_running", "job_running", "FAIL", "OCR_CORE_FIELDS_INSUFFICIENT"),
            _check("check_other_company", "job_other_company", "PASS", None),
        ],
    )


def _insert_audit_logs(connection) -> None:
    connection.execute(
        audit_logs.insert(),
        [
            _audit("audit_employee_bot", "employee", "bot_card", "job_employee_bot"),
            _audit("audit_finance_desktop", "finance", "page_action", "job_finance_desktop"),
            _audit("audit_owner_bot", "owner", "bot_card", "job_owner_bot"),
            _audit("audit_owner_desktop", "owner", "page_action", "job_owner_desktop"),
            _audit("audit_employee_desktop", "employee", "page_action", None),
            _audit(
                "audit_other_company",
                "finance",
                "page_action",
                "job_other_company",
                "company_other",
            ),
        ],
    )


def _job(
    job_id: str,
    company_id: str,
    job_type: str,
    source_channel: str,
    required_actor_role: str | None,
    task_state: str,
    verification_status: str,
) -> dict[str, object]:
    return {
        "id": job_id,
        "company_id": company_id,
        "job_type": job_type,
        "source_channel": source_channel,
        "initiator_id": "user_finance_1",
        "required_actor_role": required_actor_role,
        "business_ref_type": "test_ref",
        "business_ref_id": job_id,
        "task_state": task_state,
        "verification_status": verification_status,
    }


def _check(
    check_id: str,
    job_id: str,
    status: str,
    reason_code: str | None,
) -> dict[str, object]:
    return {
        "id": check_id,
        "job_id": job_id,
        "checker_name": "invoice_parse_checker",
        "status": status,
        "reason_code": reason_code,
        "summary": f"check {status}",
        "details_json": {"reason_codes": [reason_code] if reason_code else []},
        "checked_version": 1,
        "rule_version": "invoice_parse_checker_v1",
        "checked_at": NOW,
    }


def _audit(
    audit_id: str,
    actor_role: str,
    request_source: str,
    job_id: str | None,
    company_id: str = "company_demo",
) -> dict[str, object]:
    return {
        "id": audit_id,
        "company_id": company_id,
        "actor_id": f"actor_{audit_id}",
        "actor_role": actor_role,
        "action": "metrics.test_event",
        "object_type": "job",
        "object_id": job_id or audit_id,
        "request_source": request_source,
        "job_id": job_id,
        "created_at": NOW,
    }
