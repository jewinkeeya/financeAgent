from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select

from keeya_api.application.benchmark_eval import (
    BenchmarkEvalRequestContract,
    get_benchmark_eval_task,
    submit_benchmark_eval,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import audit_logs, companies, job_items, jobs, metadata, notifications

PROMPT_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "prompts" / "ocr"
NON_OCR_PROMPT_FIXTURE_DIR = (
    Path(__file__).resolve().parents[1] / "fixtures" / "prompts" / "non_ocr_route_pack"
)


def _bootstrap_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'benchmark_eval_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
    engine.dispose()
    return database_url


def _build_auth_context(
    *,
    actor_id: str = "system_benchmark_runner",
    role: AppRole = AppRole.SYSTEM,
    channel: Channel = Channel.SYSTEM,
) -> AuthContext:
    return AuthContext(
        user_id=None,
        actor_id=actor_id,
        actor_type=ActorType.SYSTEM,
        company_id="company_demo",
        role=role,
        data_scope=DataScope.SYSTEM_SCOPE,
        allowed_actions=["benchmark.eval"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=channel,
        session_id=parse_session_identifier(
            f"local:{channel.value}:{actor_id}",
            channel,
        ),
        request_source=RequestSource.SCHEDULER,
        share_scope=None,
    )


def _copy_prompt_fixture_dir(destination: Path) -> Path:
    copied_dir = destination / "prompt-fixtures"
    shutil.copytree(PROMPT_FIXTURE_DIR, copied_dir)
    return copied_dir


def _copy_non_ocr_prompt_fixture_dir(destination: Path) -> Path:
    copied_dir = destination / "non-ocr-prompt-fixtures"
    shutil.copytree(NON_OCR_PROMPT_FIXTURE_DIR, copied_dir)
    return copied_dir


def test_submit_benchmark_eval_creates_queued_job_and_reuses_active_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_submit_benchmark_eval_creates_queued_job_and_reuses_active_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_BENCHMARK_OUTPUT_ROOT", str(tmp_path / "benchmark-output"))
    reset_engine_cache()

    auth_context = _build_auth_context()
    request = BenchmarkEvalRequestContract()

    first_response = submit_benchmark_eval(request, auth_context)
    second_response = submit_benchmark_eval(request, auth_context)
    summary = get_benchmark_eval_task(auth_context=auth_context, job_id=first_response.job_id)

    assert first_response.job_id == second_response.job_id
    assert first_response.task_state.value == "queued"
    assert first_response.verification_status.value == "pending"
    assert first_response.suites == ["analysis_sql_50", "ocr_offline", "ocr_prompt"]
    assert summary.message_version == 1
    assert summary.json_summary_path.endswith(
        f"/benchmark-output/{first_response.job_id}/benchmark_eval_summary.json"
    )
    assert summary.text_report_path.endswith(
        f"/benchmark-output/{first_response.job_id}/benchmark_eval_report.txt"
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_rows = connection.execute(select(jobs)).mappings().all()
        notification_rows = connection.execute(select(notifications)).mappings().all()
        audit_rows = connection.execute(select(audit_logs)).mappings().all()
        job_item_rows = connection.execute(select(job_items)).mappings().all()
    engine.dispose()

    assert len(job_rows) == 1
    assert job_rows[0]["job_type"] == "benchmark_eval"
    assert job_rows[0]["business_ref_id"] == "analysis_sql_50+ocr_offline+ocr_prompt"
    assert (
        job_rows[0]["dedupe_key"]
        == "benchmark_eval:analysis_sql_50+ocr_offline+ocr_prompt:active"
    )
    assert len(notification_rows) == 1
    assert notification_rows[0]["event_type"] == "accepted"
    assert len(audit_rows) == 1
    assert audit_rows[0]["action"] == "job.created"
    assert {row["item_key"] for row in job_item_rows} == {
        "prepare_input",
        "run_benchmarks",
        "persist_report",
        "publish_notification",
    }
    reset_engine_cache()


def test_benchmark_eval_worker_accepts_and_completes_non_ocr_prompt_suite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_benchmark_eval_worker_accepts_and_completes_non_ocr_prompt_suite
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_BENCHMARK_OUTPUT_ROOT", str(tmp_path / "benchmark-output"))
    reset_engine_cache()

    auth_context = _build_auth_context()
    response = submit_benchmark_eval(
        BenchmarkEvalRequestContract(suites=["non_ocr_prompt"]),
        auth_context,
    )

    with patch("keeya_worker.runtime.benchmark_eval.logger"):
        from keeya_worker.runtime.benchmark_eval import process_queued_benchmark_eval_job

        result = process_queued_benchmark_eval_job(response.job_id)

    assert response.suites == ["non_ocr_prompt"]
    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "PASS"
    assert result["reason_code"] is None

    summary_payload = json.loads(Path(result["json_summary_path"]).read_text(encoding="utf-8"))
    assert summary_payload["requested_suites"] == ["non_ocr_prompt"]
    assert summary_payload["failed_suites"] == []
    assert summary_payload["failed_samples"] == []
    assert summary_payload["suite_results"][0]["suite"] == "non_ocr_prompt"
    assert summary_payload["suite_results"][0]["total_samples"] == 27
    assert summary_payload["suite_results"][0]["failed_samples"] == 0

    text_report = Path(result["text_report_path"]).read_text(encoding="utf-8")
    assert "requested_suites=non_ocr_prompt" in text_report
    assert "suite_name=non_ocr_prompt exit_code=0 status=ok total_samples=27" in text_report
    reset_engine_cache()


def test_benchmark_eval_worker_completes_job_and_allows_rerun_after_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_benchmark_eval_worker_completes_job_and_allows_rerun_after_terminal
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_BENCHMARK_OUTPUT_ROOT", str(tmp_path / "benchmark-output"))
    reset_engine_cache()

    auth_context = _build_auth_context()
    response = submit_benchmark_eval(
        BenchmarkEvalRequestContract(suites=["ocr_prompt"]),
        auth_context,
    )

    with patch("keeya_worker.runtime.benchmark_eval.logger") as logger_mock:
        from keeya_worker.runtime.benchmark_eval import process_queued_benchmark_eval_job

        result = process_queued_benchmark_eval_job(response.job_id)

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "PASS"
    assert result["reason_code"] is None

    summary_payload = json.loads(Path(result["json_summary_path"]).read_text(encoding="utf-8"))
    assert summary_payload["suite"] == "benchmark_eval"
    assert summary_payload["task_state"] == "succeeded"
    assert summary_payload["verification_status"] == "PASS"
    assert summary_payload["requested_suites"] == ["ocr_prompt"]
    assert [suite["exit_code"] for suite in summary_payload["suite_results"]] == [0]
    assert Path(result["text_report_path"]).exists()

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        notification_rows = connection.execute(
            select(notifications).order_by(notifications.c.message_version)
        ).mappings().all()
        audit_rows = connection.execute(
            select(audit_logs).order_by(audit_logs.c.created_at)
        ).mappings().all()
    engine.dispose()

    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"
    assert job_row["dedupe_key"] == f"benchmark_eval:ocr_prompt:succeeded:{response.job_id}"
    assert [row["event_type"] for row in notification_rows] == ["accepted", "completed"]
    assert [row["action"] for row in audit_rows] == ["job.created", "job.succeeded"]

    telemetry_events = [
        call.args[1]
        for call in logger_mock.info.call_args_list
        if call.args and call.args[0] == "benchmark_telemetry %s"
    ]
    assert [event["event_type"] for event in telemetry_events] == [
        "task.created",
        "task.state_changed",
        "task.state_changed",
    ]
    assert telemetry_events[0]["job_type"] == "benchmark_eval"
    assert telemetry_events[1]["next_task_state"] == "running"
    assert telemetry_events[2]["next_task_state"] == "succeeded"
    assert telemetry_events[2]["job_type"] == "benchmark_eval"

    rerun_response = submit_benchmark_eval(
        BenchmarkEvalRequestContract(suites=["ocr_prompt"]),
        auth_context,
    )
    assert rerun_response.job_id != response.job_id
    reset_engine_cache()


def test_benchmark_eval_worker_aggregates_non_ocr_prompt_failed_samples(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_benchmark_eval_worker_aggregates_non_ocr_prompt_failed_samples
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    non_ocr_fixture_dir = _copy_non_ocr_prompt_fixture_dir(tmp_path)
    body_fixture_path = non_ocr_fixture_dir / "prompt_body_keywords.json"
    body_fixture = json.loads(body_fixture_path.read_text(encoding="utf-8"))
    expectations = body_fixture["expectations"]
    assert isinstance(expectations, list)
    failing_expectation = next(
        expectation
        for expectation in expectations
        if isinstance(expectation, dict) and expectation["prompt_id"] == "analysis.nl_query"
    )
    failing_expectation["expected_keywords"] = ["missing_non_ocr_guard_keyword"]
    body_fixture_path.write_text(
        json.dumps(body_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_BENCHMARK_OUTPUT_ROOT", str(tmp_path / "benchmark-output"))
    monkeypatch.setenv(
        "KEEYA_BENCHMARK_NON_OCR_PROMPT_FIXTURE_DIR",
        str(non_ocr_fixture_dir),
    )
    reset_engine_cache()

    auth_context = _build_auth_context()
    response = submit_benchmark_eval(
        BenchmarkEvalRequestContract(suites=["non_ocr_prompt"]),
        auth_context,
    )

    with patch("keeya_worker.runtime.benchmark_eval.logger"):
        from keeya_worker.runtime.benchmark_eval import process_queued_benchmark_eval_job

        result = process_queued_benchmark_eval_job(response.job_id)

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert result["reason_code"] == "regression_detected"

    summary_payload = json.loads(Path(result["json_summary_path"]).read_text(encoding="utf-8"))
    assert summary_payload["failed_suites"] == ["non_ocr_prompt"]
    assert summary_payload["reason_code"] == "regression_detected"
    assert summary_payload["suite_results"][0]["failed_samples"] == 1

    assert summary_payload["failed_samples"] == [
        {
            "case_kind": "prompt_body_keywords",
            "failed_suites": ["non_ocr_prompt"],
            "failure_reason": "missing prompt body keywords",
            "mismatches": ['prompt_body_keywords missing="missing_non_ocr_guard_keyword"'],
            "prompt_id": "analysis.nl_query",
            "reason_code": "regression_detected",
            "sample_id": "non_ocr_analysis_nl_query_prompt_body_keywords",
            "suite": "non_ocr_prompt",
        }
    ]

    text_report = Path(result["text_report_path"]).read_text(encoding="utf-8")
    assert "failed_suites=non_ocr_prompt" in text_report
    assert "reason_code=regression_detected" in text_report
    assert "sample_id=non_ocr_analysis_nl_query_prompt_body_keywords" in text_report
    assert "prompt_id=analysis.nl_query" in text_report
    assert "failed_suites=non_ocr_prompt" in text_report
    assert (
        'mismatches=prompt_body_keywords missing="missing_non_ocr_guard_keyword"'
        in text_report
    )
    reset_engine_cache()


def test_benchmark_eval_worker_marks_failed_on_prompt_regression_and_keeps_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_benchmark_eval_worker_marks_failed_on_prompt_regression_and_keeps_artifacts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    prompt_fixture_dir = _copy_prompt_fixture_dir(tmp_path)
    failing_fixture_path = prompt_fixture_dir / "parse_invoice_prompt_body_keywords.json"
    failing_fixture = json.loads(failing_fixture_path.read_text(encoding="utf-8"))
    failing_fixture["expected_keywords"] = ["missing_keyword"]
    failing_fixture_path.write_text(
        json.dumps(failing_fixture, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_BENCHMARK_OUTPUT_ROOT", str(tmp_path / "benchmark-output"))
    monkeypatch.setenv("KEEYA_BENCHMARK_OCR_PROMPT_FIXTURE_DIR", str(prompt_fixture_dir))
    reset_engine_cache()

    auth_context = _build_auth_context()
    response = submit_benchmark_eval(
        BenchmarkEvalRequestContract(suites=["ocr_prompt"]),
        auth_context,
    )

    with patch("keeya_worker.runtime.benchmark_eval.logger") as logger_mock:
        from keeya_worker.runtime.benchmark_eval import process_queued_benchmark_eval_job

        result = process_queued_benchmark_eval_job(response.job_id)

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert result["reason_code"] == "regression_detected"

    summary_payload = json.loads(Path(result["json_summary_path"]).read_text(encoding="utf-8"))
    assert summary_payload["task_state"] == "failed"
    assert summary_payload["verification_status"] == "FAIL"
    assert summary_payload["failed_suites"] == ["ocr_prompt"]
    assert summary_payload["suite_results"][0]["exit_code"] == 1
    assert Path(result["text_report_path"]).exists()

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        notification_rows = connection.execute(
            select(notifications).order_by(notifications.c.message_version)
        ).mappings().all()
    engine.dispose()

    assert job_row["task_state"] == "failed"
    assert job_row["verification_status"] == "FAIL"
    assert "regression_detected" in str(job_row["failure_reason"])
    assert [row["event_type"] for row in notification_rows] == ["accepted", "failed"]

    telemetry_events = [
        call.args[1]
        for call in logger_mock.info.call_args_list
        if call.args and call.args[0] == "benchmark_telemetry %s"
    ]
    assert telemetry_events[2]["next_task_state"] == "failed"
    assert telemetry_events[2]["reason_code"] == "regression_detected"
    assert telemetry_events[2]["failed_suites"] == ["ocr_prompt"]
    reset_engine_cache()
