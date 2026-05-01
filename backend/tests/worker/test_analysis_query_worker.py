from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, update

from keeya_api.application.analysis_query import (
    AnalysisQueryRequest,
    AnalysisQueryResponse,
    create_analysis_query_submission,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.analysis_query_task_store import (
    ANALYSIS_QUERY_CHECKER_NAME,
)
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
from migrations.schema import (
    analysis_query_logs,
    audit_logs,
    bank_accounts,
    companies,
    job_check_results,
    jobs,
    metadata,
    notifications,
    transactions,
)


@pytest.fixture(autouse=True)
def analysis_query_worker_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = f"sqlite:///{tmp_path / 'analysis_query_worker.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo",
                company_id="company_demo",
                display_name="Demo BNP",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_big",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo",
                    "booked_at": datetime(2026, 4, 1, tzinfo=UTC),
                    "amount_minor": -120_000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor A",
                    "description": "Office rent",
                    "bank_reference": "REF-A",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -120_000,
                }
            ],
        )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()
    engine.dispose()


def _auth_context(channel: Channel = Channel.DESKTOP) -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=channel,
        session_id=parse_session_identifier(f"test:{channel.value}:analysis", channel),
        request_source=(
            RequestSource.BOT_CARD if channel is Channel.TEAM_BOT else RequestSource.PAGE_ACTION
        ),
        share_scope=None,
    )


def _engine():
    return create_engine(str(os.environ["KEEYA_DATABASE_URL"]))


def _job_row(job_id: str) -> dict[str, object]:
    engine = _engine()
    with engine.begin() as connection:
        row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    engine.dispose()
    return dict(row)


def _notification_events(job_id: str) -> list[str]:
    engine = _engine()
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(notifications.c.event_type)
                .where(notifications.c.job_id == job_id)
                .order_by(notifications.c.message_version)
            )
            .scalars()
            .all()
        )
    engine.dispose()
    return [str(row) for row in rows]


def _check_rows(job_id: str) -> list[dict[str, object]]:
    engine = _engine()
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(job_check_results)
                .where(job_check_results.c.job_id == job_id)
                .order_by(job_check_results.c.checked_at)
            )
            .mappings()
            .all()
        )
    engine.dispose()
    return [dict(row) for row in rows]


def _analysis_log_count() -> int:
    engine = _engine()
    with engine.begin() as connection:
        count = connection.execute(select(analysis_query_logs)).mappings().all()
    engine.dispose()
    return len(count)


def _success_response() -> AnalysisQueryResponse:
    return AnalysisQueryResponse(
        status="success",
        question_normalized="top_1_expenses",
        sql_generated="SELECT id FROM transactions LIMIT 1",
        sql_executed=(
            "SELECT id FROM (SELECT * FROM transactions WHERE company_id = :company_id) "
            "AS transactions LIMIT 1"
        ),
        sql_hash="sha256:test",
        result_data=[{"id": "txn_big"}],
        row_count=1,
        interpretation=None,
        visualization={},
        canvas_view=None,
        suggested_follow_up_question=None,
        guardrail_status="allowed",
        guardrail_flags=["company_scope_enforced"],
        execution_status="succeeded",
        error_category=None,
        error_message=None,
        query_intent="top_expenses",
        business_trustworthy=False,
        meta={},
    )


def _submit(
    *,
    question: str = "最大的1笔支出",
    sql_draft: str | None = None,
    channel: Channel = Channel.DESKTOP,
):
    return create_analysis_query_submission(
        request=AnalysisQueryRequest(question=question, sql_draft=sql_draft),
        auth_context=_auth_context(channel),
    )


