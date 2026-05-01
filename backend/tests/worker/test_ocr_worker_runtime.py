from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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

from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.config import MODEL_TOKEN_COST_USD_PER_1M, ModelTokenCostUsdPer1M
from keeya_api.infra.database import reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from keeya_api.infra.ocr_task_store import (
    create_ocr_submission,
    get_ocr_task_summary,
    mark_job_running,
    request_job_cancel,
)
from keeya_domain import SourceChannel, VerificationStatus
from keeya_skills.result import SkillResult
from migrations.schema import (
    audit_logs,
    companies,
    invoices,
    job_check_results,
    job_items,
    jobs,
    metadata,
    notifications,
    source_files,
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


class PassingVerifierProvider:
    # 中文注释：OCR happy-path 测试显式注入通过的独立 verifier，
    # 避免默认 live 但测试环境未配置 provider key 时把旧成功路径降级成待复核。
    def run_agent(self, **_: object) -> dict[str, object]:
        return {
            "status": "PASS",
            "reason_code": "verifier_passed",
            "summary": "Verifier accepted the OCR result.",
            "suggested_action": "none",
            "conflict_detected": False,
            "evidence_refs": [],
        }


def _allowing_verifier_gate() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
        allow_write=True,
        verification_status=VerificationStatus.PASS,
        reason_codes=("verifier_gate_passed",),
        degraded=False,
        provider_error_code=None,
        human_review_required=False,
        evidence={"summary": "Verifier gate passed"},
    )


def _bootstrap_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'ocr_task_runtime_worker.db'}"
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
            source_files.insert(),
            [
                {
                    "id": "file_warn_worker",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_warn_worker.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-warn-worker",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_fail_worker",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_fail_worker.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-fail-worker",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_ambiguous_worker",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_ambiguous_worker.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-ambiguous-worker",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _submit_parse_job(
    *,
    source_file_id: str,
    source_channel: str,
    actor_id: str,
) -> None:
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id=source_file_id,
        source_channel=SourceChannel(source_channel),
        initiator_id=actor_id,
    )
    assert submission.task_state.value == "queued"


def _check_result_rows(database_url: str, job_id: str) -> list[dict[str, object]]:
    engine = create_engine(database_url)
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
                    "intent": "invoice_ocr",
                },
            )
        )
    engine.dispose()


def _finalizer_notification_rows(
    database_url: str,
    *,
    job_id: str,
) -> list[dict[str, object]]:
    engine = create_engine(database_url)
    with engine.begin() as connection:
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
    engine.dispose()
    return [dict(row) for row in rows]


def _register_test_model_cost(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    # 中文注释：这些 verifier 测试使用的是专用假模型名。telemetry 成本计算
    # 必须 fail-closed，所以测试需要显式登记单价，避免把成本 manifest 缺失误判为
    # OCR runtime 行为失败。
    monkeypatch.setitem(
        MODEL_TOKEN_COST_USD_PER_1M,
        model,
        ModelTokenCostUsdPer1M(
            input_usd=Decimal("1.00"),
            output_usd=Decimal("5.00"),
        ),
    )


def test_later_same_checksum_job_cannot_write_formal_ocr_result_or_success_notification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_later_same_checksum_job_cannot_write_formal_ocr_result_or_success_notification
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    canonical = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    later = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_ambiguous_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    assert canonical.job_id != later.job_id

    engine = create_engine(database_url)
    with engine.begin() as connection:
        canonical_checksum = connection.execute(
            select(source_files.c.checksum).where(source_files.c.id == "file_warn_worker")
        ).scalar_one()
        connection.execute(
            update(source_files)
            .where(source_files.c.id == "file_ambiguous_worker")
            .values(checksum=canonical_checksum)
        )
    engine.dispose()

    pass_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload={
            "message": "OCR completed",
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_number": "INV-RUNTIME-1",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            "confirmed_values": {
                "supplier_name": "Prompt Confirmed Supplier",
                "invoice_date": "2026-05-01",
                "amount_ttc": 999.99,
                "currency": "USD",
            },
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
                "reason_codes": [],
            },
        },
    )
    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=pass_result,
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job(later.job_id) is True

    engine = create_engine(database_url)
    with engine.begin() as connection:
        ocr_invoice_records.metadata.create_all(bind=connection, checkfirst=True)
        later_job = connection.execute(
            select(jobs).where(jobs.c.id == later.job_id)
        ).mappings().one()
        invoice_rows = connection.execute(
            select(invoices).where(invoices.c.source_file_id == "file_ambiguous_worker")
        ).mappings().all()
        record_rows = connection.execute(
            select(ocr_invoice_records).where(
                ocr_invoice_records.c.source_file_id == "file_ambiguous_worker"
            )
        ).mappings().all()
        downstream_rows = connection.execute(
            select(jobs).where(
                jobs.c.business_ref_id == "file_ambiguous_worker",
                jobs.c.job_type.in_(["classification", "reconciliation"]),
            )
        ).mappings().all()
        notification_events = [
            row["event_type"]
            for row in connection.execute(
                select(notifications.c.event_type)
                .where(notifications.c.job_id == later.job_id)
                .order_by(notifications.c.created_at)
            ).mappings().all()
        ]
        task_states = {
            row["task_state"]
            for row in connection.execute(select(jobs.c.task_state)).mappings().all()
        }
    engine.dispose()

    assert later_job["task_state"] == "failed"
    assert later_job["failure_reason"] == "ocr_checksum_canonical_conflict"
    assert invoice_rows == []
    assert record_rows == []
    assert downstream_rows == []
    assert notification_events == ["accepted", "failed", "failed"]
    finalizer_rows = _finalizer_notification_rows(database_url, job_id=later.job_id)
    assert len(finalizer_rows) == 1
    assert "PASS" not in str(finalizer_rows[0]["summary"])
    assert "requires_review" not in task_states
    assert _check_result_rows(database_url, later.job_id) == []


