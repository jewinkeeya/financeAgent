from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    create_engine,
    select,
    update,
)

from keeya_api.application.bank_statement import (
    BankStatementParseRequestContract,
    get_bank_statement_task,
    submit_bank_statement_parse,
)
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.bank_statement_task_store import (
    bank_statement_parse_records,
    count_bank_statement_candidate_records,
    mark_bank_statement_job_running,
)
from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    RECONCILIATION_JOB_TYPE,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.prd09_intake_store import create_confirmed_bank_statement_prd09_intake
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ClassificationRunItemContract,
    ClassificationRunResponseContract,
    MatchInvoiceItemContract,
    MatchInvoiceResponseContract,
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
    TaskState,
    VerificationStatus,
)
from keeya_skills.result import SkillResult
from migrations.schema import (
    bank_accounts,
    companies,
    job_check_results,
    job_items,
    jobs,
    metadata,
    notifications,
    source_files,
    transactions,
    user_company_access,
    users,
    work_items,
)

TEST_METADATA = MetaData()
telemetry = Table(
    "telemetry",
    TEST_METADATA,
    Column("id", String(64), primary_key=True),
    Column("company_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("metadata", JSON(), nullable=False),
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"


def _read_fixture(name: str) -> str:
    direct_path = FIXTURE_ROOT / name
    if direct_path.exists():
        return direct_path.read_text(encoding="utf-8")
    return (FIXTURE_ROOT / "bank_statement" / name).read_text(encoding="utf-8")


def _allowing_verifier_gate() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_gate_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={
            "reason_code": "verifier_gate_passed",
            "summary": "Verifier gate passed",
        },
    )


def _bootstrap_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_worker_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_worker_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_worker_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_worker_stmt_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_worker_stmt_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-worker-stmt-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_worker_invalid_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_worker_invalid_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-worker-invalid-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_existing_duplicate_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_existing_duplicate_1.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-file-existing-duplicate-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _build_auth_context() -> AuthContext:
    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["ocr.confirm", "task.view_self"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("local:desktop:user_finance_1", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _submit_parse_job(
    *,
    source_file_id: str,
    file_name: str,
    mime_type: str,
    file_text: str,
) -> str:
    request = BankStatementParseRequestContract(
        source_file_id=source_file_id,
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=file_text,
        file_name=file_name,
        mime_type=mime_type,
        locale="fr-FR",
        company_id="company_demo",
    )
    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        response = submit_bank_statement_parse(request, auth_context=_build_auth_context())
    api_dispatch_mock.assert_not_called()
    assert response.task_state.value == "queued"
    assert response.verification_status.value == "pending"
    return response.job_id


def _check_result_rows(job_id: str) -> list[dict[str, object]]:
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(job_check_results)
                .where(job_check_results.c.job_id == job_id)
                .order_by(job_check_results.c.checked_at, job_check_results.c.id)
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _create_telemetry_table(database_url: str) -> None:
    engine = create_engine(database_url)
    telemetry.create(engine)
    engine.dispose()
    from keeya_api.infra.ingestion_pipeline_telemetry import (
        _clear_external_telemetry_unavailable,
    )

    _clear_external_telemetry_unavailable()


def _insert_chat_link_event(
    database_url: str,
    *,
    job_id: str,
    source_file_id: str,
    chat_session_id: str,
) -> None:
    occurred_at = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            telemetry.insert().values(
                id=f"chat-link-{job_id}",
                company_id="company_demo",
                event_type="chat_link_event",
                occurred_at=occurred_at,
                metadata={
                    "event_id": f"chat-link-{job_id}",
                    "event_type": "chat_link_event",
                    "occurred_at": occurred_at.isoformat().replace("+00:00", "Z"),
                    "company_ref": "company_demo",
                    "module": "ocr",
                    "chat_session_id": chat_session_id,
                    "source_file_id": source_file_id,
                    "job_id": job_id,
                    "intent": "bank_statement_parse",
                },
            )
        )
    engine.dispose()


def _finalizer_notification_rows(job_id: str) -> list[dict[str, object]]:
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(notifications)
                .where(
                    notifications.c.job_id == job_id,
                    notifications.c.dedupe_key.like("%ingestion_task_message_finalizer%"),
                )
                .order_by(notifications.c.message_version.asc())
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _source_intake_job_rows(source_file_id: str) -> list[dict[str, object]]:
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(jobs)
                .where(
                    jobs.c.business_ref_id == source_file_id,
                    jobs.c.job_type.in_([CLASSIFICATION_JOB_TYPE, RECONCILIATION_JOB_TYPE]),
                )
                .order_by(jobs.c.job_type.asc(), jobs.c.created_at.asc())
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _formal_result_for_source(source_file_id: str) -> dict[str, object]:
    with get_engine().begin() as connection:
        record_row = (
            connection.execute(
                select(bank_statement_parse_records).where(
                    bank_statement_parse_records.c.source_file_id == source_file_id
                )
            )
            .mappings()
            .one()
        )
    checker_json = record_row["checker_json"]
    checker_payload = (
        dict(checker_json)
        if isinstance(checker_json, Mapping)
        else json.loads(str(checker_json))
    )
    formal_result = checker_payload["formal_result"]
    return (
        dict(formal_result)
        if isinstance(formal_result, Mapping)
        else json.loads(str(formal_result))
    )


def _classification_smoke_response() -> ClassificationRunResponseContract:
    return ClassificationRunResponseContract(
        company_id="company_demo",
        classified_count=2,
        failed_count=0,
        ready_for_accounting_event_count=2,
        items=[
            ClassificationRunItemContract(
                transaction_id=f"txn_smoke_{index}",
                pcg_code="626",
                classification_status=ClassificationStatus.AUTO_CLASSIFIED,
                source=None,
                confidence=0.91,
                accounting_event_readiness_status=(
                    AccountingEventReadinessStatus.READY_FOR_ACCOUNTING_EVENT
                ),
                reason_codes=[],
            )
            for index in range(2)
        ],
    )


def _reconciliation_smoke_response() -> MatchInvoiceResponseContract:
    return MatchInvoiceResponseContract(
        company_id="company_demo",
        batch_id="bank-statement-smoke",
        matched_count=1,
        unmatched_count=0,
        items=[
            MatchInvoiceItemContract(
                approval_ticket_id="approval_smoke_1",
                transaction_id="txn_smoke_1",
                match_status="unique_match",
                reconciliation_status=ReconciliationStatus.MATCHED,
                score=95.0,
            )
        ],
    )


def _seed_cross_file_duplicate_transactions() -> None:
    engine = get_engine()
    now = datetime.now(UTC)
    with engine.begin() as connection:
        # 这里预置一组“另一份 source_file 已经完整落库”的流水，
        # 用来守住 merge-plan 定义的 cross-file exact match duplicate precheck。
        # 如果后续 store 没有覆盖 worker 的旧 WARN 默认值，这条测试会直接退化成
        # `confirm_fields` 或自动持久化，从而暴露 authoritative action 失效。
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_existing_duplicate_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "source_file_id": "file_existing_duplicate_1",
                    "booked_at": datetime(2026, 3, 10, tzinfo=UTC),
                    "amount_minor": -12050,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-001",
                    "bank_reference": "FAC-2026-001",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -12050,
                    "created_at": now,
                    "updated_at": now,
                },
                {
                    "id": "txn_existing_duplicate_2",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "source_file_id": "file_existing_duplicate_1",
                    "booked_at": datetime(2026, 3, 11, tzinfo=UTC),
                    "amount_minor": -8800,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Orange invoice FAC-2026-03-002",
                    "bank_reference": "FAC-2026-03-002",
                    "reconciliation_status": "pending",
                    "original_currency": "EUR",
                    "original_amount_minor": -8800,
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        )


def test_worker_restores_runtime_role_from_bank_statement_source_channel() -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_restores_runtime_role_from_bank_statement_source_channel
    确认 worker 不再把 team_bot 来源还原成 employee 银行流水上下文；
    流水权限只按 finance/owner runtime 处理，历史越权任务后续会失败收敛。
    """
    from keeya_worker.runtime.bank_statement import _role_for_source_channel

    assert _role_for_source_channel(SourceChannel.DESKTOP) == "finance"
    assert _role_for_source_channel(SourceChannel.TEAM_BOT) == "finance"


def test_worker_fail_closes_historical_employee_team_bot_bank_statement_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_fail_closes_historical_employee_team_bot_bank_statement_job
    确认历史残留的 employee + team_bot 银行流水 job 在 worker 恢复时结构化失败，
    不调 parser/checker、不创建 required action、不写 transactions，也不触发 PRD09。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(source_channel="team_bot", initiator_id="user_employee_1")
        )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call") as dispatch_mock:
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    dispatch_mock.assert_not_called()
    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=job_id)
    assert summary.task_state is TaskState.FAILED
    assert summary.verification_status is VerificationStatus.FAIL
    assert summary.required_action_type is None
    assert summary.action_token is None

    with engine.begin() as connection:
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        parse_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "parse_statement",
            )
        ).mappings().one()
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        work_item_rows = connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).all()
        notification_rows = (
            connection.execute(select(notifications).where(notifications.c.job_id == job_id))
            .mappings()
            .all()
        )
        transaction_rows = connection.execute(
            select(transactions.c.id).where(transactions.c.source_file_id == "file_worker_stmt_1")
        ).all()

    assert job_row["task_state"] == "failed"
    assert job_row["verification_status"] == "FAIL"
    assert "finance or owner" in str(job_row["failure_reason"])
    assert parse_item["task_state"] == "failed"
    assert checker_item["task_state"] == "pending"
    assert work_item_rows == []
    assert transaction_rows == []
    assert _source_intake_job_rows("file_worker_stmt_1") == []
    assert _check_result_rows(job_id) == []
    assert any(row["event_type"] == "failed" for row in notification_rows)
    assert all(row["next_action"] is None for row in notification_rows)

    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    assert "BANK_STATEMENT_ROLE_FORBIDDEN" in str(bridge_rows[0]["summary"])


def test_worker_processes_queued_bank_statement_job_from_persisted_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_processes_queued_bank_statement_job_from_persisted_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload={
                "message": "parsed 2 transaction rows with no checker warnings",
                "source_file": {
                    "source_file_id": "file_worker_stmt_1",
                    "resolver": "context.metadata.source_file",
                    "detected_format": "csv",
                    "file_name": "bank_statement.csv",
                    "mime_type": "text/csv",
                },
                "raw_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                    },
                    {
                        "transaction_date": "2026-03-11",
                        "description": "Client refund",
                        "amount": 180.00,
                        "currency": "EUR",
                        "counterparty": "Client Demo",
                        "reference": "RFND-001",
                    },
                ],
                "normalized_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                        "original_currency_amount": "EUR -120.50",
                    },
                    {
                        "transaction_date": "2026-03-11",
                        "description": "Client refund",
                        "amount": 180.00,
                        "currency": "EUR",
                        "counterparty": "Client Demo",
                        "reference": "RFND-001",
                        "original_currency_amount": "EUR 180.00",
                    },
                ],
                "checker": {
                    "status": "PASS",
                    "reason_codes": [],
                    "required_action_type": None,
                    "failure_type": None,
                    "summary": "parsed 2 transaction rows with no checker warnings",
                },
            },
        ),
    ), patch(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job() is True

    summary = get_bank_statement_task(
        auth_context=_build_auth_context(),
        job_id=job_id,
    )
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    assert (
        count_bank_statement_candidate_records(
            company_id="company_demo",
            source_file_id="file_worker_stmt_1",
        )
        == 1
    )
    check_rows = _check_result_rows(job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "bank_statement_parse_checker"
    assert check_rows[0]["status"] == "PASS"
    assert check_rows[0]["reason_code"] is None
    assert check_rows[0]["summary"] == "parsed 2 transaction rows with no checker warnings"
    assert check_rows[0]["checked_version"] == 1
    assert check_rows[0]["details_json"] == {
        "failure_type": None,
        "reason_codes": [],
        "required_action_type": None,
        "source_file_id": "file_worker_stmt_1",
        "blocker_surface": None,
        "recommended_action": None,
        "reason_code": None,
        "reason_message": "parsed 2 transaction rows with no checker warnings",
    }


def test_worker_emits_debug_logs_for_key_bank_statement_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_emits_debug_logs_for_key_bank_statement_stages
    确认 worker 和 processing 在 DEBUG 级别下会输出关键阶段日志，
    便于排查卡在 runtime、tool、checker/verifier，还是正式落库 / 下游 intake。
    """

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    caplog.set_level(logging.DEBUG, logger="keeya_worker")
    caplog.set_level(logging.DEBUG, logger="keeya_api")

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload={
                "message": "parsed 2 transaction rows with no checker warnings",
                "source_file": {
                    "source_file_id": "file_worker_stmt_1",
                    "resolver": "context.metadata.source_file",
                    "detected_format": "csv",
                    "file_name": "bank_statement.csv",
                    "mime_type": "text/csv",
                },
                "raw_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                    },
                    {
                        "transaction_date": "2026-03-11",
                        "description": "Client refund",
                        "amount": 180.00,
                        "currency": "EUR",
                        "counterparty": "Client Demo",
                        "reference": "RFND-001",
                    },
                ],
                "normalized_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                        "original_currency_amount": "EUR -120.50",
                    },
                    {
                        "transaction_date": "2026-03-11",
                        "description": "Client refund",
                        "amount": 180.00,
                        "currency": "EUR",
                        "counterparty": "Client Demo",
                        "reference": "RFND-001",
                        "original_currency_amount": "EUR 180.00",
                    },
                ],
                "checker": {
                    "status": "PASS",
                    "reason_codes": [],
                    "required_action_type": None,
                    "failure_type": None,
                    "summary": "parsed 2 transaction rows with no checker warnings",
                },
            },
        ),
    ), patch(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    assert "bank_statement_worker_job_claimed" in caplog.text
    assert "bank_statement_worker_runtime_prepared" in caplog.text
    assert "bank_statement_worker_skill_result" in caplog.text
    assert "bank_statement_processing_decision_received" in caplog.text
    assert "bank_statement_processing_verifier_gate" in caplog.text
    assert "bank_statement_processing_persisted" in caplog.text
    assert "bank_statement_worker_job_applied" in caplog.text
    assert job_id in caplog.text
    assert "file_worker_stmt_1" in caplog.text


def test_bank_statement_worker_smoke_creates_prd09_intake_and_downstream_workers_consume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CSV 主通必须从真实 bank worker 走到 PRD09 下游 worker 可消费状态。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    from keeya_worker.runtime.bank_statement import process_queued_bank_statement_job

    with patch(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ):
        assert process_queued_bank_statement_job(job_id) is True

    summary = get_bank_statement_task(
        auth_context=_build_auth_context(),
        job_id=job_id,
    )
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    assert _formal_result_for_source("file_worker_stmt_1")["status"] == "persisted"
    with get_engine().begin() as connection:
        persisted_transaction_ids = (
            connection.execute(
                select(transactions.c.id)
                .where(transactions.c.source_file_id == "file_worker_stmt_1")
                .order_by(transactions.c.id.asc())
            )
            .scalars()
            .all()
        )
    assert len(persisted_transaction_ids) == 3

    downstream_jobs = _source_intake_job_rows("file_worker_stmt_1")
    assert [row["job_type"] for row in downstream_jobs] == [
        CLASSIFICATION_JOB_TYPE,
        RECONCILIATION_JOB_TYPE,
    ]
    assert {row["task_state"] for row in downstream_jobs} == {"queued"}
    assert {row["verification_status"] for row in downstream_jobs} == {"pending"}

    # 中文注释：worker 已经创建过 PRD09 source-intake 后，helper 重入只能复用既有
    # classification/reconciliation job，不能因为 raw/normalized 候选仍在记录中而再造下游任务。
    with get_engine().begin() as connection:
        reentered_intake = create_confirmed_bank_statement_prd09_intake(
            connection,
            company_id="company_demo",
            source_file_id="file_worker_stmt_1",
            job_id=job_id,
        )
    assert reentered_intake.accepted is True
    assert set(reentered_intake.downstream_job_ids) == {str(row["id"]) for row in downstream_jobs}
    assert len(_source_intake_job_rows("file_worker_stmt_1")) == 2

    from keeya_worker.runtime.classification import process_queued_classification_job

    with patch(
        "keeya_worker.runtime.classification.run_classification_batch",
        return_value=_classification_smoke_response(),
    ) as classification_service_mock, patch(
        "keeya_worker.runtime.classification.run_reconciliation_matching",
        return_value=_reconciliation_smoke_response(),
    ) as reconciliation_service_mock:
        worker_results = {
            str(row["job_type"]): process_queued_classification_job(str(row["id"]))
            for row in downstream_jobs
        }

    assert classification_service_mock.call_count == 1
    assert reconciliation_service_mock.call_count == 1
    classification_result = worker_results[CLASSIFICATION_JOB_TYPE]
    reconciliation_result = worker_results[RECONCILIATION_JOB_TYPE]
    assert classification_result is not None
    assert reconciliation_result is not None
    assert classification_result["verification_status"] == "PASS"
    assert reconciliation_result["verification_status"] == "PASS"

    completed_downstream_jobs = _source_intake_job_rows("file_worker_stmt_1")
    assert {row["task_state"] for row in completed_downstream_jobs} == {"succeeded"}
    assert {row["verification_status"] for row in completed_downstream_jobs} == {"PASS"}
    for row in completed_downstream_jobs:
        check_rows = _check_result_rows(str(row["id"]))
        assert len(check_rows) == 1
        assert check_rows[0]["status"] == "PASS"

    with get_engine().begin() as connection:
        reentered_after_downstream = create_confirmed_bank_statement_prd09_intake(
            connection,
            company_id="company_demo",
            source_file_id="file_worker_stmt_1",
            job_id=job_id,
        )
    assert reentered_after_downstream.accepted is True
    assert set(reentered_after_downstream.downstream_job_ids) == {
        str(row["id"]) for row in completed_downstream_jobs
    }
    assert len(_source_intake_job_rows("file_worker_stmt_1")) == 2


def test_bank_statement_worker_telemetry_attaches_chat_session_id_from_chat_link_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """银行流水 worker 新增的标准 telemetry 也必须接上 chat session。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    _create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )
    _insert_chat_link_event(
        database_url,
        job_id=job_id,
        source_file_id="file_worker_stmt_1",
        chat_session_id="web:desktop:finance-session",
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload={
                "message": "parsed 2 transaction rows with no checker warnings",
                "source_file": {
                    "source_file_id": "file_worker_stmt_1",
                    "resolver": "context.metadata.source_file",
                    "detected_format": "csv",
                    "file_name": "bank_statement.csv",
                    "mime_type": "text/csv",
                },
                "raw_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                    }
                ],
                "normalized_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                        "original_currency_amount": "EUR -120.50",
                    }
                ],
                "checker": {
                    "status": "PASS",
                    "reason_codes": [],
                    "required_action_type": None,
                    "failure_type": None,
                    "summary": "parsed 1 transaction row with no checker warnings",
                },
            },
        ),
    ), patch(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ), patch.object(bank_statement_runtime, "logger") as logger_mock:
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    telemetry_events = [
        call.args[1]
        for call in logger_mock.info.call_args_list
        if call.args and call.args[0] == "bank_statement_telemetry %s"
    ]
    assert [event["event_type"] for event in telemetry_events] == [
        "task.created",
        "task.state_changed",
        "prompt.requested",
        "prompt.completed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    assert {event["chat_session_id"] for event in telemetry_events} == {
        "web:desktop:finance-session"
    }
    assert all(event["job_id"] == job_id for event in telemetry_events)
    assert all("raw_rows" not in event for event in telemetry_events)
    assert all("file_text" not in event for event in telemetry_events)

    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "PASS" in bridge_summary
    assert "解析完成" in bridge_summary
    assert "识别到 1 条记录" in bridge_summary
    assert "正在解析中" not in bridge_summary
    with get_engine().begin() as connection:
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
    assert job_row["latest_message"] == bridge_summary


def test_worker_uses_store_duplicate_precheck_as_authoritative_action_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_uses_store_duplicate_precheck_as_authoritative_action_source
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    _seed_cross_file_duplicate_transactions()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload={
                "message": "parsed 2 transaction rows",
                "source_file": {
                    "source_file_id": "file_worker_stmt_1",
                    "resolver": "context.metadata.source_file",
                    "detected_format": "csv",
                    "file_name": "bank_statement.csv",
                    "mime_type": "text/csv",
                },
                "raw_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                    },
                    {
                        "transaction_date": "2026-03-11",
                        "description": "Orange invoice FAC-2026-03-002",
                        "amount": -88.00,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-03-002",
                    },
                ],
                "normalized_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                        "original_currency_amount": "EUR -120.50",
                    },
                    {
                        "transaction_date": "2026-03-11",
                        "description": "Orange invoice FAC-2026-03-002",
                        "amount": -88.00,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-03-002",
                        "original_currency_amount": "EUR -88.00",
                    },
                ],
                "checker": {
                    "verification_status": "WARN",
                    "required_action_type": None,
                    "checker_message": "possible duplicate import",
                    "reason_codes": ["ROW_COMPLETENESS_WARN"],
                    "failure_type": "review_required",
                },
            },
        ),
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=job_id)
    assert summary.task_state.value == "requires_user_action"
    assert summary.verification_status.value == "WARN"
    assert summary.required_action_type is not None
    assert summary.required_action_type.value == "resolve_duplicate"

    with get_engine().begin() as connection:
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).mappings().one()
        current_file_transactions = connection.execute(
            select(transactions.c.id).where(transactions.c.source_file_id == "file_worker_stmt_1")
        ).all()
        notification_rows = connection.execute(
            select(notifications.c.event_type)
            .where(notifications.c.job_id == job_id)
            .order_by(notifications.c.created_at)
        ).all()
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()

    assert checker_item["blocked_action_type"] == "resolve_duplicate"
    assert work_item_row["required_action_type"] == "resolve_duplicate"
    assert current_file_transactions == []
    assert [row[0] for row in notification_rows] == [
        "accepted",
        "requires_user_action",
        "requires_user_action",
    ]
    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert bridge_rows[0]["next_action"] == "resolve_duplicate"
    assert "WARN" in bridge_summary
    assert "ROW_COMPLETENESS_WARN" in bridge_summary
    assert "已登记到 Pending" in bridge_summary
    assert "请前往 Pending 处理后重试" in bridge_summary
    assert job_row["latest_message"] == bridge_summary
    check_rows = _check_result_rows(job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "bank_statement_parse_checker"
    assert check_rows[0]["status"] == "WARN"
    assert check_rows[0]["reason_code"] == "ROW_COMPLETENESS_WARN"
    assert check_rows[0]["summary"] == "possible duplicate import"
    assert check_rows[0]["details_json"] == {
        "failure_type": "review_required",
        "reason_codes": ["ROW_COMPLETENESS_WARN"],
        "required_action_type": "resolve_duplicate",
        "source_file_id": "file_worker_stmt_1",
        "blocker_surface": "checker",
        "recommended_action": "retry_after_fix",
        "reason_code": "ROW_COMPLETENESS_WARN",
        "reason_message": "possible duplicate import",
    }


def test_worker_promotes_fail_mark_invalid_checker_signal_to_requires_user_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_promotes_fail_mark_invalid_checker_signal_to_requires_user_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    _create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_invalid_1",
        file_name="statement.pdf",
        mime_type="application/pdf",
        file_text=_read_fixture("bank_statement_scanned_pdf.txt"),
    )
    _insert_chat_link_event(
        database_url,
        job_id=job_id,
        source_file_id="file_worker_invalid_1",
        chat_session_id="web:desktop:finance-session",
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload={
                "message": "statement is invalid and must be discarded",
                "source_file": {
                    "source_file_id": "file_worker_invalid_1",
                    "resolver": "context.metadata.source_file",
                    "detected_format": "pdf",
                    "file_name": "statement.pdf",
                    "mime_type": "application/pdf",
                },
                "raw_rows": [],
                "normalized_rows": [],
                "checker": {
                    "verification_status": "FAIL",
                    "required_action_type": "mark_invalid",
                    "checker_message": "statement is invalid and must be discarded",
                    "reason_codes": ["SCANNED_PDF_DETECTED"],
                    "failure_type": "file_quality",
                },
            },
        ),
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=job_id)
    assert summary.task_state.value == "requires_user_action"
    assert summary.verification_status.value == "FAIL"
    assert summary.required_action_type is not None
    assert summary.required_action_type.value == "mark_invalid"

    with get_engine().begin() as connection:
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).mappings().one()
        current_file_transactions = connection.execute(
            select(transactions.c.id).where(
                transactions.c.source_file_id == "file_worker_invalid_1"
            )
        ).all()

    assert checker_item["blocked_action_type"] == "mark_invalid"
    assert work_item_row["required_action_type"] == "mark_invalid"
    assert current_file_transactions == []
    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "FAIL" in bridge_summary
    assert "SCANNED_PDF_DETECTED" in bridge_summary
    assert "扫描件" in bridge_summary
    assert "可读文本层" in bridge_summary
    assert "OCR 回退" not in bridge_summary
    assert "电子版银行流水 PDF、CSV 或 OFX" in bridge_summary


def test_worker_creates_pending_work_item_when_verifier_blocks_bank_statement_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    复现 checker PASS 但 verifier gate 阻断写 transactions 的场景。
    若失败通常说明 worker 仍把用户导向空 Pending，或阻断时误写正式交易。
    """

    database_url = _bootstrap_runtime_db(tmp_path)
    _create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )
    _insert_chat_link_event(
        database_url,
        job_id=job_id,
        source_file_id="file_worker_stmt_1",
        chat_session_id="web:desktop:finance-session",
    )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    verifier_block = SyncVerifierGateDecision(
        allow_write=False,
        verification_status=VerificationStatus.WARN,
        reason_codes=("verifier_provider_timeout",),
        degraded=True,
        provider_error_code="verifier_provider_timeout",
        human_review_required=True,
        evidence={
            "reason_code": "verifier_provider_timeout",
            "blocker_surface": "verifier",
            "recommended_action": "contact_admin",
            "summary": (
                "Verifier provider unavailable; configure Verifier before writing transactions."
            ),
            "provider_error_code": "verifier_provider_timeout",
            "degraded": True,
        },
    )

    with patch.object(
        bank_statement_runtime,
        "dispatch_tool_call",
        return_value=SkillResult(
            skill="ingestion",
            action="parse_bank_statement",
            status="succeeded",
            payload={
                "message": "statement parsed",
                "source_file": {
                    "source_file_id": "file_worker_stmt_1",
                    "file_name": "statement.csv",
                    "mime_type": "text/csv",
                },
                "raw_rows": [],
                "normalized_rows": [
                    {
                        "transaction_date": "2026-03-10",
                        "description": "Orange invoice FAC-2026-001",
                        "amount": -120.50,
                        "currency": "EUR",
                        "counterparty": "Orange Business",
                        "reference": "FAC-2026-001",
                        "original_currency_amount": "EUR -120.50",
                    }
                ],
                "checker": {
                    "verification_status": "PASS",
                    "required_action_type": None,
                    "checker_message": "statement parsed",
                    "reason_codes": ["bank_statement_checker_passed"],
                    "failure_type": None,
                },
            },
        ),
    ), patch(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        return_value=verifier_block,
    ):
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=job_id)
    assert summary.task_state is TaskState.REQUIRES_USER_ACTION
    assert summary.verification_status is VerificationStatus.WARN
    assert summary.required_action_type is None
    assert summary.action_token is None

    with get_engine().begin() as connection:
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).mappings().one()
        current_file_transactions = connection.execute(
            select(transactions.c.id).where(transactions.c.source_file_id == "file_worker_stmt_1")
        ).all()
        notification_rows = (
            connection.execute(
                select(notifications)
                .where(
                    notifications.c.job_id == job_id,
                    notifications.c.event_type == "requires_user_action",
                )
                .order_by(notifications.c.message_version.asc())
            )
            .mappings()
            .all()
        )

    assert job_row["task_state"] == "requires_user_action"
    assert json.loads(str(job_row["failure_reason"]))["business_result_generated"] is False
    assert checker_item["task_state"] == "requires_user_action"
    assert checker_item["blocked_action_type"] is None
    assert checker_item["action_token"] is None
    assert checker_item["action_expires_at"] is None
    assert work_item_row["required_action_type"] is None
    assert work_item_row["object_id"] == "file_worker_stmt_1"
    assert any(row["next_action"] == "open_task_detail" for row in notification_rows)
    assert all(row["next_action"] != "upload_missing_file" for row in notification_rows)
    assert current_file_transactions == []
    assert _source_intake_job_rows("file_worker_stmt_1") == []
    formal_result = _formal_result_for_source("file_worker_stmt_1")
    assert formal_result["status"] == "blocked_by_verifier"
    assert formal_result["business_result_generated"] is False
    assert formal_result["transaction_ids"] == []

    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "已登记到 Pending" in bridge_summary
    assert str(work_item_row["id"]) in bridge_summary

    check_rows = _check_result_rows(job_id)
    latest_details = check_rows[-1]["details_json"]
    assert latest_details["blocker_surface"] == "verifier"
    assert latest_details["recommended_action"] == "contact_admin"
    assert latest_details["source_file_id"] == "file_worker_stmt_1"
    assert latest_details["provider_error_code"] == "verifier_provider_timeout"
    assert latest_details["degraded"] is True
    assert latest_details["business_result_generated"] is False
    assert latest_details["required_action_type"] is None
    assert latest_details["next_action"] == "open_task_detail"


