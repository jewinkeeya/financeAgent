from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.application import dashboard_gate_status
from keeya_api.application.dashboard_gate_status import build_dashboard_gate_status_from_modules
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import companies, job_check_results, jobs, user_company_access, metadata, sessions, users


NOW = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)


@pytest.fixture()
def dashboard_gate_runtime_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database_url = f"sqlite:///{tmp_path / 'dashboard_gate.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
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
            jobs.insert().values(
                id="job_reconciliation_fail",
                company_id="company_demo",
                job_type="reconciliation_match",
                source_channel="desktop",
                initiator_id="user_finance_1",
                business_ref_type="reconciliation",
                business_ref_id="match_fail",
                task_state="failed",
                verification_status="FAIL",
            )
        )
        connection.execute(
            job_check_results.insert().values(
                id="check_reconciliation_fail",
                job_id="job_reconciliation_fail",
                checker_name="reconciliation_readiness_checker",
                status="FAIL",
                reason_code="checker_fail",
                summary="checker failed",
                details_json={"reason_codes": ["checker_fail"]},
                checked_version=1,
                rule_version="reconciliation_readiness_v1",
                checked_at=NOW,
            )
        )
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    reset_engine_cache()
    yield
    reset_engine_cache()


def test_dashboard_gate_overall_policy_all_pass_mixed_warn_any_fail() -> None:
    """
    测试说明：
    测试场景标识：
    test_dashboard_gate_overall_policy_all_pass_mixed_warn_any_fail
    统一 Dashboard Gate 聚合规则必须是任一 FAIL 阻断、两个 WARN 降级、否则 PASS。
    """
    pass_modules = _modules_with(("PASS", "PASS", "PASS", "PASS", "PASS", "PASS", "PASS"))
    warn_modules = _modules_with(("PASS", "WARN", "PASS", "WARN", "PASS", "PASS", "PASS"))
    fail_modules = _modules_with(("PASS", "WARN", "FAIL", "PASS", "PASS", "PASS", "PASS"))

    assert build_dashboard_gate_status_from_modules("company_demo", pass_modules)[
        "overall_verdict"
    ] == "PASS"
    assert build_dashboard_gate_status_from_modules("company_demo", warn_modules)[
        "overall_verdict"
    ] == "WARN"
    single_warn_modules = _modules_with(("PASS", "WARN", "PASS", "PASS", "PASS", "PASS", "PASS"))
    assert build_dashboard_gate_status_from_modules("company_demo", single_warn_modules)[
        "overall_verdict"
    ] == "PASS"
    verifier_deferral_modules = _modules_with(
        ("PASS", "PASS", "PASS", "PASS", "PASS", "PASS", "WARN")
    )
    verifier_deferral_modules["verifier_live"]["reason_code"] = "missing_live_credentials"
    assert build_dashboard_gate_status_from_modules("company_demo", verifier_deferral_modules)[
        "overall_verdict"
    ] == "WARN"
    failed = build_dashboard_gate_status_from_modules("company_demo", fail_modules)
    assert failed["overall_verdict"] == "FAIL"
    assert [item["module"] for item in failed["blocking_modules"]] == ["approval"]


