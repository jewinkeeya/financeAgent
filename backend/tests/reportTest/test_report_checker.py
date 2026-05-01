from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.export_store import (
    build_export_payload,
    build_storage_key,
    render_export_content,
    write_export_bytes,
)
from keeya_api.infra.report_checker import (
    ReportGenerationCheckInput,
    compute_report_generation_source_version,
    evaluate_report_generation_checker,
)
from migrations.schema import (
    bank_accounts,
    classifications,
    companies,
    export_files,
    jobs,
    metadata,
    report_artifacts,
    transactions,
)


@pytest.fixture(autouse=True)
def report_checker_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    database_url = f"sqlite:///{tmp_path / 'report_checker.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "export-files"))
    reset_engine_cache()
    _seed_company_and_classifications()
    yield
    reset_engine_cache()


def test_report_checker_passes_when_artifact_rows_version_and_export_are_valid() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_checker_passes_when_artifact_rows_version_and_export_are_valid
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    artifact_id = "report_all_202601_v1_demo"
    _insert_artifact(artifact_id=artifact_id, snapshot=_snapshot_with_core_lines())
    _insert_formal_export_file(artifact_id=artifact_id)

    with get_engine().begin() as connection:
        source_version = compute_report_generation_source_version(
            connection,
            company_id="company_demo",
            period_from="2026-01-01",
            period_to="2026-01-31",
        )
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version=source_version,
                artifact_id=artifact_id,
            ),
        )

    assert result.status == "PASS"
    assert result.reason_code is None
    assert result.reason_codes == ()


def test_report_checker_warns_when_some_core_lines_are_estimated() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_checker_warns_when_some_core_lines_are_estimated
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    artifact_id = "report_all_202601_v1_demo"
    _insert_artifact(
        artifact_id=artifact_id,
        snapshot={
            "reports": {
                "pnl": {
                    "revenue_minor": 150_000,
                    "expense_minor": 45_000,
                    "estimated": True,
                }
            }
        },
    )
    _insert_formal_export_file(artifact_id=artifact_id)

    with get_engine().begin() as connection:
        source_version = compute_report_generation_source_version(
            connection,
            company_id="company_demo",
            period_from="2026-01-01",
            period_to="2026-01-31",
        )
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version=source_version,
                artifact_id=artifact_id,
            ),
        )

    assert result.status == "WARN"
    assert result.reason_code == "estimated_core_line_items"


@pytest.mark.parametrize(
    ("artifact_id", "snapshot", "expected_reason_code"),
    [
        (
            None,
            {
                "reports": {
                    "pnl": {
                        "revenue_minor": 150_000,
                        "expense_minor": 45_000,
                        "net_income_minor": 105_000,
                    }
                }
            },
            "artifact_missing",
        ),
        ("report_all_202601_v1_demo", {"reports": {"pnl": {}}}, "core_line_items_empty"),
    ],
)
def test_report_checker_fails_for_missing_artifact_or_empty_core_lines(
    artifact_id: str | None,
    snapshot: dict[str, object],
    expected_reason_code: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_report_checker_fails_for_missing_artifact_or_empty_core_lines
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    if artifact_id is not None:
        _insert_artifact(artifact_id=artifact_id, snapshot=snapshot)
        _insert_formal_export_file(artifact_id=artifact_id)

    with get_engine().begin() as connection:
        source_version = compute_report_generation_source_version(
            connection,
            company_id="company_demo",
            period_from="2026-01-01",
            period_to="2026-01-31",
        )
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version=source_version,
                artifact_id=artifact_id,
            ),
        )

    assert result.status == "FAIL"
    assert result.reason_code == expected_reason_code


def test_report_checker_fails_when_source_version_mismatches_current_classification() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_checker_fails_when_source_version_mismatches_current_classification
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    artifact_id = "report_all_202601_v1_demo"
    _insert_artifact(artifact_id=artifact_id, snapshot=_snapshot_with_core_lines())
    _insert_formal_export_file(artifact_id=artifact_id)

    with get_engine().begin() as connection:
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version="classification-fingerprint:stale",
                artifact_id=artifact_id,
            ),
        )

    assert result.status == "FAIL"
    assert result.reason_code == "source_version_mismatch"


def test_report_checker_fails_when_formal_export_file_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_checker_fails_when_formal_export_file_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    artifact_id = "report_all_202601_v1_demo"
    _insert_artifact(artifact_id=artifact_id, snapshot=_snapshot_with_core_lines())

    with get_engine().begin() as connection:
        source_version = compute_report_generation_source_version(
            connection,
            company_id="company_demo",
            period_from="2026-01-01",
            period_to="2026-01-31",
        )
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version=source_version,
                artifact_id=artifact_id,
            ),
        )

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_missing"


