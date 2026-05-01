from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, func, select

from keeya_api.application.report_generation_task import (
    REPORT_GENERATION_BUSINESS_REF_TYPE,
    REPORT_GENERATION_JOB_TYPE,
    REPORT_GENERATION_OPERATION,
    build_report_generation_task_envelope,
    create_report_generation_submission,
    extract_report_generation_reason_codes,
    report_generation_request_from_job,
    resolve_report_generation_verification_status,
)
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.export_store import (
    build_export_payload,
    build_storage_key,
    render_export_content,
    write_export_bytes,
)
from keeya_api.infra.report_task_store import get_report_generation_task_job
from keeya_api.infra.telemetry import build_report_generation_telemetry_events
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ReportArtifactContract,
    ReportGenerateRequestContract,
    ReportGenerateResponseContract,
    ReportIssueContract,
)
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    SourceChannel,
    VerificationStatus,
)
from migrations.schema import (
    bank_accounts,
    classifications,
    companies,
    export_files,
    job_check_results,
    job_items,
    jobs,
    metadata,
    report_artifacts,
    transactions,
)


@pytest.fixture(autouse=True)
def report_generation_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = f"sqlite:///{tmp_path / 'report_generation_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    export_root = tmp_path / "export-files"
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(export_root))
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    _seed_company_and_classifications()
    yield
    reset_engine_cache()


def _verifier_pass_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={
            "verdict": "PASS",
            "reason_codes": ["verifier_passed"],
            "provider_error_code": None,
            "degraded": False,
            "human_review_required": False,
        },
    )


def test_build_report_generation_task_envelope_uses_canonical_business_ref() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_report_generation_task_envelope_uses_canonical_business_ref
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    request = _report_request()

    envelope = build_report_generation_task_envelope(
        company_id="company_demo",
        request_source="page_action",
        request=request,
        job_id="job_report_generation_1",
        created_at="2026-04-16T10:00:00Z",
        occurred_at="2026-04-16T10:00:00Z",
    )

    assert envelope.job_id == "job_report_generation_1"
    assert envelope.job_type == REPORT_GENERATION_JOB_TYPE
    assert envelope.business_ref_type == REPORT_GENERATION_BUSINESS_REF_TYPE
    assert envelope.business_ref_id == "company_demo:2026-01-01:2026-01-31:all:operating:pdf"
    assert envelope.operation == REPORT_GENERATION_OPERATION
    assert envelope.to_metadata()["request_source"] == "page_action"


def test_create_report_generation_submission_writes_jobs_and_dedupes_items() -> None:
    """
    测试说明：
    测试场景标识：
    test_create_report_generation_submission_writes_jobs_and_dedupes_items
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    request = _report_request()

    first = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=request,
    )
    second = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=request,
    )

    with get_engine().begin() as connection:
        job_count = connection.execute(select(func.count()).select_from(jobs)).scalar_one()
        item_rows = (
            connection.execute(
                select(job_items.c.item_key, job_items.c.seq_no, job_items.c.task_state)
                .where(job_items.c.job_id == first.job_id)
                .order_by(job_items.c.seq_no.asc())
            )
            .mappings()
            .all()
        )

    assert first.is_new is True
    assert second.is_new is False
    assert second.job_id == first.job_id
    assert job_count == 1
    assert [(row["item_key"], row["seq_no"], row["task_state"]) for row in item_rows] == [
        ("prepare_input", 1, "queued"),
        ("generate_report", 2, "pending"),
        ("run_checker", 3, "pending"),
        ("persist_result", 4, "pending"),
        ("publish_notification", 5, "pending"),
    ]


def test_report_generation_submission_preserves_non_default_request_semantics() -> None:
    # 异步任务必须重放用户提交的完整报表语义。strict/template
    # 会改变既有 reporting core 的行为，不能在 jobs 持久化后退回 contract 默认值。
    """
    测试说明：
    测试场景标识：
    test_report_generation_submission_preserves_non_default_request_semantics
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    request = ReportGenerateRequestContract(
        report_type="cash_flow",
        export_format="xlsx",
        requested_template="base",
        report_family="statutory",
        strict_mode=True,
        period_from="2026-01-01",
        period_to="2026-01-31",
    )

    submission = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=request,
    )

    restored_request = report_generation_request_from_job(
        get_report_generation_task_job(submission.job_id)
    )
    assert restored_request == request


