from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select

from keeya_api.application.metrics_aggregation import build_quality_metrics
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    classifications,
    companies,
    job_check_results,
    jobs,
    metadata,
)

NOW = datetime(2026, 4, 17, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def metrics_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """每个指标用例都用独立 SQLite，避免跨 company 断言被旧数据污染。"""

    database_url = f"sqlite:///{tmp_path / 'metrics_runtime.db'}"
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
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()


def test_quality_metrics_compute_core_rates_with_company_isolation() -> None:
    """FCA/HCR/RGR/OCR-CR 都必须只读当前 company 的正式表行。"""

    engine = create_engine(_database_url())
    with engine.begin() as connection:
        _insert_classifications(
            connection,
            [
                ("classification_a_1", "company_demo", "txn_a_1", "auto_classified"),
                ("classification_a_2", "company_demo", "txn_a_2", "auto_classified"),
                ("classification_a_3", "company_demo", "txn_a_3", "user_corrected"),
                ("classification_a_pending", "company_demo", "txn_a_pending", "pending"),
                ("classification_b_1", "company_other", "txn_b_1", "user_corrected"),
            ],
        )
        _insert_jobs(
            connection,
            [
                ("job_ocr_pass", "company_demo", "invoice_ocr", "succeeded", "PASS"),
                ("job_ocr_warn", "company_demo", "invoice_ocr", "requires_user_action", "WARN"),
                ("job_ocr_fail", "company_demo", "invoice_ocr", "failed", "FAIL"),
                ("job_ocr_other_company", "company_other", "invoice_ocr", "succeeded", "PASS"),
                ("job_report_pass", "company_demo", "report_generation", "succeeded", "PASS"),
                ("job_report_warn", "company_demo", "report_generation", "succeeded", "WARN"),
                ("job_report_running", "company_demo", "report_generation", "running", "pending"),
                ("job_report_other", "company_other", "report_generation", "succeeded", "PASS"),
            ],
        )
        _insert_checks(
            connection,
            [
                (
                    "check_ocr_pass",
                    "job_ocr_pass",
                    "PASS",
                    None,
                    {"reason_codes": [], "source_file_id": "file_1"},
                ),
                (
                    "check_ocr_warn",
                    "job_ocr_warn",
                    "WARN",
                    "legal_risk:siret_missing",
                    {"reason_codes": ["legal_risk:siret_missing"]},
                ),
                (
                    "check_ocr_fail",
                    "job_ocr_fail",
                    "FAIL",
                    "missing_core_fields:supplier_name",
                    {"reason_codes": ["missing_core_fields:supplier_name"]},
                ),
                (
                    "check_ocr_other_company",
                    "job_ocr_other_company",
                    "PASS",
                    None,
                    {"reason_codes": []},
                ),
            ],
        )

        manual_fca_denominator = connection.execute(
            select(func.count())
            .select_from(classifications)
            .where(
                classifications.c.company_id == "company_demo",
                classifications.c.status.in_(("auto_classified", "user_corrected")),
            )
        ).scalar_one()
        manual_fca_numerator = connection.execute(
            select(func.count())
            .select_from(classifications)
            .where(
                classifications.c.company_id == "company_demo",
                classifications.c.status == "auto_classified",
            )
        ).scalar_one()

    payload = build_quality_metrics(company_id="company_demo")
    metrics = payload["metrics"]

    assert metrics["FCA"]["numerator"] == manual_fca_numerator
    assert metrics["FCA"]["denominator"] == manual_fca_denominator
    assert metrics["FCA"]["value"] == pytest.approx(2 / 3)
    assert metrics["HCR"]["numerator"] == 1
    assert metrics["HCR"]["denominator"] == 3
    assert metrics["OCR-CR"]["numerator"] == 2
    assert metrics["OCR-CR"]["denominator"] == 3
    assert metrics["RGR"]["numerator"] == 1
    assert metrics["RGR"]["denominator"] == 3


def test_ocr_cr_uses_core_field_compatibility_without_new_collection_shape() -> None:
    """OCR-CR 只消费既有 checker details，不要求 telemetry 写新字段。"""

    engine = create_engine(_database_url())
    with engine.begin() as connection:
        _insert_jobs(
            connection,
            [
                ("job_rule_pass", "company_demo", "invoice_ocr", "failed", "FAIL"),
                ("job_rule_fail", "company_demo", "invoice_ocr", "succeeded", "PASS"),
                ("job_top_reason", "company_demo", "invoice_ocr", "succeeded", "PASS"),
                ("job_failure_type", "company_demo", "invoice_ocr", "requires_user_action", "WARN"),
            ],
        )
        _insert_checks(
            connection,
            [
                (
                    "check_rule_pass",
                    "job_rule_pass",
                    "FAIL",
                    "amount_triangle_failed",
                    {
                        "details": {
                            "rule_results": [
                                {"name": "core_fields", "status": "PASS"},
                                {"name": "amount_triangle", "status": "FAIL"},
                            ]
                        }
                    },
                ),
                (
                    "check_rule_fail",
                    "job_rule_fail",
                    "PASS",
                    None,
                    {
                        "rule_results": [
                            {"name": "core_fields", "status": "FAIL"},
                        ]
                    },
                ),
                (
                    "check_top_reason",
                    "job_top_reason",
                    "PASS",
                    "OCR_CORE_FIELD_PARTIAL_MISSING",
                    {"reason_codes": []},
                ),
                (
                    "check_failure_type",
                    "job_failure_type",
                    "WARN",
                    "core_field_missing",
                    {"failure_type": "core_field_missing", "reason_codes": []},
                ),
            ],
        )

    payload = build_quality_metrics(company_id="company_demo")

    assert payload["metrics"]["OCR-CR"]["numerator"] == 1
    assert payload["metrics"]["OCR-CR"]["denominator"] == 4


def test_quality_metrics_include_governance_and_deferred_metadata_only() -> None:
    """未实现指标只能作为 deferred 元数据出现，不能伪造 0 值。"""

    payload = build_quality_metrics(company_id="company_demo")

    for metric_code in ("FCA", "HCR", "OCR-CR", "RGR"):
        metric = payload["metrics"][metric_code]
        assert set(metric["governance"]) == {
            "owner",
            "source",
            "refresh_cadence",
            "release_gate",
        }
        assert metric["governance"]["release_gate"] in {"release_gate", "observation"}

    deferred_by_code = {item["code"]: item for item in payload["deferred_metrics"]}
    assert {"IRA", "FSR", "BCA", "GIR"} <= set(deferred_by_code)
    for deferred in deferred_by_code.values():
        assert deferred["status"] == "deferred"
        assert "value" not in deferred
        assert "numerator" not in deferred
        assert "denominator" not in deferred


def _database_url() -> str:
    from os import environ

    return environ["KEEYA_DATABASE_URL"]


def _insert_classifications(connection, rows: list[tuple[str, str, str, str]]) -> None:
    # 测试只关心分类状态口径；transaction FK 在 SQLite 默认配置下不启用，
    # 因此不额外造流水，避免把指标测试扩散成流水夹具测试。
    connection.execute(
        classifications.insert(),
        [
            {
                "id": classification_id,
                "company_id": company_id,
                "transaction_id": transaction_id,
                "classification_status": status,
                "status": status,
                "created_by": "system",
            }
            for classification_id, company_id, transaction_id, status in rows
        ],
    )


def _insert_jobs(
    connection,
    rows: list[tuple[str, str, str, str, str]],
) -> None:
    connection.execute(
        jobs.insert(),
        [
            {
                "id": job_id,
                "company_id": company_id,
                "job_type": job_type,
                "source_channel": "desktop",
                "initiator_id": "user_finance_1",
                "business_ref_type": "test_ref",
                "business_ref_id": job_id,
                "task_state": task_state,
                "verification_status": verification_status,
            }
            for job_id, company_id, job_type, task_state, verification_status in rows
        ],
    )


def _insert_checks(
    connection,
    rows: list[tuple[str, str, str, str | None, dict[str, object]]],
) -> None:
    connection.execute(
        job_check_results.insert(),
        [
            {
                "id": check_id,
                "job_id": job_id,
                "checker_name": "invoice_parse_checker",
                "status": status,
                "reason_code": reason_code,
                "summary": f"check {status}",
                "details_json": details,
                "checked_version": 1,
                "rule_version": "invoice_parse_checker_v1",
                "checked_at": NOW,
            }
            for check_id, job_id, status, reason_code, details in rows
        ],
    )