def test_dashboard_gate_api_exposes_blocking_modules_and_links(
    dashboard_gate_runtime_db: None,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_dashboard_gate_api_exposes_blocking_modules_and_links
    API 发布判断必须外显失败模块清单和下钻链接，供前端红色 blocking band 消费。
    """
    client = TestClient(create_app())

    response = client.get(
        "/api/dashboard/gate-status",
        headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall_verdict"] == "FAIL"
    assert any(item["module"] == "reconciliation" for item in payload["blocking_modules"])
    assert payload["modules"]["reconciliation"]["details_url"] == "/app/transactions"
    assert payload["aggregation_policy"] == {
        "fail": "any_module_fail",
        "warn": "two_or_more_warnings",
        "pass": "no_fail_and_less_than_two_warnings",
    }


def test_dashboard_verifier_live_gate_requires_provider_pass_fail_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_dashboard_verifier_live_gate_requires_provider_pass_fail_coverage
    verifier live 证据即使全部 live_called=true，也必须覆盖每个 provider 的 PASS/FAIL。
    """
    evidence_path = tmp_path / "verifier-live.json"
    evidence_path.write_text(
        json.dumps(
            {
                "provider_mode": "live",
                "records": [
                    {
                        "provider_name": provider_name,
                        "provider_mode": "live",
                        "live_called": True,
                        "verdict": "FAIL",
                        "reason_code": f"{provider_name}_fail_{index}",
                    }
                    for provider_name in (
                        "classification_chat",
                        "approval_chat",
                        "reporting_chat",
                        "generic_chat",
                    )
                    for index in range(3)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        dashboard_gate_status,
        "VERIFIER_LIVE_EVIDENCE_PATH",
        evidence_path,
    )

    gate = dashboard_gate_status._verifier_live_gate()

    assert gate["verdict"] == "FAIL"
    assert gate["reason_code"] == "live_evidence_provider_coverage_missing"


def test_dashboard_verifier_live_gate_accepts_live_provider_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_dashboard_verifier_live_gate_accepts_live_provider_matrix
    4 provider x 3 sample 且每个 provider 含 PASS/FAIL 时才允许 Dashboard 模块 PASS。
    """
    evidence_path = tmp_path / "verifier-live.json"
    evidence_path.write_text(
        json.dumps(
            {
                "provider_mode": "live",
                "records": [
                    {
                        "provider_name": provider_name,
                        "provider_mode": "live",
                        "live_called": True,
                        "verdict": verdict,
                        "reason_code": f"{provider_name}_{verdict.lower()}_{index}",
                    }
                    for provider_name in (
                        "classification_chat",
                        "approval_chat",
                        "reporting_chat",
                        "generic_chat",
                    )
                    for index, verdict in enumerate(("PASS", "FAIL", "PASS"), start=1)
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        dashboard_gate_status,
        "VERIFIER_LIVE_EVIDENCE_PATH",
        evidence_path,
    )

    gate = dashboard_gate_status._verifier_live_gate()

    assert gate["verdict"] == "PASS"
    assert gate["reason_code"] == "live_evidence_completed"


def test_dashboard_verifier_live_gate_rejects_fake_or_extra_provider_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_dashboard_verifier_live_gate_rejects_fake_or_extra_provider_matrix
    Dashboard verifier gate 不能接受 fake mode 或超出 4x3 provider 矩阵的 artifact。
    """
    evidence_path = tmp_path / "verifier-live.json"
    evidence_path.write_text(
        json.dumps(
            {
                "provider_mode": "fake",
                "records": [
                    {
                        "provider_name": provider_name,
                        "provider_mode": "fake",
                        "live_called": True,
                        "verdict": verdict,
                        "reason_code": f"{provider_name}_{verdict.lower()}_{index}",
                    }
                    for provider_name in (
                        "classification_chat",
                        "approval_chat",
                        "reporting_chat",
                        "generic_chat",
                        "unexpected_provider",
                    )
                    for index, verdict in enumerate(("PASS", "FAIL", "PASS"), start=1)
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        dashboard_gate_status,
        "VERIFIER_LIVE_EVIDENCE_PATH",
        evidence_path,
    )

    gate = dashboard_gate_status._verifier_live_gate()

    assert gate["verdict"] == "FAIL"
    assert gate["reason_code"] == "live_evidence_not_live"


def _modules_with(verdicts: tuple[str, str, str, str, str, str, str]) -> dict[str, dict[str, object]]:
    names = (
        "classification",
        "reconciliation",
        "approval",
        "reporting",
        "ingestion",
        "L10",
        "verifier_live",
    )
    return {
        name: {
            "verdict": verdict,
            "reason_code": f"{name}_{verdict.lower()}",
            "source": "test",
            "refresh_cadence": "test",
            "ci_threshold": "test",
            "details_url": f"/app/test/{name}",
        }
        for name, verdict in zip(names, verdicts, strict=True)
    }
