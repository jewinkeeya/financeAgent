from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, update

from keeya_api.application.analysis_query import (
    AnalysisQueryRequest,
    AnalysisQueryResponse,
    create_analysis_query_submission,
    evaluate_analysis_query_checker,
)
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.analysis_query_task_store import (
    ANALYSIS_QUERY_CHECKER_NAME,
    ANALYSIS_QUERY_JOB_TYPE,
    AnalysisQueryCheckerResult,
    AnalysisQueryPayloadError,
    get_analysis_query_task_job,
    load_analysis_query_replay_payload,
    mark_analysis_query_task_failed,
    mark_analysis_query_task_succeeded,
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
    VerificationStatus,
)
from migrations.schema import (
    audit_logs,
    bank_accounts,
    companies,
    job_items,
    jobs,
    metadata,
    notifications,
    transactions,
)


@pytest.fixture(autouse=True)
def analysis_query_task_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    database_url = f"sqlite:///{tmp_path / 'analysis_query_task.db'}"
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


def _audit_reasons(job_id: str, action: str = "job.created") -> list[str | None]:
    engine = _engine()
    with engine.begin() as connection:
        rows = (
            connection.execute(
                select(audit_logs.c.reason).where(
                    audit_logs.c.job_id == job_id,
                    audit_logs.c.action == action,
                    audit_logs.c.object_type == "job",
                )
            )
            .scalars()
            .all()
        )
    engine.dispose()
    return [None if row is None else str(row) for row in rows]


def _response(
    *,
    guardrail_flags: list[str],
    sql_generated: str | None = "SELECT id FROM transactions LIMIT 10",
    sql_executed: str | None = (
        "SELECT id FROM (SELECT * FROM transactions WHERE company_id = :company_id) "
        "AS transactions LIMIT 10"
    ),
    status: str = "success",
    guardrail_status: str = "allowed",
    execution_status: str = "succeeded",
    error_category: str | None = None,
) -> AnalysisQueryResponse:
    return AnalysisQueryResponse(
        status=status,
        question_normalized="top_1_expenses",
        sql_generated=sql_generated,
        sql_executed=sql_executed,
        sql_hash="sha256:test",
        result_data=[],
        row_count=0,
        interpretation=None,
        visualization={},
        canvas_view=None,
        suggested_follow_up_question=None,
        guardrail_status=guardrail_status,
        guardrail_flags=guardrail_flags,
        execution_status=execution_status,
        error_category=error_category,
        error_message=error_category,
        query_intent="ad_hoc_sql_guardrail_check",
        business_trustworthy=False,
        meta={},
    )


def test_create_analysis_query_submission_writes_job_items_notification_and_reuses_job() -> None:
    """
    测试说明：
    测试场景标识：
    test_create_analysis_query_submission_writes_job_items_notification_and_reuses_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="  最大的1笔支出  "),
        auth_context=_auth_context(),
    )
    second = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )

    engine = _engine()
    with engine.begin() as connection:
        job_rows = connection.execute(select(jobs)).mappings().all()
        item_rows = (
            connection.execute(
                select(job_items.c.item_key, job_items.c.seq_no, job_items.c.task_state)
                .where(job_items.c.job_id == first.job_id)
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
    engine.dispose()

    assert first.is_new is True
    assert second.is_new is False
    assert second.job_id == first.job_id
    assert len(job_rows) == 1
    assert job_rows[0]["job_type"] == ANALYSIS_QUERY_JOB_TYPE
    assert job_rows[0]["task_state"] == "queued"
    assert job_rows[0]["verification_status"] == "pending"
    assert [(row["item_key"], row["seq_no"], row["task_state"]) for row in item_rows] == [
        ("prepare_input", 1, "queued"),
        ("execute_query", 2, "pending"),
        ("run_checker", 3, "pending"),
        ("publish_notification", 4, "pending"),
    ]
    assert _notification_events(first.job_id) == ["accepted"]
    payload = json.loads(str(_audit_reasons(first.job_id)[0]))
    assert payload["schema_version"] == "analysis_query_task_payload_v1"
    assert payload["question"] == "最大的1笔支出"
    assert payload["normalized_question_hash"].startswith("sha256:")
    assert payload["dataset_version"].startswith("analysis_dataset_v1:")


def test_analysis_query_submission_reuses_terminal_job_for_same_dataset_version() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_query_submission_reuses_terminal_job_for_same_dataset_version
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )
    mark_analysis_query_task_succeeded(
        first.job_id,
        checker_result=AnalysisQueryCheckerResult(
            status=VerificationStatus.PASS,
            reason_code=None,
            reason_codes=(),
            summary=f"{ANALYSIS_QUERY_CHECKER_NAME} PASS",
            details={"reason_codes": []},
        ),
    )
    second = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )
    mark_analysis_query_task_failed(
        first.job_id,
        summary_message="analysis query failed",
        failure_reason="runtime_exception",
    )
    third = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )

    assert second.job_id == first.job_id
    assert second.is_new is False
    assert third.job_id == first.job_id
    assert third.is_new is False


def test_analysis_query_submission_creates_new_job_when_dataset_version_changes() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_query_submission_creates_new_job_when_dataset_version_changes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    first = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )
    engine = _engine()
    with engine.begin() as connection:
        connection.execute(
            transactions.insert().values(
                id="txn_newer",
                company_id="company_demo",
                bank_account_id="bank_demo",
                booked_at=datetime(2026, 4, 2, tzinfo=UTC),
                amount_minor=-10_000,
                currency="EUR",
                counterparty_name="Vendor B",
                description="Snacks",
                bank_reference="REF-B",
                reconciliation_status="matched",
                original_currency="EUR",
                original_amount_minor=-10_000,
                updated_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    engine.dispose()

    second = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )

    assert second.job_id != first.job_id
    assert second.dataset_version != first.dataset_version


def test_replay_payload_loader_fails_closed_for_duplicate_job_created_audit_rows() -> None:
    """
    测试说明：
    测试场景标识：
    test_replay_payload_loader_fails_closed_for_duplicate_job_created_audit_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submission = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )
    reason = _audit_reasons(submission.job_id)[0]
    engine = _engine()
    with engine.begin() as connection:
        connection.execute(
            audit_logs.insert().values(
                id="audit_duplicate",
                company_id="company_demo",
                actor_id="user_finance_1",
                actor_role=None,
                action="job.created",
                object_type="job",
                object_id=submission.job_id,
                request_source="page_action",
                job_id=submission.job_id,
                reason=reason,
                created_at=datetime.now(UTC),
            )
        )
    engine.dispose()

    with pytest.raises(AnalysisQueryPayloadError, match="analysis_query_payload_invalid"):
        load_analysis_query_replay_payload(get_analysis_query_task_job(submission.job_id))