def test_report_generation_business_ref_stays_within_schema_limit_for_long_company_id() -> None:
    # jobs.business_ref_id 在 schema 中只有 64 字符。该测试用接近生产上限的
    # company_id 守住短引用策略，防止把完整请求长串重新写回 business_ref_id。
    """
    测试说明：
    测试场景标识：
    test_report_generation_business_ref_stays_within_schema_limit_for_long_company_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    company_id = "company_" + ("x" * 50)
    _seed_company_and_classifications(company_id=company_id, bank_account_id="bank_long_1")

    submission = create_report_generation_submission(
        company_id=company_id,
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=_report_request(),
    )

    job = get_report_generation_task_job(submission.job_id)
    assert len(job.business_ref_id) <= 64
    assert job.business_ref_id.startswith("report_generation:")


def test_process_queued_report_generation_job_runs_checker_and_records_telemetry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_queued_report_generation_job_runs_checker_and_records_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import report_generation as runtime

    request = _report_request()
    submission = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=request,
    )
    artifact_id = "report_all_202601_v1_demo"
    _insert_report_artifact(artifact_id=artifact_id)
    _insert_formal_export_file(artifact_id=artifact_id, export_job_id=submission.job_id)

    with patch.object(
        runtime,
        "generate_report_artifact",
        return_value=ReportGenerateResponseContract(
            status="generated",
            artifacts=[
                ReportArtifactContract(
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
                    snapshot_json=_non_empty_snapshot(),
                )
            ],
        ),
    ):
        with caplog.at_level(logging.INFO, logger=runtime.logger.name):
            result = runtime.process_queued_report_generation_job(submission.job_id)

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )
        check_row = (
            connection.execute(
                select(job_check_results).where(job_check_results.c.job_id == submission.job_id)
            )
            .mappings()
            .one()
        )
        item_states = [
            row["task_state"]
            for row in connection.execute(
                select(job_items.c.task_state)
                .where(job_items.c.job_id == submission.job_id)
                .order_by(job_items.c.seq_no.asc())
            )
            .mappings()
            .all()
        ]

    telemetry_events = _extract_runtime_events(caplog)
    assert result == {
        "job_id": submission.job_id,
        "task_state": "succeeded",
        "verification_status": "PASS",
        "reason_code": None,
        "summary": "report_generation_checker PASS",
    }
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"
    assert check_row["status"] == "PASS"
    assert check_row["details_json"]["artifact_id"] == artifact_id
    assert item_states == ["succeeded", "succeeded", "succeeded", "succeeded", "succeeded"]
    assert [event["event_type"] for event in telemetry_events] == [
        "task.created",
        "task.state_changed",
        "verification.completed",
        "task.state_changed",
    ]
    assert {event["job_id"] for event in telemetry_events} == {submission.job_id}


def test_process_queued_report_generation_job_prepares_exports_before_checker() -> None:
    """真实 worker 跑通 all 报表、正式 artifact 和导出文件，再进入 checker。"""

    from keeya_worker.runtime import report_generation as runtime

    submission = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=_report_request(),
    )

    result = runtime.process_queued_report_generation_job(submission.job_id)

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "PASS"
    with get_engine().begin() as connection:
        artifact_rows = connection.execute(select(report_artifacts)).mappings().all()
        export_rows = connection.execute(select(export_files)).mappings().all()
        check_row = (
            connection.execute(
                select(job_check_results).where(
                    job_check_results.c.job_id == submission.job_id,
                )
            )
            .mappings()
            .one()
        )
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )

    assert {row["report_type"] for row in artifact_rows} == {"pnl", "bilan", "cash_flow"}
    assert len(export_rows) == 3
    assert {row["artifact_id"] for row in export_rows} == {row["id"] for row in artifact_rows}
    assert check_row["status"] == "PASS"
    assert str(check_row["details_json"]["artifact_id"]).startswith("report_pnl_")
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"


def test_process_queued_report_generation_job_checker_fail_keeps_task_succeeded() -> None:
    """
    测试说明：
    测试场景标识：
    test_process_queued_report_generation_job_checker_fail_keeps_task_succeeded
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import report_generation as runtime

    request = _report_request()
    submission = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=request,
    )
    artifact_id = "report_all_202601_v1_demo"
    _insert_report_artifact(artifact_id=artifact_id)

    with patch.object(
        runtime,
        "generate_report_artifact",
        return_value=ReportGenerateResponseContract(
            status="generated",
            artifacts=[
                ReportArtifactContract(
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
                    snapshot_json=_non_empty_snapshot(),
                )
            ],
        ),
    ):
        result = runtime.process_queued_report_generation_job(submission.job_id)

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )
        check_row = (
            connection.execute(
                select(job_check_results).where(job_check_results.c.job_id == submission.job_id)
            )
            .mappings()
            .one()
        )

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "FAIL"
    assert result["reason_code"] == "export_file_missing"
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "FAIL"
    assert check_row["status"] == "FAIL"