def test_same_checksum_job_can_write_result_for_different_uploader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_same_checksum_job_can_write_result_for_different_uploader
    确认不同上传人重复上传同一张发票时，后上传人的 OCR job 可以写入自己的
    source_file evidence，避免报销草稿一直停留在 OCR 处理中。
    若失败通常说明 canonical owner 又跨 uploader 锁住了新凭证。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    canonical = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        canonical_checksum = connection.execute(
            select(source_files.c.checksum).where(source_files.c.id == "file_warn_worker")
        ).scalar_one()
        connection.execute(
            update(source_files)
            .where(source_files.c.id == "file_ambiguous_worker")
            .values(
                checksum=canonical_checksum,
                uploader_id="user_employee_1",
            )
        )
    engine.dispose()

    later = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_ambiguous_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_employee_1",
    )
    assert canonical.job_id != later.job_id

    pass_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload={
            "message": "OCR completed",
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_number": "INV-RUNTIME-1",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
                "reason_codes": [],
            },
        },
    )
    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=pass_result,
    ), patch(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job(later.job_id) is True

    engine = create_engine(database_url)
    with engine.begin() as connection:
        ocr_invoice_records.metadata.create_all(bind=connection, checkfirst=True)
        later_job = connection.execute(
            select(jobs).where(jobs.c.id == later.job_id)
        ).mappings().one()
        invoice_rows = connection.execute(
            select(invoices).where(invoices.c.source_file_id == "file_ambiguous_worker")
        ).mappings().all()
        record_rows = connection.execute(
            select(ocr_invoice_records).where(
                ocr_invoice_records.c.source_file_id == "file_ambiguous_worker"
            )
        ).mappings().all()
    engine.dispose()

    assert later_job["task_state"] == "succeeded"
    assert later_job["failure_reason"] is None
    assert len(invoice_rows) == 1
    assert len(record_rows) == 1
    assert record_rows[0]["override_by"] == "system:ocr_runtime"


def test_worker_records_warn_result_for_approval_confirmation_without_pending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_records_warn_result_for_approval_confirmation_without_pending
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_warn_worker",
        source_channel="desktop",
        actor_id="user_finance_1",
    )

    warn_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload={
            "message": "finance review required",
            "checker": {
                "verification_status": "WARN",
                "required_action_type": "confirm_fields",
                "checker_message": "Finance confirmation required",
                "reason_codes": ["legal_risk:siret_missing"],
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=warn_result,
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        process_queued_ocr_job()

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "succeeded"
        assert job_row["verification_status"] == "WARN"
        assert job_row["required_actor_role"] is None
        assert job_row["required_actor_ref"] is None

        checker_item = connection.execute(
            select(job_items)
            .where(job_items.c.job_id == job_row["id"], job_items.c.item_key == "run_checker")
        ).mappings().one()
        assert checker_item["task_state"] == "succeeded"
        assert checker_item["blocked_action_type"] is None
        assert checker_item["job_version"] == job_row["job_version"]
        assert checker_item["action_expires_at"] is None

        assert connection.execute(select(work_items)).mappings().all() == []

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["verification_status"] == "WARN"
        assert invoice_row["confirmation_status"] == "pending_review"

        notification_rows = connection.execute(select(notifications)).mappings().all()
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "completed_with_warning",
            "completed_with_warning",
        ]

        audit_actions = [
            row["action"]
            for row in connection.execute(select(audit_logs)).mappings().all()
        ]
        assert audit_actions == ["job.created", "job.completed"]
        job_id = str(job_row["id"])
    engine.dispose()
    reset_engine_cache()

    check_rows = _check_result_rows(database_url, job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "invoice_parse_checker"
    assert check_rows[0]["status"] == "WARN"
    assert check_rows[0]["reason_code"] == "legal_risk:siret_missing"
    assert check_rows[0]["summary"] == "Finance confirmation required"
    assert check_rows[0]["checked_version"] == 1
    assert check_rows[0]["details_json"] == {
        "failure_type": None,
        "reason_codes": ["legal_risk:siret_missing"],
        "required_action_type": "confirm_fields",
        "source_file_id": "file_warn_worker",
        "verifier_gate": None,
        "blocker_surface": "checker",
        "recommended_action": "retry_after_fix",
        "reason_code": "legal_risk:siret_missing",
        "reason_message": "Finance confirmation required",
    }


def test_worker_fails_invalid_result_without_pending_work_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_fails_invalid_result_without_pending_work_item
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_fail_worker",
        source_channel="team_bot",
        actor_id="user_employee_1",
    )

    fail_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload={
            "message": "document is not a formal invoice",
            "checker": {
                "verification_status": "FAIL",
                "required_action_type": "mark_invalid",
                "checker_message": "Document must be marked invalid",
                "reason_codes": ["non_formal_document"],
                "failure_type": "non_formal_document",
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=fail_result,
    ), patch("keeya_worker.runtime.ocr.logger") as logger_mock:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        process_queued_ocr_job()

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "failed"
        assert job_row["verification_status"] == "FAIL"
        # OCR 失败不再转交 Pending；用户需要在审批单确认页替换或移除材料。
        assert job_row["required_actor_role"] is None
        assert job_row["required_actor_ref"] is None

        checker_item = connection.execute(
            select(job_items)
            .where(job_items.c.job_id == job_row["id"], job_items.c.item_key == "run_checker")
        ).mappings().one()
        assert checker_item["task_state"] == "failed"
        assert checker_item["blocked_action_type"] is None
        assert checker_item["job_version"] == job_row["job_version"]
        assert checker_item["action_expires_at"] is None

        assert connection.execute(select(work_items)).mappings().all() == []

        assert connection.execute(select(invoices)).mappings().all() == []

        notification_rows = connection.execute(select(notifications)).mappings().all()
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "failed",
            "failed",
        ]
        job_id = str(job_row["id"])

    worker_verification_events = [
        call.args[1]
        for call in logger_mock.info.call_args_list
        if call.args
        and call.args[0] == "ocr_worker_event %s"
        and call.args[1]["event_type"] == "verification.completed"
    ]
    assert len(worker_verification_events) == 1
    assert worker_verification_events[0]["reason_codes"] == ["non_formal_document"]
    assert worker_verification_events[0]["required_action_type"] == "mark_invalid"
    assert worker_verification_events[0]["failure_type"] == "non_formal_document"

    telemetry_events = [
        call.args[1]
        for call in logger_mock.info.call_args_list
        if call.args and call.args[0] == "ocr_telemetry %s"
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
    verification_event = next(
        event for event in telemetry_events if event["event_type"] == "verification.completed"
    )
    assert verification_event["reason_codes"] == ["non_formal_document"]
    assert verification_event["required_action_type"] == "mark_invalid"
    assert verification_event["failure_type"] == "non_formal_document"
    engine.dispose()
    reset_engine_cache()

    check_rows = _check_result_rows(database_url, job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["checker_name"] == "invoice_parse_checker"
    assert check_rows[0]["status"] == "FAIL"
    assert check_rows[0]["reason_code"] == "non_formal_document"
    assert check_rows[0]["summary"] == "Document must be marked invalid"
    assert check_rows[0]["details_json"] == {
        "failure_type": "non_formal_document",
        "reason_codes": ["non_formal_document"],
        "required_action_type": "mark_invalid",
        "source_file_id": "file_fail_worker",
        "verifier_gate": None,
        "blocker_surface": "checker",
        "recommended_action": "mark_invalid",
        "reason_code": "non_formal_document",
        "reason_message": "Document must be marked invalid",
    }


def test_ocr_worker_telemetry_attaches_chat_session_id_from_chat_link_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker 只把 chat_session_id 作为 telemetry 关联字段追加。

    测试先在既有 telemetry 表中写入 chat_link_event，再运行正式 OCR worker；
    断言只检查已生成的 `ocr_telemetry` payload 被补充关联字段，不改变事件序列。
    """

    database_url = _bootstrap_runtime_db(tmp_path)
    _create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    _insert_chat_link_event(
        database_url,
        job_id=submission.job_id,
        source_file_id="file_warn_worker",
        chat_session_id="web:desktop:finance-session",
    )
    pass_result = SkillResult(
        skill="ocr",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "OCR completed",
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_number": "INV-RUNTIME-1",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            "confirmed_values": {
                "supplier_name": "Prompt Confirmed Supplier",
                "invoice_date": "2026-05-01",
                "amount_ttc": 999.99,
                "currency": "USD",
            },
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
                "reason_codes": [],
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=pass_result,
    ), patch(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ), patch("keeya_worker.runtime.ocr.logger") as logger_mock:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert (
            process_queued_ocr_job(
                submission.job_id,
                verifier_provider=PassingVerifierProvider(),
            )
            is True
        )

    telemetry_events = [
        call.args[1]
        for call in logger_mock.info.call_args_list
        if call.args and call.args[0] == "ocr_telemetry %s"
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
    assert all(event["job_id"] == submission.job_id for event in telemetry_events)

    bridge_rows = _finalizer_notification_rows(database_url, job_id=submission.job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "PASS" in bridge_summary
    assert "解析完成" in bridge_summary
    assert "识别到 1 条记录" in bridge_summary
    assert "正在解析中" not in bridge_summary

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == submission.job_id)
        ).mappings().one()
        record_row = connection.execute(
            select(ocr_invoice_records).where(
                ocr_invoice_records.c.source_file_id == "file_warn_worker"
            )
        ).mappings().one()
    engine.dispose()
    assert job_row["latest_message"] == bridge_summary
    # 中文注释：worker 只把 parse payload 的 normalized_values 交给 runtime promotion。
    # 即使 prompt/provider 夹带 confirmed_values，也不能直接写正式确认层。
    confirmed_fields_json = record_row["confirmed_fields_json"]
    confirmed_fields = (
        dict(confirmed_fields_json)
        if isinstance(confirmed_fields_json, Mapping)
        else json.loads(str(confirmed_fields_json))
    )
    assert confirmed_fields == {
        "supplier_name": "ACME",
        "invoice_number": "INV-RUNTIME-1",
        "invoice_date": "2026-04-01",
        "amount_ttc": 120.5,
        "currency": "EUR",
    }
    assert record_row["override_by"] == "system:ocr_runtime"


@pytest.mark.parametrize(
    "supplier_reason_code",
    ["missing_supplier_name", "missing_core_fields:supplier_name"],
)
def test_ocr_worker_writes_missing_supplier_bridge_message_for_chat_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    supplier_reason_code: str,
) -> None:
    database_url = _bootstrap_runtime_db(tmp_path)
    _create_telemetry_table(database_url)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    _insert_chat_link_event(
        database_url,
        job_id=submission.job_id,
        source_file_id="file_warn_worker",
        chat_session_id="web:desktop:finance-session",
    )
    missing_supplier_result = SkillResult(
        skill="ocr",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "missing supplier name",
            "raw_values": {"invoice_date": "2026-04-01", "amount_ttc": 120.5},
            "normalized_values": {"invoice_date": "2026-04-01", "amount_ttc": 120.5},
            "checker": {
                "verification_status": "FAIL",
                "required_action_type": "confirm_fields",
                "checker_message": "missing supplier name",
                "reason_codes": [supplier_reason_code],
                "failure_type": "missing_core_fields",
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=missing_supplier_result,
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job(submission.job_id) is True

    bridge_rows = _finalizer_notification_rows(database_url, job_id=submission.job_id)
    assert len(bridge_rows) == 1
    bridge_summary = str(bridge_rows[0]["summary"])
    assert "FAIL" in bridge_summary
    assert supplier_reason_code in bridge_summary
    assert "Pending" not in bridge_summary
    assert "审批单确认页" in bridge_summary
    assert "替换为更清晰的正式凭证，或移除该材料" in bridge_summary


def test_ocr_worker_finalizer_exception_does_not_block_state_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    pass_result = SkillResult(
        skill="ocr",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "OCR completed",
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "confirmed_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
                "reason_codes": [],
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=pass_result,
    ), patch(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ), patch(
        "keeya_worker.runtime.ocr.finalize_ingestion_chat",
        side_effect=RuntimeError("finalizer unavailable"),
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert (
            process_queued_ocr_job(
                submission.job_id,
                verifier_provider=PassingVerifierProvider(),
            )
            is True
        )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == submission.job_id)
        ).mappings().one()
        check_rows = connection.execute(
            select(job_check_results).where(job_check_results.c.job_id == submission.job_id)
        ).mappings().all()
    engine.dispose()
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"
    assert len(check_rows) == 1


def test_ocr_worker_refreshes_team_bot_approval_card_after_ocr_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 来源 OCR 完成后，应触发审批草稿卡回刷，而不是只写 chat finalizer。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_fail_worker",
        source_channel=SourceChannel.TEAM_BOT,
        initiator_id="user_employee_1",
    )
    refresh_calls: list[dict[str, object]] = []
    pass_result = SkillResult(
        skill="ocr",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "OCR completed",
            "raw_values": {"supplier_name": "ACME"},
            "normalized_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "confirmed_values": {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
                "reason_codes": [],
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=pass_result,
    ), patch(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        return_value=_allowing_verifier_gate(),
    ), patch(
        "keeya_worker.runtime.ocr.refresh_team_bot_approval_cards_for_source_file",
        side_effect=lambda **payload: refresh_calls.append(dict(payload)),
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert (
            process_queued_ocr_job(
                submission.job_id,
                verifier_provider=PassingVerifierProvider(),
            )
            is True
        )

    assert refresh_calls == [
        {
            "company_id": "company_demo",
            "source_file_id": "file_fail_worker",
        }
    ]


def test_worker_records_verifier_agent_for_amount_ambiguity_without_downgrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_records_verifier_agent_for_amount_ambiguity_without_downgrade
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    from keeya_api.application.verifier.models import (
        VerifierAgentProfile,
        VerifierEvidenceBundle,
    )

    class CapturingVerifierProvider:
        def __init__(self) -> None:
            self.calls: list[tuple[VerifierAgentProfile, VerifierEvidenceBundle]] = []

        def run_agent(
            self,
            *,
            profile: VerifierAgentProfile,
            evidence: VerifierEvidenceBundle,
        ) -> dict[str, object]:
            self.calls.append((profile, evidence))
            return {
                "status": "PASS",
                "reason_code": "verifier_amounts_look_consistent",
                "summary": "Verifier did not find an amount conflict.",
                "suggested_action": "none",
                "conflict_detected": True,
                "evidence_refs": ["extracted_fields.amount_ttc"],
                "_provider_metadata": {
                    "latency_ms": 87,
                    "token_in": 450,
                    "token_out": 64,
                    "provider_error_code": None,
                },
            }

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _register_test_model_cost(monkeypatch, "independent-verifier-model")
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_ambiguous_worker",
        source_channel="desktop",
        actor_id="user_finance_1",
    )

    ambiguous_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "amount fields conflict",
            "model_provider": "google",
            "model_version": "gemini-3.5-pro",
            "checker": {
                "verification_status": "FAIL",
                "required_action_type": "upload_missing_file",
                "checker_message": "Amount triangle mismatch must be reviewed",
                "reason_codes": ["amount_triangle_failed"],
                "failure_type": "amount_triangle_mismatch",
            },
            "normalized_values": {
                "supplier_name": "Vendor SAS",
                "invoice_date": "2026-04-16",
                "amount_ht": 100.0,
                "tva_amount": 20.0,
                "amount_ttc": 135.0,
            },
        },
    )
    provider = CapturingVerifierProvider()

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=ambiguous_result,
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        process_queued_ocr_job(verifier_provider=provider)

    assert len(provider.calls) == 1
    profile, evidence = provider.calls[0]
    assert profile.profile_name == "ocr_high_risk_v1"
    assert evidence.primary_model_family == "gemini"
    assert evidence.checker_reason_codes == ("amount_triangle_failed",)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "failed"
        assert job_row["verification_status"] == "FAIL"

        assert connection.execute(select(work_items)).mappings().all() == []
        assert connection.execute(select(invoices)).mappings().all() == []
        job_id = str(job_row["id"])
    engine.dispose()
    reset_engine_cache()

    check_rows = _check_result_rows(database_url, job_id)
    assert [row["checker_name"] for row in check_rows] == [
        "invoice_parse_checker",
        "verifier_agent:ocr_high_risk_v1",
    ]
    assert check_rows[0]["status"] == "FAIL"
    assert check_rows[1]["status"] == "FAIL"
    assert (
        check_rows[1]["reason_code"]
        == "verifier_conflict:deterministic_checker_more_severe"
    )
    details_json = check_rows[1]["details_json"]
    assert isinstance(details_json, Mapping)
    assert details_json["raw_verifier_output"] == {
        "status": "PASS",
        "reason_code": "verifier_amounts_look_consistent",
        "summary": "Verifier did not find an amount conflict.",
        "suggested_action": "none",
        "conflict_detected": True,
        "evidence_refs": ["extracted_fields.amount_ttc"],
        "_provider_metadata": {
            "latency_ms": 87,
            "token_in": 450,
            "token_out": 64,
            "provider_error_code": None,
        },
    }
    assert details_json["trigger_reason_code"] == "ocr_amount_ambiguity"
    assert details_json["latency_ms"] == 87
    assert details_json["token_in"] == 450
    assert details_json["token_out"] == 64
    assert details_json["provider_error_code"] is None
    assert details_json["primary_model_family_unknown"] is False
    assert details_json["resolved_from_checker_status"] == "FAIL"


def test_worker_records_verifier_unavailable_when_env_provider_is_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_records_verifier_unavailable_when_env_provider_is_disabled
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("VERIFIER_PROVIDER_MODE", "fake")
    monkeypatch.setenv("KEEYA_VERIFIER_ENABLED", "false")
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_ambiguous_worker",
        source_channel="desktop",
        actor_id="user_finance_1",
    )

    ambiguous_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "amount fields conflict",
            "checker": {
                "verification_status": "FAIL",
                "required_action_type": "upload_missing_file",
                "checker_message": "Amount triangle mismatch must be reviewed",
                "reason_codes": ["amount_triangle_failed"],
                "failure_type": "amount_triangle_mismatch",
            },
            "normalized_values": {
                "amount_ht": 100.0,
                "tva_amount": 20.0,
                "amount_ttc": 135.0,
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=ambiguous_result,
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        process_queued_ocr_job()

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_id = str(connection.execute(select(jobs.c.id)).scalar_one())
    engine.dispose()
    reset_engine_cache()

    check_rows = _check_result_rows(database_url, job_id)
    assert [row["checker_name"] for row in check_rows] == [
        "invoice_parse_checker",
        "verifier_agent:ocr_high_risk_v1",
    ]
    details_json = check_rows[1]["details_json"]
    assert isinstance(details_json, Mapping)
    assert check_rows[1]["status"] == "FAIL"
    assert details_json["provider_error_code"] == "verifier_unavailable"
    assert details_json["primary_model_family_unknown"] is True
    assert details_json["raw_verifier_output"] == {"error": "provider_not_configured"}


def test_worker_distinguishes_ocr_gemini_primary_and_verifier_anthropic_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """telemetry 表缺失时，也能从 runtime request 与 job_check_results 区分两类 provider。"""

    import httpx

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("VERIFIER_PROVIDER_MODE", "live")
    monkeypatch.setenv("KEEYA_VERIFIER_ENABLED", "true")
    monkeypatch.setenv("KEEYA_VERIFIER_PROVIDER", "anthropic_messages")
    monkeypatch.setenv("KEEYA_VERIFIER_MODEL", "claude-verifier-runtime")
    monkeypatch.setenv("KEEYA_VERIFIER_MODEL_FAMILY", "claude")
    monkeypatch.setenv("KEEYA_VERIFIER_API_KEY", "verifier-runtime-key")
    monkeypatch.setenv("KEEYA_VERIFIER_BASE_URL", "https://api.verifier-runtime.test")
    monkeypatch.setenv("KEEYA_VERIFIER_MAX_TOKENS", "321")
    _register_test_model_cost(monkeypatch, "claude-verifier-runtime")
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_ambiguous_worker",
        source_channel="desktop",
        actor_id="user_finance_1",
    )

    ambiguous_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="succeeded",
        payload={
            "message": "amount fields conflict",
            "model_provider": "google",
            "model_version": "gemini-3.5-pro",
            "checker": {
                "verification_status": "FAIL",
                "required_action_type": "upload_missing_file",
                "checker_message": "Amount triangle mismatch must be reviewed",
                "reason_codes": ["amount_triangle_failed"],
                "failure_type": "amount_triangle_mismatch",
            },
            "normalized_values": {
                "supplier_name": "Vendor SAS",
                "invoice_date": "2026-04-16",
                "amount_ht": 100.0,
                "tva_amount": 20.0,
                "amount_ttc": 135.0,
            },
        },
    )
    captured: dict[str, object] = {}

    def fake_send(
        self: httpx.Client,
        request: httpx.Request,
        **kwargs: object,
    ) -> httpx.Response:
        if request.url.host == "api.verifier-runtime.test":
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": "msg_verifier_runtime_1",
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "status": "PASS",
                                    "reason_code": "verifier_amounts_look_consistent",
                                    "summary": "Verifier did not find an amount conflict.",
                                    "suggested_action": "none",
                                    "conflict_detected": True,
                                    "evidence_refs": ["extracted_fields.amount_ttc"],
                                }
                            ),
                        }
                    ],
                    "usage": {"input_tokens": 456, "output_tokens": 67},
                },
                request=request,
            )
        raise AssertionError(f"unexpected external HTTP request: {request.url}")

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=ambiguous_result,
    ), monkeypatch.context() as patcher:
        patcher.setattr(httpx.Client, "send", fake_send)
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        process_queued_ocr_job()

    body = captured["body"]
    headers = captured["headers"]
    assert isinstance(body, Mapping)
    assert isinstance(headers, Mapping)
    assert captured["url"] == "https://api.verifier-runtime.test/v1/messages"
    assert headers["x-api-key"] == "verifier-runtime-key"
    assert body["model"] == "claude-verifier-runtime"
    assert body["max_tokens"] == 321
    messages = body["messages"]
    assert isinstance(messages, list)
    content = messages[0]["content"]
    assert isinstance(content, list)
    evidence_request = content[0]["text"]
    assert isinstance(evidence_request, str)
    assert '"primary_model_provider": "google"' in evidence_request
    assert '"primary_model": "gemini-3.5-pro"' in evidence_request

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_id = str(connection.execute(select(jobs.c.id)).scalar_one())
    engine.dispose()
    reset_engine_cache()

    check_rows = _check_result_rows(database_url, job_id)
    assert [row["checker_name"] for row in check_rows] == [
        "invoice_parse_checker",
        "verifier_agent:ocr_high_risk_v1",
    ]
    details_json = check_rows[1]["details_json"]
    assert isinstance(details_json, Mapping)
    assert details_json["provider"] == "anthropic_messages"
    assert details_json["model"] == "claude-verifier-runtime"
    assert details_json["token_in"] == 456
    assert details_json["token_out"] == 67
    assert details_json["provider_error_code"] is None
    raw_verifier_output = details_json["raw_verifier_output"]
    assert isinstance(raw_verifier_output, Mapping)
    verifier_metadata = raw_verifier_output["_provider_metadata"]
    assert isinstance(verifier_metadata, Mapping)
    assert verifier_metadata["response_id"] == "msg_verifier_runtime_1"


def test_worker_keeps_core_field_fail_as_upload_missing_file_work_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_keeps_core_field_fail_as_upload_missing_file_work_item
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_warn_worker",
        source_channel="desktop",
        actor_id="user_finance_1",
    )

    fail_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload={
            "message": "missing required OCR fields",
            "checker": {
                "verification_status": "FAIL",
                "required_action_type": "upload_missing_file",
                "checker_message": "A clearer file is required",
                "reason_codes": ["missing_invoice_date"],
                "failure_type": "core_field_missing",
            },
        },
    )

    with patch(
        "keeya_worker.runtime.ocr.dispatch_tool_call",
        return_value=fail_result,
    ):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        process_queued_ocr_job()

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "failed"
        assert job_row["verification_status"] == "FAIL"
        assert connection.execute(select(work_items)).mappings().all() == []
        assert connection.execute(select(invoices)).mappings().all() == []
        job_id = str(job_row["id"])
    engine.dispose()
    reset_engine_cache()

    check_rows = _check_result_rows(database_url, job_id)
    assert len(check_rows) == 1
    assert check_rows[0]["details_json"]["required_action_type"] == "upload_missing_file"
    assert check_rows[0]["details_json"]["recommended_action"] == "retry_after_fix"


def test_worker_requeues_running_job_after_expired_lease_and_retries_successfully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_requeues_running_job_after_expired_lease_and_retries_successfully
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    _submit_parse_job(
        source_file_id="file_warn_worker",
        source_channel="desktop",
        actor_id="user_finance_1",
    )

    running_job = mark_job_running(
        create_ocr_submission(
            company_id="company_demo",
            source_file_id="file_warn_worker",
            source_channel=SourceChannel.DESKTOP,
            initiator_id="user_finance_1",
        ).job_id
    )
    expired_at = datetime.now(UTC) - timedelta(minutes=1)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(job_items)
            .where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
            .values(lease_expires_at=expired_at, heartbeat_at=expired_at, updated_at=expired_at)
        )

    pass_result = SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload={
            "message": "OCR completed",
            "checker": {
                "verification_status": "PASS",
                "required_action_type": None,
                "checker_message": "OCR completed",
            },
        },
    )
    with patch("keeya_worker.runtime.ocr.dispatch_tool_call", return_value=pass_result):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is True

    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == running_job.job_id)
        ).mappings().one()
        assert job_row["task_state"] == "succeeded"
        assert job_row["attempt_count"] == 2
        assert job_row["timeout_reason"] is None

        parse_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
        ).mappings().one()
        assert parse_item["task_state"] == "succeeded"
        assert parse_item["attempt_count"] == 2
    engine.dispose()
    reset_engine_cache()


def test_worker_fails_running_job_after_expired_lease_without_retry_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_fails_running_job_after_expired_lease_without_retry_budget
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    expired_at = datetime.now(UTC) - timedelta(minutes=1)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == running_job.job_id)
            .values(attempt_count=3, max_attempts=3, updated_at=expired_at)
        )
        connection.execute(
            update(job_items)
            .where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
            .values(
                attempt_count=3,
                max_attempts=3,
                lease_expires_at=expired_at,
                heartbeat_at=expired_at,
                updated_at=expired_at,
            )
        )

    with patch("keeya_worker.runtime.ocr.dispatch_tool_call") as dispatch_mock:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is False
    dispatch_mock.assert_not_called()

    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == running_job.job_id)
        ).mappings().one()
        assert job_row["task_state"] == "failed"
        assert job_row["timeout_reason"] == "lease_expired"

        parse_item = connection.execute(
            select(job_items).where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
        ).mappings().one()
        assert parse_item["task_state"] == "failed"
        assert parse_item["last_error"] == "lease_expired"

        notification_rows = connection.execute(
            select(notifications).order_by(notifications.c.created_at)
        ).mappings().all()
        assert [row["event_type"] for row in notification_rows] == ["accepted", "failed"]
    engine.dispose()
    reset_engine_cache()


def test_worker_cancels_running_job_after_expired_lease_when_cancel_requested(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_worker_cancels_running_job_after_expired_lease_when_cancel_requested
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_warn_worker",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    request_job_cancel(
        company_id="company_demo",
        job_id=running_job.job_id,
        actor_id="user_finance_1",
    )
    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "running"
    assert summary.cancel_requested is True
    assert summary.is_stale is False
    expired_at = datetime.now(UTC) - timedelta(minutes=1)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(job_items)
            .where(
                job_items.c.job_id == running_job.job_id,
                job_items.c.item_key == "parse_document",
            )
            .values(lease_expires_at=expired_at, heartbeat_at=expired_at, updated_at=expired_at)
        )

    with patch("keeya_worker.runtime.ocr.dispatch_tool_call") as dispatch_mock:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job() is False
    dispatch_mock.assert_not_called()

    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == running_job.job_id)
        ).mappings().one()
        assert job_row["task_state"] == "cancelled"
        assert job_row["cancel_requested"] is True
        assert job_row["cancel_requested_by"] == "user_finance_1"

        notification_rows = connection.execute(
            select(notifications).order_by(notifications.c.created_at)
        ).mappings().all()
        assert [row["event_type"] for row in notification_rows] == ["accepted", "cancelled"]

        invoice_rows = connection.execute(select(invoices)).mappings().all()
        assert invoice_rows == []
    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "cancelled"
    assert summary.cancel_requested is True
    assert summary.is_stale is True
    assert summary.stale_reason == "cancelled"
    engine.dispose()
    reset_engine_cache()
