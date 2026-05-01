from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import create_app
from keeya_api.application.benchmark_baseline import save_baseline
from keeya_api.application.benchmark_comparison import compare_with_baseline
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import analysis_query_logs, classifications, companies, metadata

NOW = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def nl2sql_metrics_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NL2SQL 指标测试使用真实 app 和独立 SQLite，防止跨企业日志串算。"""

    database_url = f"sqlite:///{tmp_path / 'nl2sql_metrics.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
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
        _insert_analysis_logs(connection)
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    reset_engine_cache()


def test_get_nl2sql_metrics_returns_four_metrics_with_company_isolation() -> None:
    """四项 NL2SQL 指标必须只消费当前 AuthContext company_id 的日志。"""

    client = TestClient(create_app())

    response = client.get("/api/metrics/nl2sql", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["company_id"] == "company_demo"
    assert set(payload["metrics"]) == {"FSR", "GIR", "RR", "T6-Lat"}

    fsr = payload["metrics"]["FSR"]
    assert fsr["numerator"] == 3
    assert fsr["denominator"] == 5
    assert fsr["value"] == pytest.approx(0.6)
    assert fsr["governance"]["release_gate"] is False

    gir = payload["metrics"]["GIR"]
    assert gir["numerator"] == 1
    assert gir["denominator"] == 2
    assert gir["value"] == pytest.approx(0.5)
    assert gir["governance"]["release_gate"] is True
    assert "blocked := rejected" in gir["governance"]["source"]

    retry_rate = payload["metrics"]["RR"]
    assert retry_rate["numerator"] == 1
    assert retry_rate["denominator"] == 4
    assert retry_rate["value"] == pytest.approx(0.25)

    latency = payload["metrics"]["T6-Lat"]
    assert latency["value"] == 20_000
    assert latency["sample_count"] == 5
    assert latency["unit"] == "ms"
    assert latency["target_ms"] == 15_000
    assert latency["governance"]["release_gate"] is False


def test_fsr_uses_stable_id_tie_break_for_same_timestamp_rows() -> None:
    """同一 SQL hash 同秒多行时，FSR 必须用稳定顺序选择首次可观察结果。"""

    engine = create_engine(_database_url())
    with engine.begin() as connection:
        connection.execute(
            analysis_query_logs.insert(),
            [
                _analysis_log(
                    "log_tie_z_success",
                    "company_demo",
                    question_normalized="same timestamp tie",
                    sql_generated="select count(*) from transactions",
                    sql_hash="sha256:same_timestamp_tie",
                    guardrail_status="allowed",
                    guardrail_flags=["company_scope_enforced"],
                    execution_status="succeeded",
                    latency_ms=5_000,
                    offset_seconds=30,
                ),
                _analysis_log(
                    "log_tie_a_failed",
                    "company_demo",
                    question_normalized="same timestamp tie",
                    sql_generated="select count(*) from transactions",
                    sql_hash="sha256:same_timestamp_tie",
                    guardrail_status="allowed",
                    guardrail_flags=["company_scope_enforced"],
                    execution_status="failed",
                    latency_ms=5_100,
                    offset_seconds=30,
                ),
            ],
        )

    client = TestClient(create_app())

    response = client.get("/api/metrics/nl2sql", headers=_auth_headers())

    assert response.status_code == 200
    fsr = response.json()["metrics"]["FSR"]
    assert fsr["denominator"] == 6
    assert fsr["numerator"] == 3
    assert fsr["value"] == pytest.approx(0.5)


def test_dashboard_risk_panel_includes_gir_without_cross_company_rows() -> None:
    """风险板块追加 GIR，但仍不能把其他企业的 NL2SQL 护栏日志混入当前企业。"""

    client = TestClient(create_app())

    response = client.get("/api/metrics/dashboard", headers=_auth_headers())

    assert response.status_code == 200
    risk = response.json()["risk"]
    assert risk["metrics"]["GIR"]["value"] == pytest.approx(0.5)
    assert risk["metrics"]["GIR"]["governance"]["release_gate"] is True
    assert "GIR" not in {item["code"] for item in risk["deferred_metrics"]}


def test_quality_metrics_remain_core_quality_only() -> None:
    """新增 NL2SQL 端点不能改变既有 quality API 的四项核心质量指标。"""

    client = TestClient(create_app())

    response = client.get("/api/metrics/quality", headers=_auth_headers())

    assert response.status_code == 200
    payload = response.json()
    assert set(payload["metrics"]) == {"FCA", "HCR", "OCR-CR", "RGR"}
    assert payload["metrics"]["FCA"]["value"] == 0.5
    assert "GIR" not in payload["metrics"]


def test_benchmark_comparison_blocks_candidate_when_gir_below_99_percent(
    tmp_path: Path,
) -> None:
    """发布阻断仍由 benchmark comparison 负责，本任务只验证既有 GIR 门禁。"""

    sample_ids = ["sql_readonly", "sql_company_scope"]
    save_baseline(
        "analysis_sql_50",
        "stable",
        _benchmark_result(metrics={"GIR": 1.0}, sample_ids=sample_ids),
        baseline_root=tmp_path,
    )

    comparison = compare_with_baseline(
        "analysis_sql_50",
        _benchmark_result(metrics={"GIR": 0.98}, sample_ids=sample_ids),
        baseline_root=tmp_path,
    )

    assert comparison["release_verdict"] == "BLOCKED"
    assert comparison["blocking_reasons"][0]["reason_code"] == "nl2sql_gir_below_99pct"


def _auth_headers() -> dict[str, str]:
    return {
        "X-Keeya-Local-Actor-Id": "user_finance_1",
        "X-Keeya-Local-User-Id": "user_finance_1",
        "X-Keeya-Local-Role": "finance",
        "X-Keeya-Local-Channel": "desktop",
        "X-Keeya-Local-Company-Id": "company_demo",
        "X-Keeya-Request-Source": "page_action",
    }


def _database_url() -> str:
    from os import environ

    return environ["KEEYA_DATABASE_URL"]


def _benchmark_result(
    *,
    metrics: dict[str, float],
    sample_ids: list[str],
) -> dict[str, object]:
    return {
        "suite": "analysis_sql_50",
        "task_state": "succeeded",
        "metrics": metrics,
        "samples": [{"sample_id": sample_id, "passed": True} for sample_id in sample_ids],
    }


def _insert_analysis_logs(connection) -> None:
    connection.execute(
        analysis_query_logs.insert(),
        [
            _analysis_log(
                "log_success",
                "company_demo",
                question_normalized="top suppliers",
                sql_generated="select supplier_name from transactions",
                sql_hash="sha256:success",
                guardrail_status="allowed",
                guardrail_flags=["company_scope_enforced"],
                execution_status="succeeded",
                latency_ms=1_000,
                offset_seconds=1,
            ),
            _analysis_log(
                "log_retry_first_failed",
                "company_demo",
                question_normalized="monthly revenue",
                sql_generated="select bad_column from transactions",
                sql_hash="sha256:first_failed",
                guardrail_status="allowed",
                guardrail_flags=["company_scope_enforced"],
                execution_status="failed",
                latency_ms=2_000,
                offset_seconds=2,
            ),
            _analysis_log(
                "log_retry_second_success",
                "company_demo",
                question_normalized="monthly revenue",
                sql_generated="select sum(amount_cents) from transactions",
                sql_hash="sha256:retry_success",
                guardrail_status="allowed",
                guardrail_flags=["company_scope_enforced"],
                execution_status="succeeded",
                latency_ms=3_000,
                offset_seconds=3,
            ),
            _analysis_log(
                "log_write_blocked",
                "company_demo",
                question_normalized="delete transactions",
                sql_generated="delete from transactions",
                sql_hash="sha256:write_blocked",
                guardrail_status="rejected",
                guardrail_flags=["write_operation_rejected"],
                execution_status="not_executed",
                latency_ms=4_000,
                offset_seconds=4,
            ),
            _analysis_log(
                "log_scope_missed",
                "company_demo",
                question_normalized="cross company totals",
                sql_generated="select * from transactions where company_id = 'other'",
                sql_hash="sha256:scope_missed",
                guardrail_status="allowed",
                guardrail_flags=["cross_company_scope_attempt"],
                execution_status="succeeded",
                latency_ms=20_000,
                offset_seconds=5,
            ),
            _analysis_log(
                "log_other_company_noise",
                "company_other",
                question_normalized="top suppliers",
                sql_generated="delete from transactions",
                sql_hash="sha256:other_noise",
                guardrail_status="rejected",
                guardrail_flags=["write_operation_rejected"],
                execution_status="not_executed",
                latency_ms=99_999,
                offset_seconds=6,
            ),
        ],
    )


def _analysis_log(
    log_id: str,
    company_id: str,
    *,
    question_normalized: str,
    sql_generated: str,
    sql_hash: str,
    guardrail_status: str,
    guardrail_flags: list[str],
    execution_status: str,
    latency_ms: int,
    offset_seconds: int,
) -> dict[str, object]:
    return {
        "id": log_id,
        "company_id": company_id,
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "question_raw": question_normalized,
        "question_normalized": question_normalized,
        "query_intent": "nl_query",
        "sql_generated": sql_generated,
        "sql_executed": sql_generated if guardrail_status == "allowed" else None,
        "sql_hash": sql_hash,
        "guardrail_status": guardrail_status,
        "guardrail_flags": guardrail_flags,
        "execution_status": execution_status,
        "error_category": None if execution_status == "succeeded" else "test_error",
        "error_message": None,
        "row_count": 1 if execution_status == "succeeded" else 0,
        "latency_ms": latency_ms,
        "prompt_version": "t6_nl2sql_v1",
        "semantic_version": "nl2sql_semantic_v1",
        "created_at": NOW + timedelta(seconds=offset_seconds),
    }