def test_worker_processes_pass_and_claims_job_once() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_processes_pass_and_claims_job_once
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit()
    observed: dict[str, object] = {}

    def fake_execute(
        request: AnalysisQueryRequest,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        observed["question"] = request.question
        observed["actor_type"] = auth_context.actor_type
        observed["role"] = auth_context.role
        observed["data_scope"] = auth_context.data_scope
        observed["llm_view_scope"] = auth_context.llm_view_scope
        observed["masking_policy"] = auth_context.masking_policy
        observed["channel"] = auth_context.channel
        observed["request_source"] = auth_context.request_source
        observed["allowed_actions"] = auth_context.allowed_actions
        observed["session_id"] = auth_context.session_id.raw
        return _success_response()

    result = process_queued_analysis_query_job(submission.job_id, execute=fake_execute)
    second_result = process_queued_analysis_query_job(submission.job_id, execute=fake_execute)

    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "PASS"
    assert second_result is None
    assert observed == {
        "question": "最大的1笔支出",
        "actor_type": ActorType.USER,
        "role": AppRole.FINANCE,
        "data_scope": DataScope.COMPANY_ALL,
        "llm_view_scope": LlmViewScope.AUTHORIZED_DETAIL,
        "masking_policy": MaskingPolicy.PARTIAL_MASK,
        "channel": Channel.DESKTOP,
        "request_source": RequestSource.PAGE_ACTION,
        "allowed_actions": ["analysis.query"],
        "session_id": "worker:desktop:user_finance_1",
    }
    row = _job_row(submission.job_id)
    assert row["task_state"] == "succeeded"
    assert row["verification_status"] == "PASS"
    assert _notification_events(submission.job_id) == ["accepted", "completed"]
    checks = _check_rows(submission.job_id)
    assert len(checks) == 1
    assert checks[0]["checker_name"] == ANALYSIS_QUERY_CHECKER_NAME
    assert checks[0]["status"] == "PASS"


def test_worker_uses_team_bot_auth_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_uses_team_bot_auth_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit(channel=Channel.TEAM_BOT)
    observed: dict[str, object] = {}

    def fake_execute(
        request: AnalysisQueryRequest,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        observed["channel"] = auth_context.channel
        observed["request_source"] = auth_context.request_source
        observed["session_id"] = auth_context.session_id.raw
        observed["masking_policy"] = auth_context.masking_policy
        return _success_response()

    process_queued_analysis_query_job(submission.job_id, execute=fake_execute)

    assert observed == {
        "channel": Channel.TEAM_BOT,
        "request_source": RequestSource.BOT_CARD,
        "session_id": "worker:team_bot:user_finance_1",
        "masking_policy": MaskingPolicy.PARTIAL_MASK,
    }


def test_worker_checker_fail_keeps_task_succeeded_but_verification_fail() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_checker_fail_keeps_task_succeeded_but_verification_fail
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit(sql_draft="DELETE FROM transactions WHERE id = 'txn_big'")
    result = process_queued_analysis_query_job(submission.job_id)

    row = _job_row(submission.job_id)
    checks = _check_rows(submission.job_id)
    assert result is not None
    assert result["task_state"] == "succeeded"
    assert result["verification_status"] == "FAIL"
    assert row["task_state"] == "succeeded"
    assert row["verification_status"] == "FAIL"
    assert row["failure_reason"] is None
    assert _notification_events(submission.job_id) == ["accepted", "failed"]
    assert len(checks) == 1
    assert checks[0]["reason_code"] == "readonly_violation"
    assert _analysis_log_count() == 1


def test_worker_query_execution_failure_marks_task_failed_without_checker_result() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_query_execution_failure_marks_task_failed_without_checker_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit(sql_draft="SELECT missing_column FROM transactions LIMIT 1")

    result = process_queued_analysis_query_job(submission.job_id)

    row = _job_row(submission.job_id)
    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert result["reason_code"] == "query_execution_failed"
    assert row["task_state"] == "failed"
    assert row["failure_reason"] == "query_execution_failed"
    assert _check_rows(submission.job_id) == []
    assert _analysis_log_count() == 1
    assert _notification_events(submission.job_id) == ["accepted", "failed"]


def test_worker_timeout_marks_failed_and_prevents_query_log_side_effect() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_timeout_marks_failed_and_prevents_query_log_side_effect
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit()

    def slow_execute(
        request: AnalysisQueryRequest,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        time.sleep(1.0)
        return _success_response()

    result = process_queued_analysis_query_job(
        submission.job_id,
        execute=slow_execute,
        timeout_seconds=0.01,
    )

    row = _job_row(submission.job_id)
    assert result is not None
    assert result["task_state"] == "failed"
    assert result["verification_status"] == "FAIL"
    assert row["task_state"] == "failed"
    assert row["timeout_reason"] == "analysis_query_timeout"
    assert _check_rows(submission.job_id) == []
    assert _analysis_log_count() == 0
    assert _notification_events(submission.job_id) == ["accepted", "failed"]


def test_worker_runtime_exception_marks_failed_without_checker_result() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_runtime_exception_marks_failed_without_checker_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit()

    def broken_execute(
        request: AnalysisQueryRequest,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        raise RuntimeError("analysis exploded")

    with pytest.raises(RuntimeError, match="analysis exploded"):
        process_queued_analysis_query_job(submission.job_id, execute=broken_execute)

    row = _job_row(submission.job_id)
    assert row["task_state"] == "failed"
    assert row["verification_status"] == "FAIL"
    assert "analysis exploded" in str(row["failure_reason"])
    assert _check_rows(submission.job_id) == []


def test_worker_fails_closed_for_duplicate_replay_payload_and_unsupported_channel() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_fails_closed_for_duplicate_replay_payload_and_unsupported_channel
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    duplicate_payload = _submit()
    unsupported_channel = _submit(question="最大的2笔支出")
    engine = _engine()
    with engine.begin() as connection:
        reason = connection.execute(
            select(audit_logs.c.reason).where(
                audit_logs.c.job_id == duplicate_payload.job_id,
                audit_logs.c.action == "job.created",
            )
        ).scalar_one()
        connection.execute(
            audit_logs.insert().values(
                id="audit_duplicate_worker",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_role=None,
                action="job.created",
                object_type="job",
                object_id=duplicate_payload.job_id,
                request_source="page_action",
                job_id=duplicate_payload.job_id,
                reason=reason,
                created_at=datetime.now(UTC),
            )
        )
        connection.execute(
            update(jobs)
            .where(jobs.c.id == unsupported_channel.job_id)
            .values(source_channel="share")
        )
    engine.dispose()
    calls: list[str] = []

    def fake_execute(
        request: AnalysisQueryRequest,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        calls.append(request.question)
        return _success_response()

    duplicate_result = process_queued_analysis_query_job(
        duplicate_payload.job_id,
        execute=fake_execute,
    )
    unsupported_result = process_queued_analysis_query_job(
        unsupported_channel.job_id,
        execute=fake_execute,
    )

    assert duplicate_result is not None
    assert duplicate_result["task_state"] == "failed"
    assert unsupported_result is not None
    assert unsupported_result["task_state"] == "failed"
    assert calls == []
    assert _job_row(duplicate_payload.job_id)["failure_reason"] == "analysis_query_payload_invalid"
    assert _job_row(unsupported_channel.job_id)["failure_reason"] == (
        "analysis_query_unsupported_source_channel"
    )


def test_worker_fails_closed_for_malformed_replay_dataset_version() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_fails_closed_for_malformed_replay_dataset_version
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit()
    engine = _engine()
    with engine.begin() as connection:
        reason = connection.execute(
            select(audit_logs.c.reason).where(
                audit_logs.c.job_id == submission.job_id,
                audit_logs.c.action == "job.created",
            )
        ).scalar_one()
        payload = json.loads(str(reason))
        payload["dataset_version"] = "broken_dataset_version"
        connection.execute(
            update(audit_logs)
            .where(
                audit_logs.c.job_id == submission.job_id,
                audit_logs.c.action == "job.created",
            )
            .values(reason=json.dumps(payload, sort_keys=True, separators=(",", ":")))
        )
    engine.dispose()
    calls: list[str] = []

    def fake_execute(
        request: AnalysisQueryRequest,
        auth_context: AuthContext,
    ) -> AnalysisQueryResponse:
        calls.append(request.question)
        return _success_response()

    result = process_queued_analysis_query_job(submission.job_id, execute=fake_execute)

    assert result is not None
    assert result["task_state"] == "failed"
    assert calls == []
    assert _job_row(submission.job_id)["failure_reason"] == "analysis_query_payload_invalid"


def test_terminal_finalizer_is_idempotent_for_retries() -> None:
    """
    测试说明：
    测试场景标识：
    test_terminal_finalizer_is_idempotent_for_retries
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_worker.runtime.analysis_query import process_queued_analysis_query_job

    submission = _submit()

    def execute(_request: object, _auth: object) -> AnalysisQueryResponse:
        return _success_response()

    process_queued_analysis_query_job(submission.job_id, execute=execute)
    retry = process_queued_analysis_query_job(submission.job_id, execute=execute)

    assert retry is None
    assert len(_check_rows(submission.job_id)) == 1
    assert _notification_events(submission.job_id) == ["accepted", "completed"]
