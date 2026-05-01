from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, update

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_task.models import OcrProcessingDecision
from keeya_api.infra.ocr_task.processing import _required_action_for_non_pass
from keeya_api.infra.ocr_task_store import (
    StaleRequiredActionError,
    create_ocr_submission,
    get_ocr_task_summary,
    get_pending_required_action,
    mark_job_running,
    request_job_cancel,
)
from keeya_domain import RequiredActionType, SourceChannel, VerificationStatus
from keeya_skills.result import SkillResult
from migrations.schema import (
    audit_logs,
    companies,
    invoices,
    job_check_results,
    job_items,
    jobs,
    metadata,
    notification_logs,
    notifications,
    sessions,
    source_files,
    user_company_access,
    users,
    work_items,
)


def _build_parse_skill_result(
    *,
    verification_status: str,
    required_action_type: str | None,
    checker_message: str,
    reason_codes: list[str] | None = None,
    raw_values: dict[str, object] | None = None,
    normalized_values: dict[str, object] | None = None,
    confirmed_values: dict[str, object] | None = None,
) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload={
            "message": checker_message,
            "raw_values": raw_values or {"supplier_name": "ACME"},
            "normalized_values": normalized_values
            or {
                "supplier_name": "ACME",
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
            "confirmed_values": confirmed_values or {},
            "checker": {
                "verification_status": verification_status,
                "required_action_type": required_action_type,
                "checker_message": checker_message,
                "reason_codes": reason_codes or [],
            },
        },
    )


@pytest.fixture(autouse=True)
def _ocr_processing_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )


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
        },
    )