def test_worker_skips_bank_statement_job_with_active_running_lease(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_skips_bank_statement_job_with_active_running_lease
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )
    running_job = mark_bank_statement_job_running(job_id)

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call") as dispatch_mock:
        assert bank_statement_runtime.process_queued_bank_statement_job(running_job.job_id) is False

    dispatch_mock.assert_not_called()


def test_worker_recovers_bank_statement_job_when_snapshot_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_recovers_bank_statement_job_when_snapshot_is_missing
    确认 worker 重试侧缺少 source snapshot 时进入 upload_missing_file 可恢复路径。
    若失败通常说明 storage blocker 没有被转换成 Pending 待办。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(bank_statement_parse_records)
            .where(
                bank_statement_parse_records.c.company_id == "company_demo",
                bank_statement_parse_records.c.source_file_id == "file_worker_stmt_1",
            )
            .values(source_file_json=None)
        )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call") as dispatch_mock:
        assert bank_statement_runtime.process_queued_bank_statement_job(job_id) is True

    dispatch_mock.assert_not_called()

    summary = get_bank_statement_task(
        auth_context=_build_auth_context(),
        job_id=job_id,
    )
    assert summary.task_state.value == "requires_user_action"
    assert summary.verification_status.value == "FAIL"
    assert summary.required_action_type is not None
    assert summary.required_action_type.value == "upload_missing_file"
    assert (
        count_bank_statement_candidate_records(
            company_id="company_demo",
            source_file_id="file_worker_stmt_1",
        )
        == 0
    )

    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == job_id)
        ).mappings().one()
        assert job_row["failure_reason"] is None
        assert job_row["required_actor_role"] == "finance"
        parse_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "parse_statement",
            )
        ).mappings().one()
        checker_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == job_id,
                job_items.c.item_key == "run_checker",
            )
        ).mappings().one()
        work_item_row = connection.execute(
            select(work_items).where(
                work_items.c.job_id == job_id,
                work_items.c.closed_at.is_(None),
            )
        ).mappings().one()
        notification_rows = (
            connection.execute(
                select(notifications).where(
                    notifications.c.job_id == job_id,
                    notifications.c.event_type == "requires_user_action",
                )
            )
            .mappings()
            .all()
        )
        transaction_rows = connection.execute(
            select(transactions.c.id).where(
                transactions.c.source_file_id == "file_worker_stmt_1"
            )
        ).all()
        assert parse_item["task_state"] == "succeeded"
        assert checker_item["task_state"] == "requires_user_action"
        assert checker_item["blocked_action_type"] == "upload_missing_file"
        assert work_item_row["required_action_type"] == "upload_missing_file"
        assert work_item_row["object_id"] == "file_worker_stmt_1"
        assert any(row["next_action"] == "upload_missing_file" for row in notification_rows)
        assert transaction_rows == []

    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "STORAGE_OBJECT_MISSING" in bridge_summary

    check_rows = _check_result_rows(job_id)
    assert check_rows[-1]["reason_code"] == "STORAGE_OBJECT_MISSING"
    assert check_rows[-1]["details_json"]["blocker_surface"] == "storage"
    assert check_rows[-1]["details_json"]["recommended_action"] == "retry_after_fix"
    assert check_rows[-1]["details_json"]["source_file_id"] == "file_worker_stmt_1"
    assert check_rows[-1]["details_json"]["job_id"] == job_id