def test_process_queued_report_generation_job_timeout_fails_without_checker(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_process_queued_report_generation_job_timeout_fails_without_checker
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import report_generation as runtime

    request = _report_request()
    submission = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=request,
    )
    start = datetime(2026, 4, 17, 10, 0, 0, tzinfo=UTC)
    after_timeout = start + timedelta(seconds=121)

    with patch.object(
        runtime,
        "_utc_now",
        side_effect=[start, start, start, start, start, start, start, after_timeout]
        + [after_timeout] * 8,
    ):
        with caplog.at_level(logging.INFO, logger=runtime.logger.name):
            result = runtime.process_queued_report_generation_job(
                submission.job_id,
                generate=lambda _auth_context, _request: ReportGenerateResponseContract(
                    status="generated",
                    artifacts=[],
                ),
            )

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )
        check_count = connection.execute(
            select(func.count())
            .select_from(job_check_results)
            .where(job_check_results.c.job_id == submission.job_id)
        ).scalar_one()

    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert job_row["task_state"] == "failed"
    assert job_row["timeout_reason"] == "report_generation_timeout:generate_report"
    assert check_count == 0
    assert "verification.completed" not in [
        event["event_type"] for event in _extract_runtime_events(caplog)
    ]


def test_incomplete_report_job_items_fail_without_worker_execution() -> None:
    """
    测试说明：
    测试场景标识：
    test_incomplete_report_job_items_fail_without_worker_execution
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime import report_generation as runtime

    # job 与 job_items 理论上同事务创建；该测试模拟半初始化损坏，
    # 要求 worker 不猜测补齐任务图，也不调用报表生成，而是把 job 收敛成 failed
    # 并留下明确 failure_reason，守住恢复语义边界。
    submission = create_report_generation_submission(
        company_id="company_demo",
        initiator_id="user_finance_1",
        source_channel=SourceChannel.DESKTOP,
        request=_report_request(),
    )
    with get_engine().begin() as connection:
        connection.execute(
            job_items.delete().where(
                job_items.c.job_id == submission.job_id,
                job_items.c.item_key == "run_checker",
            )
        )

    result = runtime.process_queued_report_generation_job(submission.job_id)

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id))
            .mappings()
            .one()
        )
    assert result is None
    assert job_row["task_state"] == "failed"
    assert job_row["failure_reason"] == "report_job_items_incomplete"


def test_build_report_generation_telemetry_events_success_path_emits_required_events() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_report_generation_telemetry_events_success_path_emits_required_events
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_report_generation_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        job_id="job_report_generation_1",
        business_ref_type=REPORT_GENERATION_BUSINESS_REF_TYPE,
        business_ref_id="company_demo:2026-01-01:2026-01-31:all:operating:pdf",
        occurred_at="2026-04-16T10:00:00Z",
        task_state="succeeded",
        verification_status="WARN",
        tool_name="generate_report",
        result_ref_id="report_all_202601_v1_demo",
        reason_codes=("enterprise_profile_conflict",),
        request_source="page_action",
        operation=REPORT_GENERATION_OPERATION,
    )

    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    assert events[0]["job_type"] == REPORT_GENERATION_JOB_TYPE
    assert events[0]["request_source"] == "page_action"
    assert events[0]["operation"] == REPORT_GENERATION_OPERATION
    assert events[2]["reason_codes"] == ["enterprise_profile_conflict"]
    assert events[3]["result_ref_type"] == "report_artifact"
    assert events[3]["result_ref_id"] == "report_all_202601_v1_demo"
    assert events[4]["next_task_state"] == "succeeded"


def test_build_report_generation_telemetry_events_failed_path_skips_persisted_result() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_report_generation_telemetry_events_failed_path_skips_persisted_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_report_generation_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        job_id="job_report_generation_1",
        business_ref_type=REPORT_GENERATION_BUSINESS_REF_TYPE,
        business_ref_id="company_demo:2026-01-01:2026-01-31:all:operating:pdf",
        occurred_at="2026-04-16T10:00:00Z",
        task_state="failed",
        verification_status="pending",
        tool_name="generate_report",
        error_code="strict_source_not_ready",
        request_source="page_action",
        operation=REPORT_GENERATION_OPERATION,
    )

    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "task.state_changed",
    ]
    assert all(event["event_type"] != "business.result_persisted" for event in events)
    assert events[-1]["next_task_state"] == "failed"
    assert events[-1]["error_code"] == "strict_source_not_ready"


def test_report_generation_verification_status_follows_response_warnings() -> None:
    """
    测试说明：
    测试场景标识：
    test_report_generation_verification_status_follows_response_warnings
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    response = ReportGenerateResponseContract(
        status="generated",
        artifacts=[
            ReportArtifactContract(
                id="report_all_202601_v1_demo",
                company_id="company_demo",
                report_type="all",
                period_key="2026-01",
                period_from="2026-01-01",
                period_to="2026-01-31",
                template_used="abrege",
                report_family="operating",
                strict_mode=False,
                source_mode="ledger_account_balances",
                source_version="ledger_account_balances:2026-01",
                verification_status="WARN",
                snapshot_json={"reports": {}},
            )
        ],
        warnings=[
            ReportIssueContract(
                code="enterprise_profile_conflict",
                message="profile mismatch",
                severity="warning",
            )
        ],
    )

    assert resolve_report_generation_verification_status(response).value == "WARN"
    assert extract_report_generation_reason_codes(response) == ("enterprise_profile_conflict",)