@pytest.mark.parametrize(
    ("decision", "expected_action"),
    [
        pytest.param(
            OcrProcessingDecision(
                verification_status=VerificationStatus.WARN,
                required_action_type=None,
                checker_message="review missing",
                reason_codes=("LEGAL_ELEMENT_RISK",),
            ),
            RequiredActionType.CONFIRM_FIELDS,
            id="warn_missing_action_fails_closed_to_confirm_fields",
        ),
        pytest.param(
            OcrProcessingDecision(
                verification_status=VerificationStatus.FAIL,
                required_action_type=None,
                checker_message="invalid non voucher",
                reason_codes=("NON_VOUCHER_DOCUMENT",),
            ),
            RequiredActionType.MARK_INVALID,
            id="fail_non_voucher_missing_action_fails_closed_to_mark_invalid",
        ),
        pytest.param(
            OcrProcessingDecision(
                verification_status=VerificationStatus.FAIL,
                required_action_type=None,
                checker_message="missing file",
                reason_codes=("OCR_CORE_FIELDS_INSUFFICIENT",),
            ),
            RequiredActionType.UPLOAD_MISSING_FILE,
            id="fail_core_missing_action_fails_closed_to_upload_missing_file",
        ),
    ],
)
def test_processing_decision_without_required_action_fails_closed(
    decision: OcrProcessingDecision,
    expected_action: RequiredActionType,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_processing_decision_without_required_action_fails_closed
    确认异常 checker/verifier payload 缺少 action 时不会崩溃或误入成功分支。
    """
    assert _required_action_for_non_pass(decision) is expected_action


@pytest.mark.parametrize(
    (
        "verification_status",
        "reason_codes",
        "expected_action",
        "expected_confirmation_status",
    ),
    [
        pytest.param(
            "WARN",
            ["LEGAL_ELEMENT_RISK"],
            "confirm_fields",
            "pending_review",
            id="warn_missing_action_requires_confirm_fields",
        ),
        pytest.param(
            "FAIL",
            ["NON_VOUCHER_DOCUMENT"],
            "mark_invalid",
            "pending_review",
            id="fail_non_voucher_missing_action_requires_mark_invalid",
        ),
        pytest.param(
            "FAIL",
            ["OCR_CORE_FIELDS_INSUFFICIENT"],
            "upload_missing_file",
            "pending_upload",
            id="fail_core_missing_action_requires_upload",
        ),
    ],
)
def test_parse_invoice_malformed_non_pass_decision_without_action_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verification_status: str,
    reason_codes: list[str],
    expected_action: str,
    expected_confirmation_status: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_malformed_non_pass_decision_without_action_fails_closed
    确认 checker/verifier 漏传 required_action_type 时，runtime 仍按非 PASS
    进入人工动作，不写 confirmed 状态，也不触发 PRD09。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status=verification_status,
            required_action_type=None,
            checker_message="Malformed non-PASS checker output",
            reason_codes=reason_codes,
        ),
    )

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.job_type == "invoice_ocr"))
            .mappings()
            .one()
        )
        assert job_row["task_state"] == "requires_user_action"
        assert job_row["verification_status"] == verification_status
        assert job_row["required_actor_role"] == "finance"
        assert job_row["required_actor_ref"] == "user_finance_1"

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["verification_status"] == verification_status
        assert invoice_row["confirmation_status"] == expected_confirmation_status
        assert invoice_row["confirmation_status"] != "confirmed"

        checker_item_row = (
            connection.execute(select(job_items).where(job_items.c.item_key == "run_checker"))
            .mappings()
            .one()
        )
        assert checker_item_row["task_state"] == "requires_user_action"
        assert checker_item_row["blocked_action_type"] == expected_action

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == expected_action
        assert work_item_row["closed_at"] is None

        downstream_jobs = (
            connection.execute(select(jobs).where(jobs.c.job_type == "reconciliation"))
            .mappings()
            .all()
        )
        assert downstream_jobs == []
    reset_engine_cache()


def _bootstrap_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'ocr_task_runtime_api.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_finance_2", "email": "finance-2@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_finance_2",
                    "company_id": "company_demo",
                    "user_id": "user_finance_2",
                    "role": "finance",
                },
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:finance-2-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_2",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "teams:chat:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
            ],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_queued_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_queued_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-queued-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_warn_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_warn_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 2048,
                    "checksum": "checksum-file-warn-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_team_bot_invalid_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_invalid_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 2048,
                    "checksum": "checksum-file-team-bot-invalid-1",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _ocr_auth_headers(
    *,
    actor_id: str,
    role: str,
    channel: str,
    company_id: str = "company_demo",
    session_id: str | None = None,
) -> dict[str, str]:
    del role, company_id
    resolved_session_id = session_id
    if resolved_session_id is None:
        resolved_session_id = {
            ("user_finance_1", "desktop"): "web:desktop:finance-session",
            ("user_finance_2", "desktop"): "web:desktop:finance-2-session",
            ("user_employee_1", "team_bot"): "teams:chat:employee-session",
        }[(actor_id, channel)]
    return {
        "X-Keeya-Session-Id": resolved_session_id,
    }


def _serialize_utc(value: datetime) -> str:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_invoice_payload(
    *,
    source_file_id: str,
    source_channel: str,
    actor_id: str,
    role: str,
    channel: str,
    locale: str = "fr-FR",
    company_id: str = "company_demo",
) -> dict[str, object]:
    return {
        "source_file_id": source_file_id,
        "source_channel": source_channel,
        "actor_id": actor_id,
        "role": role,
        "channel": channel,
        "locale": locale,
        "company_id": company_id,
    }


def _submit_parse_invoice_and_process(
    *,
    client: TestClient,
    payload: dict[str, object],
    skill_result: SkillResult,
) -> dict[str, object]:
    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        submit_response = client.post(
            "/ocr/parse-invoice",
            json=payload,
            headers=_ocr_auth_headers(
                actor_id=str(payload["actor_id"]),
                role=str(payload["role"]),
                channel=str(payload["channel"]),
                company_id=str(payload.get("company_id", "company_demo")),
            ),
        )

    api_dispatch_mock.assert_not_called()
    assert submit_response.status_code == 202
    submit_payload = submit_response.json()
    assert submit_payload["task_state"] == "queued"
    assert submit_payload["verification_status"] == "pending"

    with patch("keeya_worker.runtime.ocr.dispatch_tool_call", return_value=skill_result):
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        assert process_queued_ocr_job(submit_payload["job_id"]) is True

    return submit_payload


def _load_required_action_guard_fields(source_file_id: str) -> dict[str, object]:
    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            job_row = (
                connection.execute(
                    select(jobs)
                    .where(jobs.c.business_ref_id == source_file_id)
                    .order_by(jobs.c.created_at.desc())
                )
                .mappings()
                .one()
            )
            checker_item = (
                connection.execute(
                    select(job_items).where(
                        job_items.c.job_id == job_row["id"],
                        job_items.c.item_key == "run_checker",
                    )
                )
                .mappings()
                .one()
            )
            notification_row = (
                connection.execute(
                    select(notifications)
                    .where(notifications.c.job_id == job_row["id"])
                    .order_by(notifications.c.message_version.desc())
                )
                .mappings()
                .first()
            )
    finally:
        engine.dispose()

    assert notification_row is not None
    assert checker_item["action_token"] is not None
    assert checker_item["action_expires_at"] is not None
    return {
        "job_id": str(job_row["id"]),
        "job_version": int(job_row["job_version"]),
        "message_version": int(notification_row["message_version"]),
        "action_token": str(checker_item["action_token"]),
        "action_expires_at": _serialize_utc(checker_item["action_expires_at"]),
    }


def _task_workflow_notifications(connection) -> list[dict[str, object]]:
    # 中文注释：OCR worker 还会把 chat finalizer durable bridge 写入 notifications。
    # 这些行不是 PRD04 task workflow 消息，状态机断言统一排除 finalizer marker。
    return (
        connection.execute(
            select(notifications)
            .where(notifications.c.dedupe_key.not_like("%ingestion_task_message_finalizer%"))
            .order_by(notifications.c.created_at)
        )
        .mappings()
        .all()
    )


def _latest_workflow_required_action_notification(connection, job_id: str) -> dict[str, object]:
    return (
        connection.execute(
            select(notifications)
            .where(
                notifications.c.job_id == job_id,
                notifications.c.event_type == "requires_user_action",
                notifications.c.dedupe_key.not_like("%ingestion_task_message_finalizer%"),
            )
            .order_by(notifications.c.message_version.desc())
        )
        .mappings()
        .one()
    )


def test_parse_invoice_completes_job_and_persists_invoice_when_checker_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_completes_job_and_persists_invoice_when_checker_passes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    payload = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_queued_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR completed",
        ),
    )
    assert payload["accepted"] is True
    assert payload["job_id"]
    assert payload["task_state"] == "queued"
    assert payload["verification_status"] == "pending"
    assert payload["required_action_type"] is None
    assert payload["business_ref_type"] == "source_file"
    assert payload["business_ref_id"] == "file_queued_1"

    with get_engine().begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["company_id"] == "company_demo"
        assert job_row["job_type"] == "invoice_ocr"
        assert job_row["task_state"] == "succeeded"
        assert job_row["verification_status"] == "PASS"
        assert job_row["business_ref_type"] == "source_file"
        assert job_row["business_ref_id"] == "file_queued_1"
        assert job_row["current_job_item_id"] is not None

        job_item_rows = (
            connection.execute(
                select(job_items)
                .where(job_items.c.job_id == job_row["id"])
                .order_by(job_items.c.seq_no)
            )
            .mappings()
            .all()
        )
        item_keys = [row["item_key"] for row in job_item_rows]
        assert item_keys == [
            "prepare_input",
            "parse_document",
            "run_checker",
            "persist_result",
            "publish_notification",
        ]
        assert {row["task_state"] for row in job_item_rows} == {"succeeded"}
        publish_item = next(
            row for row in job_item_rows if row["item_key"] == "publish_notification"
        )
        assert publish_item["id"] == job_row["current_job_item_id"]

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == ["accepted", "completed"]

        notification_log_rows = (
            connection.execute(select(notification_logs).order_by(notification_logs.c.created_at))
            .mappings()
            .all()
        )
        assert len(notification_log_rows) == 3

        audit_rows = (
            connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        )
        assert [row["action"] for row in audit_rows] == ["job.created", "job.completed"]

        assert connection.execute(select(work_items)).mappings().all() == []
        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["source_file_id"] == "file_queued_1"
        assert invoice_row["verification_status"] == "PASS"
        assert invoice_row["confirmation_status"] == "confirmed"
        # 中文注释：PASS OCR 已经越过 checker 并生成 confirmed_fields_json，
        # invoices 主表的业务状态也必须同步为 confirmed，避免列表和审批页
        # 继续把同一张真实凭证显示成 pending_confirmation。
        assert invoice_row["invoice_status"] == "confirmed"
        assert invoice_row["supplier_name"] is None
        assert invoice_row["invoice_amount_minor"] is None
        assert (
            connection.execute(select(jobs.c.id).where(jobs.c.job_type == "reconciliation")).first()
            is None
        )
    reset_engine_cache()


def test_pass_invoice_ocr_promotes_normalized_values_and_ignores_parse_confirmed_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_pass_invoice_ocr_promotes_normalized_values_and_ignores_parse_confirmed_values
    确认 parse prompt/provider 不能直接写 confirmed_values；PASS 后只能由 runtime
    从 normalized OCR 候选提升 confirmed_fields_json；PRD09 只能等审批 approved 后入流。
    若失败通常说明 confirmed_value 信任边界被 raw/prompt/provider 绕过。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_queued_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR completed",
            raw_values={
                "supplier_name": "Raw Supplier",
                "invoice_date": "2026-01-01",
                "amount_ttc": 1.23,
                "currency": "EUR",
            },
            normalized_values={
                "supplier_name": "Normalized Supplier",
                "invoice_number": "INV-NORMALIZED-1",
                "invoice_date": "2026-02-02",
                "amount_ttc": 456.78,
                "currency": "EUR",
                "suggested_category_id": "cat-normalized",
                "suggested_pcg_code": "606",
                "line_items": [{"label": "normalized service", "amount_minor": 45678}],
                "ocr_confidence": 0.98,
            },
            confirmed_values={
                "supplier_name": "Confirmed Supplier",
                "invoice_number": "INV-CONFIRMED-1",
                "invoice_date": "2026-04-15",
                "amount_ttc": "301.25",
                "currency": "USD",
                "suggested_category_id": "cat-confirmed",
                "suggested_pcg_code": "626",
                "line_items": [{"label": "confirmed service", "amount_minor": 30125}],
                "ocr_confidence": 0.93,
            },
        ),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["supplier_name"] == "Normalized Supplier"
        assert invoice_row["invoice_number"] == "INV-NORMALIZED-1"
        assert invoice_row["invoice_date"].date().isoformat() == "2026-02-02"
        assert invoice_row["invoice_amount_minor"] == 45678
        assert invoice_row["currency"] == "EUR"
        assert invoice_row["suggested_category_id"] == "cat-normalized"
        assert invoice_row["suggested_pcg_code"] == "606"
        assert invoice_row["line_items_json"] == [
            {"label": "normalized service", "amount_minor": 45678}
        ]
        assert invoice_row["ocr_confidence"] == 0.98
        # 中文注释：confirmed_value 信任边界通过 runtime 投影后，状态字段需要
        # 与 confirmation_status 保持一致；这只是凭证 OCR 确认态，不会创建 PRD09 job。
        assert invoice_row["invoice_status"] == "confirmed"

        ocr_invoice_row = (
            connection.exec_driver_sql(
                """
            SELECT confirmed_fields_json, override_by, override_reason, override_at
            FROM ocr_invoice_records
            WHERE source_file_id = :source_file_id
            """,
                {"source_file_id": "file_queued_1"},
            )
            .mappings()
            .one()
        )
        assert json.loads(str(ocr_invoice_row["confirmed_fields_json"])) == {
            "supplier_name": "Normalized Supplier",
            "invoice_number": "INV-NORMALIZED-1",
            "invoice_date": "2026-02-02",
            "amount_ttc": 456.78,
            "currency": "EUR",
            "suggested_category_id": "cat-normalized",
            "suggested_pcg_code": "606",
            "line_items": [{"label": "normalized service", "amount_minor": 45678}],
            "ocr_confidence": 0.98,
        }
        assert ocr_invoice_row["override_by"] == "system:ocr_runtime"
        assert ocr_invoice_row["override_reason"] == "auto_confirm_after_checker_pass"
        assert ocr_invoice_row["override_at"] is not None

        downstream_jobs = (
            connection.execute(select(jobs).where(jobs.c.job_type == "reconciliation"))
            .mappings()
            .all()
        )
        assert downstream_jobs == []
    reset_engine_cache()


def test_verifier_block_keeps_auto_confirmed_value_out_of_formal_invoice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verifier block 后 PASS OCR 不得继续自动 confirmed_value 晋升或触发 PRD09。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    monkeypatch.setattr(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: SyncVerifierGateDecision(
            allow_write=False,
            verification_status=VerificationStatus.WARN,
            reason_codes=("verifier_provider_timeout",),
            degraded=True,
            provider_error_code="verifier_provider_timeout",
            human_review_required=True,
            evidence={
                "verdict": "WARN",
                "reason_codes": ["verifier_provider_timeout"],
                "provider_error_code": "verifier_provider_timeout",
                "degraded": True,
            },
        ),
    )
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_queued_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR completed",
            normalized_values={
                "supplier_name": "Normalized Supplier",
                "invoice_date": "2026-02-02",
                "amount_ttc": 456.78,
                "currency": "EUR",
            },
        ),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "requires_user_action"
        assert job_row["verification_status"] == "WARN"
        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "confirm_fields"

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["confirmation_status"] == "pending_review"

        ocr_invoice_row = (
            connection.exec_driver_sql(
                """
            SELECT confirmed_fields_json, override_by, override_reason
            FROM ocr_invoice_records
            WHERE source_file_id = :source_file_id
            """,
                {"source_file_id": "file_queued_1"},
            )
            .mappings()
            .one()
        )
        assert ocr_invoice_row["confirmed_fields_json"] in (None, "null")
        assert ocr_invoice_row["override_by"] is None
        assert ocr_invoice_row["override_reason"] is None

        assert (
            connection.execute(select(jobs.c.id).where(jobs.c.job_type == "reconciliation")).first()
            is None
        )
        check_row = connection.execute(select(job_check_results)).mappings().one()
        verifier_gate = check_row["details_json"]["verifier_gate"]
        assert verifier_gate["degraded"] is True
        assert verifier_gate["provider_error_code"] == "verifier_provider_timeout"
    engine.dispose()
    reset_engine_cache()


@pytest.mark.parametrize(
    "normalized_values",
    [
        {
            "supplier_name": "Normalized Supplier",
            "invoice_date": "2026-04-15",
            "amount_ttc": "0",
            "currency": "EUR",
        },
        {
            "supplier_name": "Normalized Supplier",
            "invoice_date": "2026-04-15",
            "invoice_amount_minor": -100,
            "currency": "EUR",
        },
        {
            "supplier_name": "Normalized Supplier",
            "invoice_date": "2026-04-15",
            "amount_ttc": "120.50",
            "currency": "EURO",
        },
    ],
)
def test_confirmed_invoice_ocr_blocks_invalid_prd09_core_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    normalized_values: dict[str, object],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_confirmed_invoice_ocr_blocks_invalid_prd09_core_fields
    确认 PRD09 intake 只能消费 runtime promotion 后的 confirmed_fields_json，
    不能从 parse prompt/provider 夹带的 confirmed_values 旁路补齐非法 normalized 值。
    若失败通常说明 PRD09 guard 重新读了 prompt/raw/normalized 之外的非可信输入。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_queued_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR completed",
            normalized_values=normalized_values,
            confirmed_values={
                "supplier_name": "Confirmed Supplier",
                "invoice_date": "2026-04-15",
                "amount_ttc": "120.50",
                "currency": "EUR",
            },
        ),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["confirmation_status"] == "confirmed"
        assert invoice_row["verification_status"] == "PASS"
        assert invoice_row["supplier_name"] is None
        assert invoice_row["invoice_amount_minor"] is None
        assert (
            connection.execute(select(jobs.c.id).where(jobs.c.job_type == "reconciliation")).first()
            is None
        )
        ocr_invoice_row = (
            connection.exec_driver_sql(
                """
            SELECT confirmed_fields_json
            FROM ocr_invoice_records
            WHERE source_file_id = :source_file_id
            """,
                {"source_file_id": "file_queued_1"},
            )
            .mappings()
            .one()
        )
        assert "Confirmed Supplier" not in str(ocr_invoice_row["confirmed_fields_json"])
    engine.dispose()
    reset_engine_cache()


def test_parse_invoice_creates_work_item_when_checker_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_creates_work_item_when_checker_warns
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )

    assert response["task_state"] == "queued"
    assert response["verification_status"] == "pending"
    assert response["required_action_type"] is None
    assert response["business_ref_type"] == "source_file"
    assert response["business_ref_id"] == "file_warn_1"
    assert response["job_version"] == 1
    assert response["message_version"] == 1
    assert response["action_token"] is None
    assert response["action_expires_at"] is None

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "requires_user_action"
        assert job_row["verification_status"] == "WARN"
        assert job_row["required_actor_role"] == "finance"
        assert job_row["required_actor_ref"] == "user_finance_1"

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["verification_status"] == "WARN"
        assert invoice_row["confirmation_status"] == "pending_review"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "confirm_fields"
        assert work_item_row["closed_at"] is None

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
        ]

        audit_rows = (
            connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        )
        assert [row["action"] for row in audit_rows] == [
            "job.created",
            "job.requires_user_action",
        ]

        query_response = client.get(
            f"/ocr/tasks/{job_row['id']}",
            params={"company_id": "company_demo"},
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )
        assert query_response.status_code == 200
        assert query_response.json()["required_action_type"] == "confirm_fields"
        assert query_response.json()["job_version"] == 1
        assert query_response.json()["message_version"] == 3
        assert query_response.json()["action_token"]
        assert query_response.json()["action_expires_at"]
    engine.dispose()
    reset_engine_cache()


def test_parse_invoice_creates_mark_invalid_work_item_when_checker_detects_invalid_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_creates_mark_invalid_work_item_when_checker_detects_invalid_document
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    response = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
        ),
    )

    assert response["task_state"] == "queued"
    assert response["verification_status"] == "pending"
    assert response["required_action_type"] is None
    assert response["business_ref_type"] == "source_file"
    assert response["business_ref_id"] == "file_warn_1"
    assert response["job_version"] == 1
    assert response["message_version"] == 1
    assert response["action_token"] is None
    assert response["action_expires_at"] is None

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "requires_user_action"
        assert job_row["verification_status"] == "FAIL"
        # desktop 来源的 `mark_invalid` 必须绑定到发起该 OCR 的财务本人，
        # 防止同角色不同人越权消费旧动作卡。
        assert job_row["required_actor_role"] == "finance"
        assert job_row["required_actor_ref"] == "user_finance_1"

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["verification_status"] == "FAIL"
        assert invoice_row["confirmation_status"] == "pending_review"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "mark_invalid"
        assert work_item_row["business_state"] == "pending_finance_review"
        assert work_item_row["closed_at"] is None
    engine.dispose()
    reset_engine_cache()


def test_parse_invoice_keeps_upload_missing_file_for_core_field_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_keeps_upload_missing_file_for_core_field_failures
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="upload_missing_file",
            checker_message="Upload a clearer invoice file",
            reason_codes=["missing_invoice_date"],
        ),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 这条测试和上面的 `mark_invalid` 形成对照，专门守住“缺字段=补件、明确无效=作废”这条边界。
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["required_actor_role"] == "finance"
        assert job_row["required_actor_ref"] == "user_finance_1"

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["confirmation_status"] == "pending_upload"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "upload_missing_file"
        assert work_item_row["business_state"] == "pending_supplemental"
    engine.dispose()
    reset_engine_cache()


def test_get_ocr_task_rejects_same_role_different_actor_without_auth_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_ocr_task_rejects_same_role_different_actor_without_auth_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    client = TestClient(create_app())

    with patch(
        "keeya_api.application.ocr.dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    ):
        parse_response = client.post(
            "/ocr/parse-invoice",
            json={
                "source_file_id": "file_warn_1",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )

    assert parse_response.status_code == 202
    job_id = parse_response.json()["job_id"]

    with caplog.at_level(logging.INFO):
        denied_response = client.get(
            f"/ocr/tasks/{job_id}",
            params={"company_id": "company_demo"},
            headers=_ocr_auth_headers(
                actor_id="user_finance_2",
                role="finance",
                channel="desktop",
            ),
        )

    assert denied_response.status_code == 403
    assert denied_response.json()["detail"] == "ocr task is only visible to the initiating actor"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.scope_mismatch_denied"
    )
    assert deny_event["object_type"] == "ocr_job"
    assert deny_event["object_id"] == job_id
    assert deny_event["reason_code"] == "initiator_actor_mismatch"

    engine = create_engine(database_url)
    with engine.begin() as connection:
        audit_row = (
            connection.execute(
                select(audit_logs)
                .where(audit_logs.c.action == "auth.scope_mismatch_denied")
                .order_by(audit_logs.c.created_at.desc())
            )
            .mappings()
            .first()
        )
    engine.dispose()

    assert audit_row is None


def test_get_ocr_task_missing_job_hits_unresolved_deny_without_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_get_ocr_task_missing_job_hits_unresolved_deny_without_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    reset_engine_cache()
    client = TestClient(create_app())

    with caplog.at_level(logging.INFO):
        response = client.get(
            "/ocr/tasks/missing-job",
            params={"company_id": "company_demo"},
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == "ocr_job"
    assert deny_event["object_id"] == "missing-job"
    assert deny_event["reason_code"] == "object_target_unresolved"

    engine = create_engine(database_url)
    with engine.begin() as connection:
        audit_row = (
            connection.execute(
                select(audit_logs)
                .where(audit_logs.c.action == "auth.object_target_unresolved")
                .order_by(audit_logs.c.created_at.desc())
            )
            .mappings()
            .first()
        )
    engine.dispose()

    assert audit_row is None


def test_confirm_fields_closes_work_item_and_finishes_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_closes_work_item_and_finishes_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit_response = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )

    confirm_result = SkillResult(
        skill="ingestion",
        action="confirm_parsed_fields",
        status="not_implemented",
        payload={"message": "confirm fields accepted"},
    )
    guard_fields = _load_required_action_guard_fields("file_warn_1")
    confirm_payload = {
        "source_file_id": "file_warn_1",
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "confirmed_fields": {
            "invoice_date": "2026-04-01",
            "amount_ttc": "120.50",
        },
        "override_reason": "manual confirmation",
        "locale": "fr-FR",
        "company_id": "company_demo",
        **guard_fields,
    }
    with patch(
        "keeya_api.application.ocr.dispatch_tool_call",
        return_value=confirm_result,
    ):
        response = client.post(
            "/ocr/confirm-fields",
            json=confirm_payload,
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )
    replay_response = client.post(
        "/ocr/confirm-fields",
        json=confirm_payload,
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 202
    assert replay_response.status_code == 410
    assert replay_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["job_id"] == submit_response["job_id"]
    assert payload["task_state"] == "succeeded"
    assert payload["required_action_type"] is None
    assert payload["business_ref_type"] == "source_file"
    assert payload["business_ref_id"] == "file_warn_1"

    engine = create_engine(database_url)
    inspector = inspect(engine)
    assert inspector.has_table("ocr_invoice_records") is True
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["task_state"] == "succeeded"
        assert job_row["finished_at"] is not None

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["verification_status"] == "WARN"
        assert invoice_row["confirmation_status"] == "confirmed"
        assert invoice_row["confirmation_status"] != job_row["task_state"]

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "confirm_fields"
        assert work_item_row["closed_at"] is not None

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "completed_with_warning",
        ]

        audit_actions = [
            row["action"]
            for row in connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        ]
        assert audit_actions == [
            "job.created",
            "job.requires_user_action",
            "task.action_token.consumed",
            "ocr.confirm_fields",
            "task.action_token.rejected",
        ]

        confirm_audit_row = (
            connection.execute(
                select(audit_logs).where(audit_logs.c.action == "ocr.confirm_fields")
            )
            .mappings()
            .one()
        )
        assert confirm_audit_row["actor_id"] == "user_finance_1"
        assert confirm_audit_row["actor_role"] == "finance"
        assert json.loads(str(confirm_audit_row["reason"])) == {
            "override_reason": "manual confirmation",
            "override_by": "user_finance_1",
            "confirmed_fields": {
                "invoice_date": "2026-04-01",
                "amount_ttc": "120.50",
            },
        }

        ocr_invoice_row = (
            connection.exec_driver_sql(
                """
            SELECT source_file_id, confirmed_fields_json, override_by, override_reason
            FROM ocr_invoice_records
            WHERE source_file_id = :source_file_id
            """,
                {"source_file_id": "file_warn_1"},
            )
            .mappings()
            .one()
        )
        assert json.loads(str(ocr_invoice_row["confirmed_fields_json"])) == {
            "invoice_date": "2026-04-01",
            "amount_ttc": "120.50",
        }
        assert ocr_invoice_row["override_by"] == "user_finance_1"
        assert ocr_invoice_row["override_reason"] == "manual confirmation"

        downstream_jobs = (
            connection.execute(select(jobs).where(jobs.c.job_type == "reconciliation"))
            .mappings()
            .all()
        )
        assert downstream_jobs == []

        query_response = client.get(
            f"/ocr/tasks/{job_row['id']}",
            params={"company_id": "company_demo"},
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )
        assert query_response.status_code == 200
        query_payload = query_response.json()
        assert query_payload == {
            "job_id": str(job_row["id"]),
            "job_type": "invoice_ocr",
            "task_state": "succeeded",
            "verification_status": "WARN",
            "required_action_type": None,
            "business_ref_type": "source_file",
            "business_ref_id": "file_warn_1",
            "job_version": 1,
            "message_version": 4,
            "action_token": None,
            "action_expires_at": None,
            "current_job_item_id": str(job_row["current_job_item_id"]),
            "object_version": (f"ocr_action:{job_row['id']}:{job_row['current_job_item_id']}:1:4"),
            "required_actor_role": None,
            "is_expired": False,
            "is_superseded": False,
            "is_stale": False,
            "stale_reason": None,
            "expired_reason": None,
            "superseded_by_job_id": None,
            "employee_resolution_payload": None,
        }
    engine.dispose()
    reset_engine_cache()


def test_mark_invalid_closes_work_item_and_finishes_job_without_persisting_final_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_closes_work_item_and_finishes_job_without_persisting_final_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit_response = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
        ),
    )

    guard_fields = _load_required_action_guard_fields("file_warn_1")
    response = client.post(
        "/ocr/mark-invalid",
        json={
            "source_file_id": "file_warn_1",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "invalid_reason": "non_formal_document",
            "locale": "fr-FR",
            "company_id": "company_demo",
            **guard_fields,
        },
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["job_id"] == submit_response["job_id"]
    assert payload["task_state"] == "succeeded"
    assert payload["verification_status"] == "FAIL"
    assert payload["required_action_type"] is None

    engine = create_engine(database_url)
    inspector = inspect(engine)
    assert inspector.has_table("ocr_invoice_records") is True
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        # 这里守护 merge-plan 的核心语义：动作执行成功要收口到 `succeeded + FAIL + completed`，
        # 而不是把“业务不可用”误记成任务执行失败。
        assert job_row["task_state"] == "succeeded"
        assert job_row["verification_status"] == "FAIL"
        assert job_row["required_actor_role"] is None
        assert job_row["required_actor_ref"] is None
        assert job_row["finished_at"] is not None

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["verification_status"] == "FAIL"
        assert invoice_row["confirmation_status"] == "rejected"
        assert invoice_row["confirmation_status"] != "confirmed"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "mark_invalid"
        assert work_item_row["business_state"] == "rejected"
        assert work_item_row["closed_at"] is not None

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "completed",
        ]
        assert "invalid" in str(notification_rows[-1]["summary"]).lower()

        audit_actions = [
            row["action"]
            for row in connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        ]
        assert audit_actions == [
            "job.created",
            "job.requires_user_action",
            "task.action_token.consumed",
            "ocr.mark_invalid",
        ]

        mark_invalid_audit_row = (
            connection.execute(select(audit_logs).where(audit_logs.c.action == "ocr.mark_invalid"))
            .mappings()
            .one()
        )
        assert mark_invalid_audit_row["actor_id"] == "user_finance_1"
        assert mark_invalid_audit_row["actor_role"] == "finance"
        assert json.loads(str(mark_invalid_audit_row["reason"])) == {
            "invalid_reason": "non_formal_document",
            "override_by": "user_finance_1",
        }

        ocr_invoice_row = (
            connection.exec_driver_sql(
                """
            SELECT source_file_id, confirmed_fields_json, override_by, override_reason
            FROM ocr_invoice_records
            WHERE source_file_id = :source_file_id
            """,
                {"source_file_id": "file_warn_1"},
            )
            .mappings()
            .one()
        )
        assert ocr_invoice_row["source_file_id"] == "file_warn_1"
        # SQLite 的 JSON 列会把空值回读成 `"null"` 文本，
        # 但两种表现都代表“没有正式 confirmed payload”。
        assert ocr_invoice_row["confirmed_fields_json"] in (None, "null")
        assert ocr_invoice_row["override_by"] == "user_finance_1"
        assert ocr_invoice_row["override_reason"] == "non_formal_document"

        query_response = client.get(
            f"/ocr/tasks/{job_row['id']}",
            params={"company_id": "company_demo"},
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )
        assert query_response.status_code == 200
        query_payload = query_response.json()
        assert query_payload == {
            "job_id": str(job_row["id"]),
            "job_type": "invoice_ocr",
            "task_state": "succeeded",
            "verification_status": "FAIL",
            "required_action_type": None,
            "business_ref_type": "source_file",
            "business_ref_id": "file_warn_1",
            "job_version": 1,
            "message_version": 4,
            "action_token": None,
            "action_expires_at": None,
            "current_job_item_id": str(job_row["current_job_item_id"]),
            "object_version": (f"ocr_action:{job_row['id']}:{job_row['current_job_item_id']}:1:4"),
            "required_actor_role": None,
            "is_expired": False,
            "is_superseded": False,
            "is_stale": False,
            "stale_reason": None,
            "expired_reason": None,
            "superseded_by_job_id": None,
            "employee_resolution_payload": None,
        }
    engine.dispose()
    reset_engine_cache()


def test_mark_invalid_does_not_clear_other_tenant_ocr_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_does_not_clear_other_tenant_ocr_record
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
        ),
    )

    engine = create_engine(database_url)
    with engine.begin() as connection:
        # 这条回归测试固定 reviewer 找到的跨租户误写风险：
        # `ocr_invoice_records` 的唯一键是 `company_id + source_file_id`，
        # 因此另一家公司的同名 `source_file_id` 记录必须保持隔离，
        # 不能被当前租户的 `mark_invalid` 一起清空。
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.exec_driver_sql(
            """
            INSERT INTO ocr_invoice_records (
                id,
                company_id,
                invoice_id,
                source_file_id,
                job_id,
                raw_values_json,
                normalized_values_json,
                confirmed_fields_json,
                override_by,
                override_reason,
                override_at,
                created_at,
                updated_at
            ) VALUES (
                :id,
                :company_id,
                :invoice_id,
                :source_file_id,
                :job_id,
                :raw_values_json,
                :normalized_values_json,
                :confirmed_fields_json,
                NULL,
                NULL,
                NULL,
                :created_at,
                :updated_at
            )
            """,
            {
                "id": "ocr_record_other_1",
                "company_id": "company_other",
                "invoice_id": "invoice_other_1",
                "source_file_id": "file_warn_1",
                "job_id": "job_other_1",
                "raw_values_json": json.dumps({"supplier_name": "OTHER"}, ensure_ascii=True),
                "normalized_values_json": json.dumps(
                    {"supplier_name": "OTHER"},
                    ensure_ascii=True,
                ),
                "confirmed_fields_json": json.dumps(
                    {"supplier_name": "OTHER_CONFIRMED"},
                    ensure_ascii=True,
                ),
                "created_at": datetime.now(UTC),
                "updated_at": datetime.now(UTC),
            },
        )

    guard_fields = _load_required_action_guard_fields("file_warn_1")
    response = client.post(
        "/ocr/mark-invalid",
        json={
            "source_file_id": "file_warn_1",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "invalid_reason": "non_formal_document",
            "locale": "fr-FR",
            "company_id": "company_demo",
            **guard_fields,
        },
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 202
    with engine.begin() as connection:
        other_tenant_record = (
            connection.exec_driver_sql(
                """
            SELECT company_id, confirmed_fields_json
            FROM ocr_invoice_records
            WHERE company_id = :company_id AND source_file_id = :source_file_id
            """,
                {
                    "company_id": "company_other",
                    "source_file_id": "file_warn_1",
                },
            )
            .mappings()
            .one()
        )
        assert other_tenant_record["company_id"] == "company_other"
        assert other_tenant_record["confirmed_fields_json"] == json.dumps(
            {"supplier_name": "OTHER_CONFIRMED"},
            ensure_ascii=True,
        )

    engine.dispose()
    reset_engine_cache()


def test_mark_invalid_rejects_same_role_different_finance_actor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_rejects_same_role_different_finance_actor
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
        ),
    )

    guard_fields = _load_required_action_guard_fields("file_warn_1")
    response = client.post(
        "/ocr/mark-invalid",
        json={
            "source_file_id": "file_warn_1",
            "actor_id": "user_finance_2",
            "role": "finance",
            "channel": "desktop",
            "invalid_reason": "non_formal_document",
            "locale": "fr-FR",
            "company_id": "company_demo",
            **guard_fields,
        },
        headers=_ocr_auth_headers(
            actor_id="user_finance_2",
            role="finance",
            channel="desktop",
        ),
    )

    # desktop 来源必须锁定具体 finance actor，不能只按角色放行。
    assert response.status_code == 410
    assert response.json()["detail"]["internal_reason_code"] == "actor_mismatch"


def test_mark_invalid_duplicate_submission_returns_latest_state_without_rewriting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_duplicate_submission_returns_latest_state_without_rewriting
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
        ),
    )

    payload = {
        "source_file_id": "file_warn_1",
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "invalid_reason": "non_formal_document",
        "locale": "fr-FR",
        "company_id": "company_demo",
        **_load_required_action_guard_fields("file_warn_1"),
    }
    first_response = client.post(
        "/ocr/mark-invalid",
        json=payload,
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    second_response = client.post(
        "/ocr/mark-invalid",
        json=payload,
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert first_response.status_code == 202
    assert second_response.status_code == 410
    assert second_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"

    engine = create_engine(database_url)
    with engine.begin() as connection:
        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "completed",
        ]

        mark_invalid_audit_rows = (
            connection.execute(select(audit_logs).where(audit_logs.c.action == "ocr.mark_invalid"))
            .mappings()
            .all()
        )
        notification_log_rows = connection.execute(select(notification_logs)).mappings().all()
        assert len(mark_invalid_audit_rows) == 1
        assert len(notification_log_rows) == 4
    engine.dispose()
    reset_engine_cache()


def test_team_bot_invalid_task_rejects_employee_old_action_and_waits_for_finance_desktop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_team_bot_invalid_task_rejects_employee_old_action_and_waits_for_finance_desktop
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_team_bot_invalid_1",
            source_channel="team_bot",
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
        ),
    )

    response = client.post(
        "/ocr/mark-invalid",
        json={
            "source_file_id": "file_team_bot_invalid_1",
            "actor_id": "user_employee_1",
            "role": "employee",
            "channel": "team_bot",
            "invalid_reason": "non_formal_document",
            "locale": "fr-FR",
            "company_id": "company_demo",
            **_load_required_action_guard_fields("file_team_bot_invalid_1"),
        },
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )

    # 这条测试守护“employee 旧动作失效”：team_bot 上传后，员工不能继续用旧卡片把无效文件自行收口。
    assert response.status_code == 403

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs)).mappings().one()
        assert job_row["required_actor_role"] == "finance"
        assert job_row["required_actor_ref"] is None

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["required_action_type"] == "mark_invalid"
        assert work_item_row["closed_at"] is None
    engine.dispose()
    reset_engine_cache()


def test_task_summary_expires_when_confirm_fields_deadline_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_task_summary_expires_when_confirm_fields_deadline_passes
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit_payload = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )
    job_id = str(submit_payload["job_id"])
    expired_at = datetime.now(UTC) - timedelta(hours=1)

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(deadline_at=expired_at, updated_at=expired_at)
        )
        connection.execute(
            update(job_items)
            .where(job_items.c.job_id == job_id, job_items.c.item_key == "run_checker")
            .values(action_expires_at=expired_at, updated_at=expired_at)
        )
        connection.execute(
            update(work_items)
            .where(work_items.c.job_id == job_id)
            .values(deadline_at=expired_at, updated_at=expired_at)
        )

    query_response = client.get(
        f"/ocr/tasks/{job_id}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert query_response.status_code == 200
    assert query_response.json()["task_state"] == "expired"
    assert query_response.json()["required_action_type"] is None
    assert query_response.json()["job_version"] == 1
    assert query_response.json()["message_version"] == 4
    assert query_response.json()["action_token"] is None
    assert query_response.json()["action_expires_at"] is None
    summary = get_ocr_task_summary(company_id="company_demo", job_id=job_id)
    assert summary.is_expired is True
    assert summary.is_superseded is False
    assert summary.is_stale is True
    assert summary.stale_reason == "expired"
    assert summary.expired_reason == "user_action_deadline_exceeded"

    with get_engine().begin() as connection:
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        assert job_row["task_state"] == "expired"
        assert job_row["expired_reason"] == "user_action_deadline_exceeded"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["closed_at"] is not None

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "expired",
        ]

        audit_rows = (
            connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        )
        assert [row["action"] for row in audit_rows] == [
            "job.created",
            "job.requires_user_action",
            "job.expired",
        ]
    reset_engine_cache()


def test_confirm_fields_rejects_superseded_task_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_superseded_task_actions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit_payload = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )
    job_id = str(submit_payload["job_id"])
    guard_fields = _load_required_action_guard_fields("file_warn_1")

    with get_engine().begin() as connection:
        connection.execute(
            update(jobs).where(jobs.c.id == job_id).values(superseded_by_job_id="job_newer_1")
        )
    reset_engine_cache()

    with patch("keeya_api.application.ocr.dispatch_tool_call") as dispatch_mock:
        response = client.post(
            "/ocr/confirm-fields",
            json={
                "source_file_id": "file_warn_1",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "confirmed_fields": {
                    "invoice_date": "2026-04-01",
                    "amount_ttc": "120.50",
                },
                "override_reason": "manual confirmation",
                "locale": "fr-FR",
                "company_id": "company_demo",
                **guard_fields,
            },
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
        )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "SUPERSEDED_ACTION_TOKEN"
    dispatch_mock.assert_not_called()
    summary = get_ocr_task_summary(company_id="company_demo", job_id=job_id)
    assert summary.is_expired is True
    assert summary.is_superseded is True
    assert summary.is_stale is True
    assert summary.stale_reason == "superseded"
    assert summary.superseded_by_job_id == "job_newer_1"

    with get_engine().begin() as connection:
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        assert job_row["task_state"] == "expired"
        assert job_row["expired_reason"] == "superseded_by_newer_version"

        invoice_row = connection.execute(select(invoices)).mappings().one()
        assert invoice_row["confirmation_status"] == "pending_review"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["closed_at"] is not None

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "expired",
        ]

        audit_rows = (
            connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        )
        assert [row["action"] for row in audit_rows] == [
            "job.created",
            "job.requires_user_action",
            "job.expired",
        ]
    reset_engine_cache()


def test_upload_missing_file_action_rejects_superseded_task_as_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_upload_missing_file_action_rejects_superseded_task_as_stale
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit_payload = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="upload_missing_file",
            checker_message="A clearer file is required",
            reason_codes=["missing_invoice_date"],
        ),
    )
    job_id = str(submit_payload["job_id"])

    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(jobs)
            .where(jobs.c.id == job_id)
            .values(superseded_by_job_id="job_newer_upload_1")
        )

    with pytest.raises(StaleRequiredActionError):
        get_pending_required_action(
            company_id="company_demo",
            source_file_id="file_warn_1",
            action_type=RequiredActionType.UPLOAD_MISSING_FILE,
        )

    summary = get_ocr_task_summary(company_id="company_demo", job_id=job_id)
    assert summary.is_expired is True
    assert summary.is_superseded is True
    assert summary.is_stale is True
    assert summary.stale_reason == "superseded"
    assert summary.superseded_by_job_id == "job_newer_upload_1"
    engine.dispose()
    reset_engine_cache()


def test_request_cancel_marks_running_job_as_cancel_requested_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_request_cancel_marks_running_job_as_cancel_requested_only
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_queued_1",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    running_job = mark_job_running(submission.job_id)
    cancellation = request_job_cancel(
        company_id="company_demo",
        job_id=running_job.job_id,
        actor_id="user_finance_1",
    )
    assert cancellation.job_id == running_job.job_id
    summary = get_ocr_task_summary(company_id="company_demo", job_id=running_job.job_id)
    assert summary.task_state.value == "running"
    assert summary.cancel_requested is True
    assert summary.cancel_requested_by == "user_finance_1"
    assert summary.is_expired is False
    assert summary.is_superseded is False
    assert summary.is_stale is False
    assert summary.stale_reason is None

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == running_job.job_id)).mappings().one()
        )
        assert job_row["task_state"] == "running"
        assert job_row["cancel_requested"] is True
        assert job_row["cancel_requested_by"] == "user_finance_1"

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == ["accepted"]

        audit_rows = (
            connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        )
        assert [row["action"] for row in audit_rows] == [
            "job.created",
            "job.cancel_requested",
        ]
    engine.dispose()
    reset_engine_cache()


def test_request_cancel_cancels_requires_user_action_job_immediately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_request_cancel_cancels_requires_user_action_job_immediately
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    submit_payload = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )
    job_id = str(submit_payload["job_id"])

    cancellation = request_job_cancel(
        company_id="company_demo",
        job_id=job_id,
        actor_id="user_finance_1",
    )
    assert cancellation.job_id == job_id

    query_response = client.get(
        f"/ocr/tasks/{job_id}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert query_response.status_code == 200
    assert query_response.json()["task_state"] == "cancelled"
    assert query_response.json()["required_action_type"] is None

    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        assert job_row["task_state"] == "cancelled"
        assert job_row["cancel_requested"] is True
        assert job_row["cancel_requested_by"] == "user_finance_1"

        work_item_row = connection.execute(select(work_items)).mappings().one()
        assert work_item_row["closed_at"] is not None

        notification_rows = _task_workflow_notifications(connection)
        assert [row["event_type"] for row in notification_rows] == [
            "accepted",
            "requires_user_action",
            "cancelled",
        ]

        audit_rows = (
            connection.execute(select(audit_logs).order_by(audit_logs.c.created_at))
            .mappings()
            .all()
        )
        assert [row["action"] for row in audit_rows] == [
            "job.created",
            "job.requires_user_action",
            "job.cancelled",
        ]
    engine.dispose()
    reset_engine_cache()


@pytest.mark.parametrize(
    ("scenario", "job_values", "close_work_item"),
    [
        (
            "expired",
            {"task_state": "expired", "expired_reason": "deadline_elapsed"},
            True,
        ),
        (
            "superseded",
            {"superseded_by_job_id": "job_newer_version"},
            False,
        ),
        (
            "consumed",
            {},
            True,
        ),
        (
            "succeeded",
            {"task_state": "succeeded", "finished_at": datetime(2026, 4, 16, 12, 0, tzinfo=UTC)},
            True,
        ),
    ],
)
def test_ocr_requires_user_action_terminal_or_stale_rows_are_skipped_by_deadline_reminder_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    job_values: dict[str, object],
    close_work_item: bool,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_requires_user_action_terminal_or_stale_rows_are_skipped_by_deadline_reminder_runtime
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    client = TestClient(create_app())

    accepted_payload = _submit_parse_invoice_and_process(
        client=client,
        payload=_parse_invoice_payload(
            source_file_id="file_warn_1",
            source_channel="desktop",
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        skill_result=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    )

    reminder_now = datetime(2026, 4, 16, 12, 0, tzinfo=UTC)
    reminder_deadline = reminder_now + timedelta(hours=23)
    engine = create_engine(database_url)
    with engine.begin() as connection:
        base_notification = _latest_workflow_required_action_notification(
            connection,
            accepted_payload["job_id"],
        )

        connection.execute(
            update(jobs)
            .where(jobs.c.id == accepted_payload["job_id"])
            .values(deadline_at=reminder_deadline, **job_values)
        )
        connection.execute(
            update(notifications)
            .where(notifications.c.id == base_notification["id"])
            .values(deadline_at=reminder_deadline)
        )
        if close_work_item:
            # `consumed` 场景特意只通过共享表把 work item 关掉，
            # 不再借助 API summary 的二次收敛，目的是直接守住 reminder runtime
            # 自己的扫描谓词必须识别“动作已消费/已关闭”的约束。
            connection.execute(
                update(work_items)
                .where(work_items.c.job_id == accepted_payload["job_id"])
                .values(closed_at=reminder_now)
            )

    from keeya_worker.runtime.task_reminder import process_task_deadline_reminders

    assert process_task_deadline_reminders(now=reminder_now) == 0

    with engine.begin() as connection:
        reminder_rows = (
            connection.execute(
                select(notifications).where(
                    notifications.c.job_id == accepted_payload["job_id"],
                    notifications.c.event_type == "deadline_reminder",
                )
            )
            .mappings()
            .all()
        )
        assert reminder_rows == [], scenario
    engine.dispose()
    reset_engine_cache()