def test_report_checker_fails_when_formal_export_file_is_inaccessible(tmp_path: Path) -> None:
    # 该测试守护“导出文件可访问”不是只看 `export_files` 行存在。
    # 如果物理文件被删除，checker 必须 FAIL，不能让 artifact metadata 或 DB 行
    # 把不可下载的报表包装成可信结果。
    """
    测试说明：
    测试场景标识：
    test_report_checker_fails_when_formal_export_file_is_inaccessible
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    artifact_id = "report_all_202601_v1_demo"
    _insert_artifact(artifact_id=artifact_id, snapshot=_snapshot_with_core_lines())
    _insert_formal_export_file(artifact_id=artifact_id)
    next((tmp_path / "export-files").rglob("*.pdf")).unlink()

    with get_engine().begin() as connection:
        source_version = compute_report_generation_source_version(
            connection,
            company_id="company_demo",
            period_from="2026-01-01",
            period_to="2026-01-31",
        )
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version=source_version,
                artifact_id=artifact_id,
            ),
        )

    assert result.status == "FAIL"
    assert result.reason_code == "export_file_inaccessible"


def test_report_checker_fails_when_classification_version_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_checker_fails_when_classification_version_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    artifact_id = "report_all_202601_v1_demo"
    _insert_artifact(artifact_id=artifact_id, snapshot=_snapshot_with_core_lines())
    _insert_formal_export_file(artifact_id=artifact_id)

    with get_engine().begin() as connection:
        connection.execute(classifications.delete())
        source_version = compute_report_generation_source_version(
            connection,
            company_id="company_demo",
            period_from="2026-01-01",
            period_to="2026-01-31",
        )
        result = evaluate_report_generation_checker(
            connection,
            ReportGenerationCheckInput(
                company_id="company_demo",
                report_type="all",
                period_from="2026-01-01",
                period_to="2026-01-31",
                expected_source_version=source_version,
                artifact_id=artifact_id,
            ),
        )

    assert source_version == "clsfp:missing"
    assert result.status == "FAIL"
    assert result.reason_code == "classification_version_missing"


def _seed_company_and_classifications() -> None:
    with get_engine().begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
                enterprise_type="petite",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_revenue_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 1, 15, tzinfo=UTC),
                    "amount_minor": 150_000,
                    "currency": "EUR",
                },
                {
                    "id": "txn_expense_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 1, 18, tzinfo=UTC),
                    "amount_minor": -45_000,
                    "currency": "EUR",
                },
            ],
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification_revenue_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_revenue_1",
                    "pcg_code": "706",
                    "classification_status": "auto_classified",
                    "version_no": 1,
                    "status": "auto_classified",
                    "updated_at": datetime(2026, 1, 20, 9, 0, tzinfo=UTC),
                },
                {
                    "id": "classification_expense_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_expense_1",
                    "pcg_code": "606",
                    "classification_status": "auto_classified",
                    "version_no": 1,
                    "status": "auto_classified",
                    "updated_at": datetime(2026, 1, 20, 9, 5, tzinfo=UTC),
                },
            ],
        )


def _snapshot_with_core_lines() -> dict[str, object]:
    return {
        "reports": {
            "pnl": {
                "revenue_minor": 150_000,
                "expense_minor": 45_000,
                "net_income_minor": 105_000,
            }
        }
    }


def _insert_artifact(*, artifact_id: str, snapshot: dict[str, object]) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            report_artifacts.insert().values(
                id=artifact_id,
                company_id="company_demo",
                report_type="all",
                period_key="2026-01",
                period_from="2026-01-01",
                period_to="2026-01-31",
                template_used="abrege",
                report_family="operating",
                strict_mode=False,
                source_mode="classifications_transactions",
                source_version="legacy-artifact-version",
                verification_status="PASS",
                snapshot_json=snapshot,
                warnings_json=[],
                errors_json=[],
                trace_refs_json=[],
                export_metadata_json=[
                    {
                        "export_id": "legacy_pdf",
                        "export_format": "pdf",
                        "file_name": "legacy.pdf",
                        "mime_type": "application/pdf",
                        "storage_key": "legacy/not/formal.pdf",
                        "download_url": "/legacy",
                    }
                ],
            )
        )


def _insert_formal_export_file(*, artifact_id: str) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            jobs.insert().values(
                id="job_export_checker_1",
                company_id="company_demo",
                job_type="export_prepare",
                source_channel="desktop",
                initiator_id="user_finance_1",
                business_ref_type="report_artifact",
                business_ref_id=artifact_id,
                task_state="succeeded",
                verification_status="PASS",
                dedupe_key=f"export:{artifact_id}",
                latest_message="export ready",
                max_attempts=1,
                retryable=False,
            )
        )
        artifact_row = (
            connection.execute(select(report_artifacts).where(report_artifacts.c.id == artifact_id))
            .mappings()
            .one()
        )
        storage_key = build_storage_key(
            company_id="company_demo",
            artifact_id=artifact_id,
            export_id="export_checker_pdf",
            file_name="all_2026-01_v1.pdf",
        )
        checksum, size_bytes = write_export_bytes(
            storage_key=storage_key,
            content=render_export_content(artifact_row=artifact_row, export_format="pdf"),
        )
        payload = build_export_payload(
            artifact_row=artifact_row,
            job_id="job_export_checker_1",
            export_format="pdf",
            checksum=checksum,
            size_bytes=size_bytes,
            generated_at=datetime(2026, 4, 17, 10, 0, tzinfo=UTC),
        )
        payload["storage_key"] = storage_key
        connection.execute(export_files.insert().values(**payload))