def _seed_company_and_classifications(
    *,
    company_id: str = "company_demo",
    bank_account_id: str = "bank_demo_1",
) -> None:
    with get_engine().begin() as connection:
        id_suffix = "" if company_id == "company_demo" else f"_{bank_account_id}"
        revenue_transaction_id = f"txn_revenue_1{id_suffix}"
        expense_transaction_id = f"txn_expense_1{id_suffix}"
        connection.execute(companies.insert().values(id=company_id, name="Demo Company"))
        connection.execute(
            bank_accounts.insert().values(
                id=bank_account_id,
                company_id=company_id,
                display_name="BNP Main Account",
                enterprise_type="petite",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": revenue_transaction_id,
                    "company_id": company_id,
                    "bank_account_id": bank_account_id,
                    "booked_at": datetime(2026, 1, 15, tzinfo=UTC),
                    "amount_minor": 150_000,
                    "currency": "EUR",
                },
                {
                    "id": expense_transaction_id,
                    "company_id": company_id,
                    "bank_account_id": bank_account_id,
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
                    "id": f"classification_revenue_1{id_suffix}",
                    "company_id": company_id,
                    "transaction_id": revenue_transaction_id,
                    "pcg_code": "706",
                    "classification_status": "auto_classified",
                    "version_no": 1,
                    "status": "auto_classified",
                    "updated_at": datetime(2026, 1, 20, 9, 0, tzinfo=UTC),
                },
                {
                    "id": f"classification_expense_1{id_suffix}",
                    "company_id": company_id,
                    "transaction_id": expense_transaction_id,
                    "pcg_code": "606",
                    "classification_status": "auto_classified",
                    "version_no": 1,
                    "status": "auto_classified",
                    "updated_at": datetime(2026, 1, 20, 9, 5, tzinfo=UTC),
                },
            ],
        )


def _report_request() -> ReportGenerateRequestContract:
    return ReportGenerateRequestContract(
        report_type="all",
        report_family="operating",
        period_from="2026-01-01",
        period_to="2026-01-31",
    )


def _worker_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["reports.generate"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("worker:desktop:user_finance_1", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
    )


def _non_empty_snapshot() -> dict[str, object]:
    return {
        "reports": {
            "pnl": {
                "revenue_minor": 150_000,
                "expense_minor": 45_000,
                "net_income_minor": 105_000,
            }
        }
    }


def _insert_report_artifact(*, artifact_id: str, snapshot: dict[str, object] | None = None) -> None:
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
                snapshot_json=snapshot or _non_empty_snapshot(),
                warnings_json=[],
                errors_json=[],
                trace_refs_json=[],
                export_metadata_json=[],
            )
        )


def _insert_formal_export_file(*, artifact_id: str, export_job_id: str) -> None:
    with get_engine().begin() as connection:
        artifact_row = (
            connection.execute(select(report_artifacts).where(report_artifacts.c.id == artifact_id))
            .mappings()
            .one()
        )
        storage_key = build_storage_key(
            company_id="company_demo",
            artifact_id=artifact_id,
            export_id="export_runtime_pdf",
            file_name="all_2026-01_v1.pdf",
        )
        checksum, size_bytes = write_export_bytes(
            storage_key=storage_key,
            content=render_export_content(artifact_row=artifact_row, export_format="pdf"),
        )
        payload = build_export_payload(
            artifact_row=artifact_row,
            job_id=export_job_id,
            export_format="pdf",
            checksum=checksum,
            size_bytes=size_bytes,
            generated_at=datetime(2026, 4, 17, 10, 0, tzinfo=UTC),
        )
        payload["storage_key"] = storage_key
        connection.execute(export_files.insert().values(**payload))


def _extract_runtime_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "report_generation_async_telemetry %s" or not record.args:
            continue
        event = record.args[0] if isinstance(record.args, tuple) else record.args
        if isinstance(event, dict):
            events.append(event)
    return events