def test_replay_payload_loader_fails_closed_for_question_hash_mismatch() -> None:
    """
    测试说明：
    测试场景标识：
    test_replay_payload_loader_fails_closed_for_question_hash_mismatch
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    submission = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )
    payload = json.loads(str(_audit_reasons(submission.job_id)[0]))
    payload["question"] = "完全不同的问题"
    engine = _engine()
    with engine.begin() as connection:
        connection.execute(
            update(audit_logs)
            .where(
                audit_logs.c.job_id == submission.job_id,
                audit_logs.c.action == "job.created",
            )
            .values(reason=json.dumps(payload, sort_keys=True, separators=(",", ":")))
        )
    engine.dispose()

    with pytest.raises(AnalysisQueryPayloadError, match="analysis_query_payload_invalid"):
        load_analysis_query_replay_payload(get_analysis_query_task_job(submission.job_id))


def test_replay_payload_loader_fails_closed_for_overlong_replay_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_replay_payload_loader_fails_closed_for_overlong_replay_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    question_submission = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )
    sql_submission = create_analysis_query_submission(
        request=AnalysisQueryRequest(question="最大的2笔支出"),
        auth_context=_auth_context(),
    )
    engine = _engine()
    with engine.begin() as connection:
        question_payload = json.loads(str(_audit_reasons(question_submission.job_id)[0]))
        question_payload["question"] = "x" * 1001
        sql_payload = json.loads(str(_audit_reasons(sql_submission.job_id)[0]))
        sql_payload["sql_draft"] = "SELECT 1 " + ("x" * 4001)
        connection.execute(
            update(audit_logs)
            .where(
                audit_logs.c.job_id == question_submission.job_id,
                audit_logs.c.action == "job.created",
            )
            .values(reason=json.dumps(question_payload, sort_keys=True, separators=(",", ":")))
        )
        connection.execute(
            update(audit_logs)
            .where(
                audit_logs.c.job_id == sql_submission.job_id,
                audit_logs.c.action == "job.created",
            )
            .values(reason=json.dumps(sql_payload, sort_keys=True, separators=(",", ":")))
        )
    engine.dispose()

    with pytest.raises(AnalysisQueryPayloadError, match="analysis_query_payload_invalid"):
        load_analysis_query_replay_payload(get_analysis_query_task_job(question_submission.job_id))
    with pytest.raises(AnalysisQueryPayloadError, match="analysis_query_payload_invalid"):
        load_analysis_query_replay_payload(get_analysis_query_task_job(sql_submission.job_id))


def test_analysis_query_submission_rejects_overlong_payload_before_job_creation() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_query_submission_rejects_overlong_payload_before_job_creation
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="analysis query question exceeds"):
        create_analysis_query_submission(
            request=AnalysisQueryRequest(question="x" * 1001),
            auth_context=_auth_context(),
        )

    engine = _engine()
    with engine.begin() as connection:
        job_count = connection.execute(select(func.count()).select_from(jobs)).scalar_one()
    engine.dispose()
    assert job_count == 0


def test_analysis_query_checker_fails_for_delete_and_company_scope_violations() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_query_checker_fails_for_delete_company_scope_and_missing_limit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    readonly = evaluate_analysis_query_checker(
        _response(
            status="rejected",
            guardrail_status="rejected",
            execution_status="not_executed",
            error_category="write_operation_rejected",
            guardrail_flags=["write_operation_rejected"],
            sql_generated="DELETE FROM transactions WHERE id = 'txn_big'",
            sql_executed=None,
        )
    )
    company_scope = evaluate_analysis_query_checker(
        _response(guardrail_flags=[], sql_executed="SELECT id FROM transactions LIMIT 10")
    )
    scoped_result = evaluate_analysis_query_checker(
        _response(guardrail_flags=["company_scope_enforced", "limit_applied"])
    )

    assert readonly.status is VerificationStatus.FAIL
    assert readonly.reason_code == "readonly_violation"
    assert company_scope.status is VerificationStatus.FAIL
    assert company_scope.reason_code == "company_scope_missing"
    assert scoped_result.status is VerificationStatus.PASS
    assert scoped_result.reason_code is None


def test_analysis_query_checker_passes_limit_capped_as_bounded_result() -> None:
    """
    测试说明：
    测试场景标识：
    test_analysis_query_checker_passes_limit_capped_as_bounded_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = evaluate_analysis_query_checker(
        _response(guardrail_flags=["company_scope_enforced", "limit_capped"])
    )

    assert result.status is VerificationStatus.PASS
    assert result.reason_code is None
