from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from keeya_api.app import create_app
from keeya_api.infra.database import reset_engine_cache
from migrations.schema import (
    export_files,
    job_check_results,
    job_items,
    jobs,
    notifications,
    report_artifacts,
    report_files,
    report_snapshots,
    report_versions,
)
from tests.reportTest.test_export_prepare_runtime import (
    _configure_flat_storage_key,
    _configure_export_store_dir,
    _auth_headers,
    _extract_export_events,
    _print_export_file_paths,
    _seed_export_prepare_db,
)


@pytest.fixture()
def export_prepare_runtime_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> str:
    database_url = _seed_export_prepare_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    del request
    _configure_export_store_dir(monkeypatch)
    _configure_flat_storage_key(monkeypatch)
    reset_engine_cache()
    return database_url


@pytest.fixture(autouse=True)
def _print_worker_export_paths_after_test(
    export_prepare_runtime_env: str,
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    """测试结束后打印 worker 导出路径（若本次有导出产物）。"""

    yield
    _print_export_file_paths(
        database_url=export_prepare_runtime_env,
        label=f"worker::{request.node.name}",
    )


def _post_prepare(client: TestClient, export_format: str = "pdf") -> dict[str, Any]:
    response = client.post(
        "/api/reports/report_all_202601_v1_demo/export/prepare",
        headers=_auth_headers(),
        json={"export_format": export_format},
    )
    assert response.status_code == 200
    return dict(response.json())


def _job_row(database_url: str, job_id: str) -> dict[str, object]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    engine.dispose()
    return dict(row)


def _notification_rows(database_url: str, job_id: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(notifications)
                .where(notifications.c.job_id == job_id)
                .order_by(notifications.c.message_version)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def test_worker_consumes_queued_job_persists_export_and_notifies_completed(
    export_prepare_runtime_env: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_consumes_queued_job_persists_export_and_notifies_completed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    accepted = _post_prepare(client)
    duplicate = _post_prepare(client)

    assert accepted["task_state"] == "queued"
    assert accepted["verification_status"] == "pending"
    assert accepted["export_file"] is None
    assert duplicate["job_id"] == accepted["job_id"]
    assert duplicate["idempotent_reused"] is True

    result = process_queued_export_prepare_job(str(accepted["job_id"]))
    second_result = process_queued_export_prepare_job(str(accepted["job_id"]))

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "PASS"
    assert second_result is None

    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == accepted["job_id"]))
            .mappings()
            .one()
        )
        item_rows = (
            connection.execute(
                select(job_items)
                .where(job_items.c.job_id == accepted["job_id"])
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
        export_row = connection.execute(select(export_files)).mappings().one()
        check_row = connection.execute(select(job_check_results)).mappings().one()
        job_count = connection.execute(select(func.count()).select_from(jobs)).scalar_one()
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()

    assert job_count == 1
    assert export_count == 1
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"
    assert job_row["current_job_item_id"] == item_rows[-1]["id"]
    assert [item["item_key"] for item in item_rows] == [
        "prepare_input",
        "render_file",
        "run_checker",
        "persist_result",
        "publish_notification",
    ]
    assert {item["task_state"] for item in item_rows} == {"succeeded"}
    assert export_row["job_id"] == accepted["job_id"]
    assert export_row["size_bytes"] > 0
    assert check_row["checker_name"] == "export_checker"
    assert check_row["status"] == "PASS"

    terminal_notifications = _notification_rows(export_prepare_runtime_env, str(accepted["job_id"]))
    assert [row["event_type"] for row in terminal_notifications] == ["completed"]
    assert terminal_notifications[0]["deeplink_url"] == export_row["download_url"]

    fast_path = _post_prepare(client)
    assert fast_path["task_state"] == "succeeded"
    assert fast_path["export_file"]["export_id"] == export_row["id"]
    assert fast_path["idempotent_reused"] is True

    events = _extract_export_events(caplog)
    assert "verification.completed" in [event["event_type"] for event in events]
    assert "business.result_persisted" in [event["event_type"] for event in events]
    state_change_events = [
        event["next_task_state"]
        for event in events
        if event["event_type"] == "task.state_changed"
    ]
    assert state_change_events[-1] == "succeeded"


def test_worker_backfills_report_files_materialization_after_success(
    export_prepare_runtime_env: str,
) -> None:
    """worker 导出成功后应回填 `report_files.file_hash/file_size`。"""

    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    client = TestClient(create_app())
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        # 这里补一条最小 12.9 追溯链，模拟“定稿已落 trace 表，导出待补实体 hash/size”。
        connection.execute(
            report_snapshots.insert().values(
                snapshot_id="snapshot_demo_trace",
                company_id="company_demo",
                period_start="2026-01-01",
                period_end="2026-01-31",
                report_family="operating",
                input_digest="ledger_account_balances:2026-01",
                tx_count=2,
            )
        )
        connection.execute(
            report_versions.insert().values(
                id="rv_demo_trace",
                artifact_id="report_all_202601_v1_demo",
                version_no=1,
                snapshot_id="snapshot_demo_trace",
                rule_version="fr_pcg_2026_v1",
                engine_version="report_engine_v2",
                status="finalized",
                created_by="user_finance_1",
            )
        )
        connection.execute(
            report_files.insert(),
            [
                {
                    "version_id": "rv_demo_trace",
                    "file_type": "json",
                    "file_path": "artifacts/reports/report_all_202601_v1_demo/all_2026-01_v1.json",
                    "file_hash": "json_hash_demo",
                    "file_size": 128,
                },
                {
                    "version_id": "rv_demo_trace",
                    "file_type": "pdf",
                    "file_path": "artifacts/reports/report_all_202601_v1_demo/all_2026-01_v1.pdf",
                    "file_hash": None,
                    "file_size": None,
                },
                {
                    "version_id": "rv_demo_trace",
                    "file_type": "excel",
                    "file_path": "artifacts/reports/report_all_202601_v1_demo/all_2026-01_v1.xlsx",
                    "file_hash": None,
                    "file_size": None,
                },
            ],
        )

    accepted_pdf = _post_prepare(client, "pdf")
    pdf_result = process_queued_export_prepare_job(str(accepted_pdf["job_id"]))
    assert pdf_result is not None
    assert pdf_result["task_state"] == "succeeded"

    accepted_xlsx = _post_prepare(client, "xlsx")
    xlsx_result = process_queued_export_prepare_job(str(accepted_xlsx["job_id"]))
    assert xlsx_result is not None
    assert xlsx_result["task_state"] == "succeeded"

    with engine.begin() as connection:
        file_rows = (
            connection.execute(
                select(report_files).where(report_files.c.version_id == "rv_demo_trace")
            )
            .mappings()
            .all()
        )
    engine.dispose()
    file_map = {str(row["file_type"]): row for row in file_rows}
    # 两次成功 prepare 后，pdf/excel 都应具备可校验的 hash/size。
    assert file_map["pdf"]["file_hash"]
    assert int(file_map["pdf"]["file_size"]) > 0
    assert file_map["excel"]["file_hash"]
    assert int(file_map["excel"]["file_size"]) > 0


def test_export_prepare_dedupe_key_round_trips_required_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_export_prepare_dedupe_key_round_trips_required_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.application.export_prepare import (
        build_export_prepare_dedupe_key,
        parse_export_prepare_dedupe_key,
    )

    dedupe_key = build_export_prepare_dedupe_key(
        company_id="company_demo",
        artifact_id="report_all_202601_v1_demo",
        export_format="pdf",
        source_version="ledger_account_balances:2026-01",
    )
    parsed = parse_export_prepare_dedupe_key(dedupe_key)

    assert "company_demo" in dedupe_key
    assert "export_prepare" in dedupe_key
    assert parsed.company_id == "company_demo"
    assert parsed.artifact_id == "report_all_202601_v1_demo"
    assert parsed.export_format == "pdf"
    assert parsed.source_version == "ledger_account_balances:2026-01"


def test_worker_checker_fail_records_check_result_without_formal_export(
    export_prepare_runtime_env: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_checker_fail_records_check_result_without_formal_export
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    client = TestClient(create_app())
    accepted = _post_prepare(client)

    result = process_queued_export_prepare_job(
        str(accepted["job_id"]),
        render_export_content=lambda _artifact_row, _export_format: b"",
    )

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert result["reason_code"] == "export_file_empty"

    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        check_row = connection.execute(select(job_check_results)).mappings().one()
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()

    assert job_row["task_state"] == "failed"
    assert job_row["failure_reason"] == "export_file_empty"
    assert check_row["status"] == "FAIL"
    assert export_count == 0
    terminal_notifications = _notification_rows(export_prepare_runtime_env, str(accepted["job_id"]))
    assert [row["event_type"] for row in terminal_notifications] == ["failed"]
    assert terminal_notifications[0]["deeplink_url"] == (
        "/reports/report_all_202601_v1_demo/export"
    )


def test_worker_timeout_fails_without_checker_result_or_formal_export(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_timeout_fails_without_checker_result_or_formal_export
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    start = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    after_timeout = start + timedelta(seconds=21)
    call_count = 0

    def fake_now() -> datetime:
        nonlocal call_count
        call_count += 1
        if call_count <= 6:
            return start
        return after_timeout

    monkeypatch.setattr(runtime, "_utc_now", fake_now)
    caplog.set_level(logging.INFO)

    result = runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert str(result["reason_code"]).startswith("export_prepare_timeout:")

    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        check_count = connection.execute(
            select(func.count()).select_from(job_check_results)
        ).scalar_one()
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()

    assert job_row["task_state"] == "failed"
    assert str(job_row["timeout_reason"]).startswith("export_prepare_timeout:")
    assert check_count == 0
    assert export_count == 0
    assert [
        row["event_type"]
        for row in _notification_rows(
            export_prepare_runtime_env,
            str(accepted["job_id"]),
        )
    ] == ["failed"]
    assert "business.result_persisted" not in [
        event["event_type"] for event in _extract_export_events(caplog)
    ]


def test_worker_timeout_after_persist_insert_cleans_formal_export(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_timeout_after_persist_insert_cleans_formal_export
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    original_raise_if_timed_out = runtime._raise_if_timed_out
    persist_result_checks = 0

    def timeout_after_persist_insert(item_key: str, deadline_at: datetime) -> None:
        nonlocal persist_result_checks
        if item_key == "persist_result":
            persist_result_checks += 1
            # 第二次 persist_result 超时检查发生在 export_files 已提交后、
            # worker 尚未把正式结果交给外层成功路径前，用来覆盖半提交清理边界。
            if persist_result_checks == 2:
                raise runtime._ExportPrepareTimeout(
                    item_key=item_key,
                    observed_at=deadline_at + timedelta(seconds=1),
                )
        original_raise_if_timed_out(item_key, deadline_at)

    monkeypatch.setattr(runtime, "_raise_if_timed_out", timeout_after_persist_insert)

    result = runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_prepare_timeout:persist_result"
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
        check_rows = connection.execute(select(job_check_results)).mappings().all()
    engine.dispose()
    assert export_count == 0
    assert [row["checker_name"] for row in check_rows] == ["export_checker"]
    assert [row["status"] for row in check_rows] == ["PASS"]
    job_row = _job_row(export_prepare_runtime_env, str(accepted["job_id"]))
    assert job_row["timeout_reason"] == "export_prepare_timeout:persist_result"

    retry_payload = _post_prepare(client)
    assert retry_payload["job_id"] == accepted["job_id"]
    assert retry_payload["task_state"] == "queued"
    assert retry_payload["export_file"] is None
    assert retry_payload["retry_attempted"] is True


def test_worker_runtime_error_after_persist_insert_cleans_formal_export(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_runtime_error_after_persist_insert_cleans_formal_export
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    original_mark_item_succeeded = runtime._mark_item_succeeded

    def fail_after_persist_insert(job_id: str, item_key: str) -> None:
        if item_key == "persist_result":
            # persist_result item 更新失败时 export_files 已经提交，
            # worker 必须删除本 job 派生的正式记录，避免失败 job 被下次 prepare 误判为可下载。
            raise RuntimeError("persist item update unavailable")
        original_mark_item_succeeded(job_id, item_key)

    monkeypatch.setattr(runtime, "_mark_item_succeeded", fail_after_persist_insert)

    with pytest.raises(RuntimeError):
        runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
        check_rows = connection.execute(select(job_check_results)).mappings().all()
    engine.dispose()
    assert export_count == 0
    assert [row["checker_name"] for row in check_rows] == ["export_checker"]
    assert [row["status"] for row in check_rows] == ["PASS"]
    job_row = _job_row(export_prepare_runtime_env, str(accepted["job_id"]))
    assert job_row["task_state"] == "failed"
    assert job_row["failure_reason"] == "export_prepare_runtime_failed"

    retry_payload = _post_prepare(client)
    assert retry_payload["job_id"] == accepted["job_id"]
    assert retry_payload["task_state"] == "queued"
    assert retry_payload["export_file"] is None
    assert retry_payload["retry_attempted"] is True


def test_worker_conflict_checker_fail_timeout_logs_latest_checker_result(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_conflict_checker_fail_timeout_logs_latest_checker_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.infra.export_store import (
        PDF_EXPORT_MIME,
        build_download_url,
        build_export_file_name,
        build_export_id,
        build_storage_key,
    )
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    generated_at = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        artifact_row = (
            connection.execute(
                select(report_artifacts).where(
                    report_artifacts.c.id == "report_all_202601_v1_demo"
                )
            )
            .mappings()
            .one()
        )
        export_id = build_export_id(
            company_id="company_demo",
            artifact_id="report_all_202601_v1_demo",
            export_format="pdf",
            source_version="ledger_account_balances:2026-01",
        )
        file_name = build_export_file_name(artifact_row=artifact_row, export_format="pdf")
        storage_key = build_storage_key(
            company_id="company_demo",
            artifact_id="report_all_202601_v1_demo",
            export_id=export_id,
            file_name=file_name,
        )
        # 这里故意制造同幂等键的损坏正式行。worker 新渲染文件会先
        # 通过 checker，随后 insert 命中唯一冲突并改为校验既有正式行，从而得到 FAIL。
        connection.execute(
            export_files.insert().values(
                id=export_id,
                company_id="company_demo",
                job_id=accepted["job_id"],
                artifact_id="report_all_202601_v1_demo",
                job_type="export_prepare",
                export_format="pdf",
                source_version="ledger_account_balances:2026-01",
                file_name=file_name,
                mime_type=PDF_EXPORT_MIME,
                storage_key=storage_key,
                download_url=build_download_url(
                    artifact_id="report_all_202601_v1_demo",
                    export_id=export_id,
                ),
                checksum="0" * 64,
                size_bytes=1,
                verification_status="PASS",
                generated_at=generated_at,
                created_at=generated_at,
                updated_at=generated_at,
            )
        )
    engine.dispose()

    original_raise_if_timed_out = runtime._raise_if_timed_out

    def timeout_on_publish_notification(item_key: str, deadline_at: datetime) -> None:
        if item_key == "publish_notification":
            raise runtime._ExportPrepareTimeout(
                item_key=item_key,
                observed_at=deadline_at + timedelta(seconds=1),
            )
        original_raise_if_timed_out(item_key, deadline_at)

    monkeypatch.setattr(runtime, "_raise_if_timed_out", timeout_on_publish_notification)
    caplog.set_level(logging.INFO)

    result = runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_prepare_timeout:publish_notification"
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        check_rows = (
            connection.execute(select(job_check_results).order_by(job_check_results.c.checked_at))
            .mappings()
            .all()
        )
    engine.dispose()
    assert [row["status"] for row in check_rows] == ["PASS", "FAIL"]
    assert check_rows[-1]["reason_code"] == "export_file_size_mismatch"

    verification_events = [
        event
        for event in _extract_export_events(caplog)
        if event["event_type"] == "verification.completed"
    ]
    assert verification_events[-1]["verification_status"] == "FAIL"
    assert verification_events[-1]["reason_codes"] == ["export_file_size_mismatch"]


def test_worker_publish_notification_timeout_marks_success_path_failed(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_publish_notification_timeout_marks_success_path_failed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    start = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    after_timeout = start + timedelta(seconds=21)
    call_count = 0

    def fake_now() -> datetime:
        nonlocal call_count
        call_count += 1
        if call_count <= 18:
            return start
        return after_timeout

    monkeypatch.setattr(runtime, "_utc_now", fake_now)
    caplog.set_level(logging.INFO)

    result = runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_prepare_timeout:publish_notification"
    job_row = _job_row(export_prepare_runtime_env, str(accepted["job_id"]))
    assert job_row["timeout_reason"] == "export_prepare_timeout:publish_notification"
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()
    assert export_count == 0
    assert [
        row["event_type"]
        for row in _notification_rows(
            export_prepare_runtime_env,
            str(accepted["job_id"]),
        )
    ] == ["failed"]
    retry_payload = _post_prepare(client)
    assert retry_payload["job_id"] == accepted["job_id"]
    assert retry_payload["task_state"] == "queued"
    assert retry_payload["export_file"] is None
    assert retry_payload["retry_attempted"] is True
    assert "verification.completed" in [
        event["event_type"] for event in _extract_export_events(caplog)
    ]
    assert "business.result_persisted" not in [
        event["event_type"] for event in _extract_export_events(caplog)
    ]


def test_worker_publish_notification_timeout_overrides_checker_fail(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_publish_notification_timeout_overrides_checker_fail
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    start = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    after_timeout = start + timedelta(seconds=21)
    call_count = 0

    def fake_now() -> datetime:
        nonlocal call_count
        call_count += 1
        if call_count <= 15:
            return start
        return after_timeout

    monkeypatch.setattr(runtime, "_utc_now", fake_now)

    result = runtime.process_queued_export_prepare_job(
        str(accepted["job_id"]),
        render_export_content=lambda _artifact_row, _export_format: b"",
    )

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_prepare_timeout:publish_notification"
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        check_count = connection.execute(
            select(func.count()).select_from(job_check_results)
        ).scalar_one()
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()
    assert check_count == 1
    assert export_count == 0
    job_row = _job_row(export_prepare_runtime_env, str(accepted["job_id"]))
    assert job_row["failure_reason"] == "export_prepare_timeout:publish_notification"
    assert job_row["timeout_reason"] == "export_prepare_timeout:publish_notification"


def test_worker_publish_notification_timeout_during_success_cleans_export(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_publish_notification_timeout_during_success_cleans_export
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    start = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    after_timeout = start + timedelta(seconds=21)
    call_count = 0

    def fake_now() -> datetime:
        nonlocal call_count
        call_count += 1
        if call_count <= 20:
            return start
        return after_timeout

    monkeypatch.setattr(runtime, "_utc_now", fake_now)

    result = runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_prepare_timeout:publish_notification"
    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()
    assert export_count == 0
    retry_payload = _post_prepare(client)
    assert retry_payload["job_id"] == accepted["job_id"]
    assert retry_payload["task_state"] == "queued"
    assert retry_payload["export_file"] is None


def test_worker_publish_notification_timeout_during_checker_fail_becomes_timeout(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_publish_notification_timeout_during_checker_fail_becomes_timeout
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    start = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    after_timeout = start + timedelta(seconds=21)
    call_count = 0

    def fake_now() -> datetime:
        nonlocal call_count
        call_count += 1
        if call_count <= 17:
            return start
        return after_timeout

    monkeypatch.setattr(runtime, "_utc_now", fake_now)

    result = runtime.process_queued_export_prepare_job(
        str(accepted["job_id"]),
        render_export_content=lambda _artifact_row, _export_format: b"",
    )

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["reason_code"] == "export_prepare_timeout:publish_notification"
    job_row = _job_row(export_prepare_runtime_env, str(accepted["job_id"]))
    assert job_row["timeout_reason"] == "export_prepare_timeout:publish_notification"


def test_worker_notification_runtime_error_after_persist_cleans_formal_export(
    export_prepare_runtime_env: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_notification_runtime_error_after_persist_cleans_formal_export
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import export_prepare as runtime

    client = TestClient(create_app())
    accepted = _post_prepare(client)
    original_insert_notification = runtime._insert_notification
    call_count = 0

    def flaky_insert_notification(*args: object, **kwargs: object) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("notification unavailable")
        original_insert_notification(*args, **kwargs)

    monkeypatch.setattr(runtime, "_insert_notification", flaky_insert_notification)
    caplog.set_level(logging.INFO)

    with pytest.raises(RuntimeError):
        runtime.process_queued_export_prepare_job(str(accepted["job_id"]))

    engine = create_engine(export_prepare_runtime_env)
    with engine.begin() as connection:
        export_count = connection.execute(
            select(func.count()).select_from(export_files)
        ).scalar_one()
    engine.dispose()
    assert export_count == 0
    job_row = _job_row(export_prepare_runtime_env, str(accepted["job_id"]))
    assert job_row["task_state"] == "failed"
    assert job_row["failure_reason"] == "export_prepare_runtime_failed"
    event_types = [event["event_type"] for event in _extract_export_events(caplog)]
    assert "verification.completed" in event_types
    assert "business.result_persisted" not in event_types
