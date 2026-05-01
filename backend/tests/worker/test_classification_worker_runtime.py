from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select, update

from keeya_api.application.classification_task import (
    submit_classification_task,
    submit_reconciliation_task,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    RECONCILIATION_JOB_TYPE,
    build_source_classification_active_dedupe_key,
    build_source_reconciliation_active_dedupe_key,
    create_source_intake_task_submission,
)
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ClassificationRunItemContract,
    ClassificationRunResponseContract,
    MatchInvoiceItemContract,
    MatchInvoiceRequestContract,
    MatchInvoiceResponseContract,
    RunClassificationRequestContract,
)
from keeya_domain import (
    AccountingEventReadinessStatus,
    ActorType,
    AppRole,
    Channel,
    ClassificationStatus,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    ReconciliationStatus,
    RequestSource,
    SourceChannel,
)
from migrations.schema import audit_logs, job_check_results, job_items, jobs, notifications
from tests.api.test_wave_b_classification import _seed_wave_b_db


@pytest.fixture(autouse=True)
def classification_worker_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = _seed_wave_b_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    reset_engine_cache()
    yield
    reset_engine_cache()


def _finance_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["classification.run", "reconciliation.run"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _classification_response(
    *,
    total: int = 10,
    classified: int = 10,
    failed_count: int = 0,
    confidence: float = 0.91,
    reason_codes: list[str] | None = None,
) -> ClassificationRunResponseContract:
    items: list[ClassificationRunItemContract] = []
    for index in range(total):
        is_classified = index < classified
        items.append(
            ClassificationRunItemContract(
                transaction_id=f"txn_{index}",
                pcg_code="626" if is_classified else None,
                classification_status=(
                    ClassificationStatus.AUTO_CLASSIFIED
                    if is_classified
                    else ClassificationStatus.PENDING
                ),
                source=None,
                confidence=confidence if is_classified else None,
                accounting_event_readiness_status=(
                    AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT
                    if is_classified
                    else AccountingEventReadinessStatus.BLOCKED_MANUAL_REVIEW
                ),
                reason_codes=list(reason_codes or ()),
            )
        )
    return ClassificationRunResponseContract(
        company_id="company_demo",
        classified_count=classified,
        failed_count=failed_count,
        ready_for_accounting_event_count=classified,
        items=items,
    )


def _reconciliation_response(
    *,
    matched_count: int,
    unmatched_count: int,
    statuses: list[str],
) -> MatchInvoiceResponseContract:
    return MatchInvoiceResponseContract(
        company_id="company_demo",
        batch_id="batch-test",
        matched_count=matched_count,
        unmatched_count=unmatched_count,
        items=[
            MatchInvoiceItemContract(
                approval_ticket_id=f"approval_{index}",
                transaction_id=f"txn_{index}",
                match_status=status,
                reconciliation_status=(
                    ReconciliationStatus.MATCHED
                    if status == "unique_match"
                    else ReconciliationStatus.MISSING_TRANSACTION
                ),
                score=95.0 if status == "unique_match" else None,
            )
            for index, status in enumerate(statuses)
        ],
    )


def _job_row(job_id: str) -> dict[str, object]:
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    engine.dispose()
    return dict(row)


def _notification_events(job_id: str) -> list[str]:
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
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
    return [str(row["event_type"]) for row in rows]


def _audit_actions(job_id: str) -> list[str]:
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(audit_logs)
                .where(audit_logs.c.job_id == job_id)
                .order_by(audit_logs.c.created_at)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [str(row["action"]) for row in rows]


def _check_result_rows(job_id: str) -> list[dict[str, object]]:
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(job_check_results)
                .where(job_check_results.c.job_id == job_id)
                .order_by(job_check_results.c.checked_at, job_check_results.c.id)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def test_worker_reconstructs_classification_request_and_finalizes_pass() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_reconstructs_classification_request_and_finalizes_pass
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    accepted = submit_classification_task(
        RunClassificationRequestContract(
            company_id="company_demo",
            period_from="2026-04-01",
            period_to="2026-04-30",
        ),
        _finance_auth_context(),
    )

    observed: dict[str, object] = {}

    def fake_run_classification_batch(
        *,
        auth_context: AuthContext,
        request: RunClassificationRequestContract,
    ) -> ClassificationRunResponseContract:
        observed["company_id"] = request.company_id
        observed["period_from"] = request.period_from
        observed["period_to"] = request.period_to
        observed["user_id"] = auth_context.user_id
        observed["allowed_actions"] = auth_context.allowed_actions
        return _classification_response()

    with patch(
        "keeya_worker.runtime.classification.run_classification_batch",
        side_effect=fake_run_classification_batch,
    ) as service_mock:
        result = process_queued_classification_job(accepted.job_id)
        second_result = process_queued_classification_job(accepted.job_id)

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "PASS"
    assert result["reason_code"] is None
    assert second_result is None
    assert service_mock.call_count == 1
    assert observed == {
        "company_id": "company_demo",
        "period_from": "2026-04-01",
        "period_to": "2026-04-30",
        "user_id": "user_finance_1",
        "allowed_actions": ["classification.run"],
    }
    assert _job_row(accepted.job_id)["dedupe_key"] == (
        f"classification:v1:p:2026-04-01:2026-04-30:succeeded:{accepted.job_id}"
    )
    assert _notification_events(accepted.job_id) == ["accepted", "completed"]
    assert _audit_actions(accepted.job_id) == ["job.created", "job.succeeded"]
    check_rows = _check_result_rows(accepted.job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "classification_checker"
    assert check_rows[0]["status"] == "PASS"
    assert check_rows[0]["reason_code"] is None
    assert check_rows[0]["summary"] == "classification checker PASS"
    assert check_rows[0]["checked_version"] == 1
    assert check_rows[0]["rule_version"] == "classification_checker_v1"


def test_worker_reconstructs_source_classification_key_as_period_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_reconstructs_source_classification_key_as_period_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        accepted = create_source_intake_task_submission(
            connection,
            company_id="company_demo",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
            job_type=CLASSIFICATION_JOB_TYPE,
            business_ref_type="classification_source_file",
            business_ref_id="source_statement_1",
            active_dedupe_key=build_source_classification_active_dedupe_key(
                source_file_id="source_statement_1",
                period_from="2026-03-10",
                period_to="2026-03-11",
            ),
            accepted_message="classification source intake accepted",
        )
    engine.dispose()
    observed: dict[str, object] = {}

    def fake_run_classification_batch(
        *,
        auth_context: AuthContext,
        request: RunClassificationRequestContract,
    ) -> ClassificationRunResponseContract:
        observed["company_id"] = request.company_id
        observed["period_from"] = request.period_from
        observed["period_to"] = request.period_to
        observed["allowed_actions"] = auth_context.allowed_actions
        return _classification_response()

    with patch(
        "keeya_worker.runtime.classification.run_classification_batch",
        side_effect=fake_run_classification_batch,
    ) as service_mock:
        result = process_queued_classification_job(accepted.job_id)

    assert result is not None
    assert result["verification_status"] == "PASS"
    assert service_mock.call_count == 1
    assert observed == {
        "company_id": "company_demo",
        "period_from": "2026-03-10",
        "period_to": "2026-03-11",
        "allowed_actions": ["classification.run"],
    }


def test_worker_reconstructs_source_reconciliation_key_as_batch_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_reconstructs_source_reconciliation_key_as_batch_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        accepted = create_source_intake_task_submission(
            connection,
            company_id="company_demo",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
            job_type=RECONCILIATION_JOB_TYPE,
            business_ref_type="reconciliation_source_file",
            business_ref_id="source_invoice_1",
            active_dedupe_key=build_source_reconciliation_active_dedupe_key(
                source_file_id="source_invoice_1",
            ),
            accepted_message="reconciliation source intake accepted",
        )
    engine.dispose()
    observed: dict[str, object] = {}

    def fake_run_reconciliation_matching(
        *,
        auth_context: AuthContext,
        request: MatchInvoiceRequestContract,
    ) -> MatchInvoiceResponseContract:
        observed["approval_ticket_id"] = request.approval_ticket_id
        observed["transaction_id"] = request.transaction_id
        observed["batch_mode"] = request.batch_mode
        observed["allowed_actions"] = auth_context.allowed_actions
        return _reconciliation_response(
            matched_count=1,
            unmatched_count=0,
            statuses=["unique_match"],
        )

    with patch(
        "keeya_worker.runtime.classification.run_reconciliation_matching",
        side_effect=fake_run_reconciliation_matching,
    ) as service_mock:
        result = process_queued_classification_job(accepted.job_id)

    assert result is not None
    assert result["verification_status"] == "PASS"
    assert service_mock.call_count == 1
    assert observed == {
        "approval_ticket_id": None,
        "transaction_id": None,
        "batch_mode": True,
        "allowed_actions": ["reconciliation.run"],
    }


@pytest.mark.parametrize(
    ("match_request", "expected"),
    [
        (
            MatchInvoiceRequestContract(
                company_id="company_demo",
                approval_ticket_id="approval_ticket_1",
                batch_mode=False,
            ),
            {
                "approval_ticket_id": "approval_ticket_1",
                "transaction_id": None,
                "batch_mode": False,
            },
        ),
        (
            MatchInvoiceRequestContract(
                company_id="company_demo",
                transaction_id="txn_bank_fee_1",
                batch_mode=False,
            ),
            {"approval_ticket_id": None, "transaction_id": "txn_bank_fee_1", "batch_mode": False},
        ),
        (
            MatchInvoiceRequestContract(company_id="company_demo", batch_mode=True),
            {"approval_ticket_id": None, "transaction_id": None, "batch_mode": True},
        ),
    ],
)
def test_worker_reconstructs_reconciliation_request_scopes(
    match_request: MatchInvoiceRequestContract,
    expected: dict[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_reconstructs_reconciliation_request_scopes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    accepted = submit_reconciliation_task(match_request, _finance_auth_context())
    observed: dict[str, object] = {}

    def fake_run_reconciliation_matching(
        *,
        auth_context: AuthContext,
        request: MatchInvoiceRequestContract,
    ) -> MatchInvoiceResponseContract:
        observed.update(
            {
                "approval_ticket_id": request.approval_ticket_id,
                "transaction_id": request.transaction_id,
                "batch_mode": request.batch_mode,
                "allowed_actions": auth_context.allowed_actions,
            }
        )
        return _reconciliation_response(
            matched_count=1,
            unmatched_count=0,
            statuses=["unique_match"],
        )

    with patch(
        "keeya_worker.runtime.classification.run_reconciliation_matching",
        side_effect=fake_run_reconciliation_matching,
    ):
        result = process_queued_classification_job(accepted.job_id)

    assert result is not None
    assert result["verification_status"] == "PASS"
    assert observed == {**expected, "allowed_actions": ["reconciliation.run"]}


def test_worker_finalizes_warn_without_runtime_failure() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_finalizes_warn_without_runtime_failure
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    accepted = submit_classification_task(
        RunClassificationRequestContract(
            company_id="company_demo",
            period_from="2026-04-01",
            period_to="2026-04-30",
        ),
        _finance_auth_context(),
    )

    with patch(
        "keeya_worker.runtime.classification.run_classification_batch",
        return_value=_classification_response(total=10, classified=8),
    ):
        result = process_queued_classification_job(accepted.job_id)

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "WARN"
    row = _job_row(accepted.job_id)
    assert row["failure_reason"] is None
    assert _notification_events(accepted.job_id) == ["accepted", "completed_with_warning"]
    assert _audit_actions(accepted.job_id) == ["job.created", "job.succeeded_with_warning"]
    check_rows = _check_result_rows(accepted.job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "classification_checker"
    assert check_rows[0]["status"] == "WARN"
    assert check_rows[0]["reason_code"] == "classification.coverage_warning"
    assert check_rows[0]["checked_version"] == row["job_version"]
    assert check_rows[0]["details_json"] == {
        "job_type": CLASSIFICATION_JOB_TYPE,
        "reason_codes": ["classification.coverage_warning"],
    }


def test_worker_finalizes_checker_fail_as_succeeded_fail_not_runtime_failed() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_finalizes_checker_fail_as_succeeded_fail_not_runtime_failed
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    accepted = submit_reconciliation_task(
        MatchInvoiceRequestContract(company_id="company_demo", batch_mode=True),
        _finance_auth_context(),
    )

    with patch(
        "keeya_worker.runtime.classification.run_reconciliation_matching",
        return_value=_reconciliation_response(
            matched_count=0,
            unmatched_count=2,
            statuses=["no_match", "no_match"],
        ),
    ):
        result = process_queued_classification_job(accepted.job_id)

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "FAIL"
    row = _job_row(accepted.job_id)
    assert row["task_state"] == "succeeded"
    assert row["verification_status"] == "FAIL"
    assert row["failure_reason"] is None
    assert _notification_events(accepted.job_id) == ["accepted", "failed"]
    assert _audit_actions(accepted.job_id) == ["job.created", "job.succeeded_checker_failed"]
    check_rows = _check_result_rows(accepted.job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "reconciliation_checker"
    assert check_rows[0]["status"] == "FAIL"
    assert check_rows[0]["reason_code"] == "reconciliation.all_unmatched"
    assert check_rows[0]["checked_version"] == row["job_version"]
    assert check_rows[0]["details_json"] == {
        "job_type": RECONCILIATION_JOB_TYPE,
        "reason_codes": [
            "reconciliation.all_unmatched",
            "reconciliation.match_rate_low",
        ],
    }


def test_worker_runtime_exception_marks_failed_and_reraises() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_runtime_exception_marks_failed_and_reraises
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    accepted = submit_classification_task(
        RunClassificationRequestContract(
            company_id="company_demo",
            period_from="2026-04-01",
            period_to="2026-04-30",
        ),
        _finance_auth_context(),
    )

    with patch(
        "keeya_worker.runtime.classification.run_classification_batch",
        side_effect=RuntimeError("classification service exploded"),
    ):
        with pytest.raises(RuntimeError, match="classification service exploded"):
            process_queued_classification_job(accepted.job_id)

    row = _job_row(accepted.job_id)
    assert row["task_state"] == "failed"
    assert row["verification_status"] == "FAIL"
    assert "classification service exploded" in str(row["failure_reason"])
    assert _notification_events(accepted.job_id) == ["accepted", "failed"]
    assert _audit_actions(accepted.job_id) == ["job.created", "job.failed"]


def test_malformed_dedupe_key_fails_job_without_calling_business_service() -> None:
    """
    测试说明：
    测试场景标识：
    test_malformed_dedupe_key_fails_job_without_calling_business_service
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    accepted = submit_classification_task(
        RunClassificationRequestContract(
            company_id="company_demo",
            period_from="2026-04-01",
            period_to="2026-04-30",
        ),
        _finance_auth_context(),
    )
    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        connection.execute(
            update(jobs).where(jobs.c.id == accepted.job_id).values(dedupe_key="broken")
        )
    engine.dispose()

    with patch("keeya_worker.runtime.classification.run_classification_batch") as service_mock:
        with pytest.raises(ValueError, match="invalid classification dedupe key"):
            process_queued_classification_job(accepted.job_id)

    assert service_mock.call_count == 0
    assert _job_row(accepted.job_id)["task_state"] == "failed"


@pytest.mark.parametrize(
    ("job_type", "malformed_dedupe_key", "patched_service", "expected_error"),
    [
        (
            CLASSIFICATION_JOB_TYPE,
            "classification:v1:s:not-a-length:p:2026-04-01:2026-04-30:active",
            "keeya_worker.runtime.classification.run_classification_batch",
            "invalid classification dedupe key",
        ),
        (
            RECONCILIATION_JOB_TYPE,
            "reconciliation:v1:s:16:source_invoice_1:x:active",
            "keeya_worker.runtime.classification.run_reconciliation_matching",
            "invalid reconciliation dedupe key",
        ),
    ],
)
def test_malformed_source_dedupe_key_fails_without_calling_business_service(
    job_type: str,
    malformed_dedupe_key: str,
    patched_service: str,
    expected_error: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_malformed_source_dedupe_key_fails_without_calling_business_service
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.classification import process_queued_classification_job

    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        accepted = create_source_intake_task_submission(
            connection,
            company_id="company_demo",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
            job_type=job_type,
            business_ref_type=f"{job_type}_source_file",
            business_ref_id="source_invoice_1",
            active_dedupe_key=(
                build_source_classification_active_dedupe_key(
                    source_file_id="source_invoice_1",
                    period_from="2026-04-01",
                    period_to="2026-04-30",
                )
                if job_type == CLASSIFICATION_JOB_TYPE
                else build_source_reconciliation_active_dedupe_key(
                    source_file_id="source_invoice_1"
                )
            ),
            accepted_message="source intake accepted",
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == accepted.job_id)
            .values(dedupe_key=malformed_dedupe_key)
        )
    engine.dispose()

    with patch(patched_service) as service_mock:
        with pytest.raises(ValueError, match=expected_error):
            process_queued_classification_job(accepted.job_id)

    assert service_mock.call_count == 0
    assert _job_row(accepted.job_id)["task_state"] == "failed"


def test_mark_running_only_allows_one_worker_to_acquire_job() -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_running_only_allows_one_worker_to_acquire_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.infra.classification_task_store import mark_classification_task_running

    accepted = submit_classification_task(
        RunClassificationRequestContract(
            company_id="company_demo",
            period_from="2026-04-01",
            period_to="2026-04-30",
        ),
        _finance_auth_context(),
    )

    first = mark_classification_task_running(accepted.job_id)
    second = mark_classification_task_running(accepted.job_id)

    assert first.acquired is True
    assert second.acquired is False
    assert second.job is not None
    assert second.job.task_state.value == "running"

    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]))
    with engine.begin() as connection:
        run_item = (
            connection.execute(
                select(job_items).where(
                    job_items.c.job_id == accepted.job_id,
                    job_items.c.item_key == "run_business_logic",
                )
            )
            .mappings()
            .one()
        )
    engine.dispose()
    assert run_item["lease_owner"] == accepted.job_id
    assert run_item["lease_expires_at"] is not None
    assert run_item["heartbeat_at"] is not None