def test_worker_fails_job_when_storage_blocker_work_item_creation_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """storage blocker 待办写入失败时，worker 必须失败而不是导向空 Pending。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    _create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    job_id = _submit_parse_job(
        source_file_id="file_worker_stmt_1",
        file_name="bank_statement.csv",
        mime_type="text/csv",
        file_text=_read_fixture("bank_statement_pass.csv"),
    )
    _insert_chat_link_event(
        database_url,
        job_id=job_id,
        source_file_id="file_worker_stmt_1",
        chat_session_id="web:desktop:finance-session",
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(bank_statement_parse_records)
            .where(
                bank_statement_parse_records.c.company_id == "company_demo",
                bank_statement_parse_records.c.source_file_id == "file_worker_stmt_1",
            )
            .values(source_file_json=None)
        )

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(
        bank_statement_runtime,
        "apply_bank_statement_source_file_blocker",
        side_effect=RuntimeError("work_item insert failed"),
    ), patch.object(bank_statement_runtime, "dispatch_tool_call") as dispatch_mock:
        with pytest.raises(RuntimeError, match="work_item insert failed"):
            bank_statement_runtime.process_queued_bank_statement_job(job_id)

    dispatch_mock.assert_not_called()
    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == job_id)
        ).mappings().one()
        work_item_rows = connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).mappings().all()
    engine.dispose()

    assert job_row["task_state"] == "failed"
    assert "复核服务不可用，未写入交易" in str(job_row["failure_reason"])
    assert "work_item insert failed" in str(job_row["failure_reason"])
    assert work_item_rows == []
    bridge_rows = _finalizer_notification_rows(job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "复核服务不可用" in bridge_summary
    assert "Pending" not in bridge_summary
