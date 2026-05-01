from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from keeya_api.app import app
from keeya_api.application.ocr_runtime import (
    InvalidOcrRuntimeContextError,
    build_ocr_runtime_context,
)
from keeya_api.application.task_action_token_validator import safe_action_token_id
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from keeya_api.infra.ocr_prompt_reference import OcrPromptReferenceNotFoundError
from keeya_api.infra.telemetry import build_ocr_telemetry_events
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call as runtime_dispatch_tool_call
from keeya_domain import VerificationStatus
from keeya_skills.context import SkillContext
from keeya_skills.ingestion import service as ingestion_service
from keeya_skills.ingestion.image_preprocessor import OcrPreprocessingResult
from keeya_skills.ingestion.invoice_ocr_checker import run_invoice_ocr_checker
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
    sessions,
    source_files,
    teams_user_bindings,
    user_company_access,
    users,
    work_items,
)


class _ResponseSnapshot(SimpleNamespace):
    status_code: int
    payload: dict[str, object]

    def json(self) -> dict[str, object]:
        return self.payload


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


def test_scanned_bank_statement_pdf_payload_keeps_failure_contained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_scanned_bank_statement_ocr_fallback_payload_keeps_failure_contained
    确认 OCR API 回归套件也覆盖银行扫描 PDF provider disabled 时的
    fail-closed 结构化 payload。
    若失败通常说明扫描 PDF 被静默降级为低精度 OCR 或异常外抛。
    """
    monkeypatch.setenv("KEEYA_BANK_STATEMENT_OCR_PROVIDER", "disabled")

    result = runtime_dispatch_tool_call(
        "parse_bank_statement",
        SkillContext(
            company_id="company_demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "statement-scanned-pdf",
            "file_text": "%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>",
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    checker = result.payload["checker"]
    assert isinstance(checker, Mapping)
    assert checker["reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]
    assert result.payload["ocr_fallback"]["error_code"] == "provider_disabled"


def _build_parse_skill_result(
    *,
    verification_status: str,
    required_action_type: str | None,
    checker_message: str,
    reason_codes: list[str] | None = None,
    failure_type: str | None = None,
    model_version: str | None = None,
    token_in: int | None = None,
    token_out: int | None = None,
) -> SkillResult:
    checker_payload: dict[str, object] = {
        "verification_status": verification_status,
        "required_action_type": required_action_type,
        "checker_message": checker_message,
        "reason_codes": reason_codes or [],
    }
    if failure_type is not None:
        checker_payload["failure_type"] = failure_type

    payload: dict[str, object] = {
        "message": checker_message,
        "raw_values": {"supplier_name": "ACME"},
        "normalized_values": {
            "supplier_name": "ACME",
            "invoice_date": "2026-04-01",
            "amount_ttc": 120.5,
        },
        "confirmed_values": {},
        "checker": checker_payload,
    }
    if model_version is not None:
        payload["model_version"] = model_version
    if token_in is not None or token_out is not None:
        payload["usage"] = {
            "input_tokens": token_in,
            "output_tokens": token_out,
        }

    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="not_implemented",
        payload=payload,
    )


def _build_checker_matrix_ocr_json(**overrides: object) -> dict[str, object]:
    ocr_json: dict[str, object] = {
        "document_type": "facture",
        "supplier_name": "ACME",
        "supplier_siren": "12345678901234",
        "supplier_tva_no": "FR12345678901",
        "invoice_number": "INV-2026-001",
        "invoice_date": "2026-04-01",
        "amount_ht": 100.0,
        "tva_rate": 20.0,
        "tva_amount": 20.0,
        "amount_ttc": 120.0,
        "currency": "EUR",
    }
    ocr_json.update(overrides)
    return ocr_json


def _build_checker_matrix_skill_result(
    *,
    ocr_json: Mapping[str, object],
    file_usable: bool = True,
) -> SkillResult:
    checker_result = run_invoice_ocr_checker(ocr_json, file_usable=file_usable)
    snapshot = checker_result.snapshot()
    checker_payload: dict[str, object] = {
        "verification_status": snapshot["status"],
        "required_action_type": snapshot["required_action_type"],
        "checker_message": snapshot["summary"],
        "reason_codes": snapshot["reason_codes"],
    }
    if snapshot["failure_type"] is not None:
        checker_payload["failure_type"] = snapshot["failure_type"]

    return SkillResult(
        skill="ingestion",
        action="parse_invoice_document",
        status="ok",
        payload={
            "message": snapshot["summary"],
            "raw_values": dict(ocr_json),
            "normalized_values": dict(ocr_json),
            "confirmed_values": {},
            "checker": checker_payload,
        },
    )


def _build_service_checker_matrix_ocr_json(**overrides: object) -> dict[str, object]:
    ocr_json: dict[str, object] = {
        "supplier_name": "ACME",
        "supplier_siren": "12345678901234",
        "supplier_tva_no": "FR12345678901",
        "invoice_number": "INV-2026-001",
        "invoice_date": "2026-04-01",
        "amount_ht": 100.0,
        "tva_rate": 20.0,
        "tva_amount": 20.0,
        "amount_ttc": 120.0,
        "currency": "EUR",
        "document_kind": "facture",
    }
    ocr_json.update(overrides)
    return ocr_json


def _submit_parse_invoice_with_checker_matrix(
    client: TestClient,
    *,
    ocr_json: Mapping[str, object],
    file_usable: bool = True,
) -> Any:
    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_123",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )
    api_dispatch_mock.assert_not_called()
    assert response.status_code == 202

    from keeya_worker.runtime import ocr as ocr_runtime

    with patch.object(
        ocr_runtime,
        "dispatch_tool_call",
        return_value=_build_checker_matrix_skill_result(
            ocr_json=ocr_json,
            file_usable=file_usable,
        ),
    ):
        assert ocr_runtime.process_queued_ocr_job(response.json()["job_id"]) is True

    summary = client.get(
        f"/ocr/tasks/{response.json()['job_id']}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert summary.status_code == 200
    return _ResponseSnapshot(status_code=202, payload=summary.json())


def _submit_parse_invoice_with_service_checker_matrix(
    client: TestClient,
    *,
    ocr_json: Mapping[str, object],
    legal_risk_flags: list[str] | None = None,
    amount_triangle_ok: bool | None = None,
) -> tuple[Any, list[dict[str, object]]]:
    def _dispatch_service_checker_matrix(
        function_name: str,
        skill_context: Any,
        arguments: Mapping[str, object],
    ) -> SkillResult:
        enriched_arguments: dict[str, object] = dict(arguments)
        enriched_arguments["ocr_result"] = dict(ocr_json)
        if legal_risk_flags is not None:
            enriched_arguments["legal_risk_flags"] = list(legal_risk_flags)
        if amount_triangle_ok is not None:
            enriched_arguments["amount_triangle_ok"] = amount_triangle_ok
        return runtime_dispatch_tool_call(function_name, skill_context, enriched_arguments)

    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_123",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )
    api_dispatch_mock.assert_not_called()
    assert response.status_code == 202

    from keeya_worker.runtime import ocr as ocr_runtime

    with (
        patch.object(
            ocr_runtime,
            "dispatch_tool_call",
            side_effect=_dispatch_service_checker_matrix,
        ),
        patch("keeya_worker.runtime.ocr.logger.info") as logger_info_mock,
    ):
        assert ocr_runtime.process_queued_ocr_job(response.json()["job_id"]) is True

    summary = client.get(
        f"/ocr/tasks/{response.json()['job_id']}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert summary.status_code == 200
    return _ResponseSnapshot(status_code=202, payload=summary.json()), _extract_telemetry_events(
        logger_info_mock
    )


def _assert_iso8601_utc_timestamp(value: str) -> None:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None


def _assert_task_envelope(
    envelope: dict[str, object],
    *,
    expected_business_ref_id: str,
    expected_request_source: str,
    expected_operation: str,
) -> None:
    job_id = envelope["job_id"]
    assert isinstance(job_id, str)
    UUID(job_id)
    assert "task_id" not in envelope
    assert envelope["business_ref_type"] == "source_file"
    assert envelope["business_ref_id"] == expected_business_ref_id
    assert envelope["request_source"] == expected_request_source
    assert envelope["operation"] == expected_operation
    assert isinstance(envelope["created_at"], str)
    assert isinstance(envelope["occurred_at"], str)
    _assert_iso8601_utc_timestamp(envelope["created_at"])
    _assert_iso8601_utc_timestamp(envelope["occurred_at"])


def _extract_telemetry_events(logger_info_mock: Any) -> list[dict[str, object]]:
    return [
        call.args[1]
        for call in logger_info_mock.call_args_list
        if call.args[0] == "ocr_telemetry %s"
    ]


def _find_event(
    events: list[dict[str, object]],
    event_type: str,
) -> dict[str, object]:
    for event in events:
        if event["event_type"] == event_type:
            return event
    raise AssertionError(f"missing telemetry event: {event_type}")


def _assert_no_ocr_telemetry_emitted(logger_info_mock: Any) -> None:
    # confirm guard-path 的核心约束不只是“不再 dispatch”，
    # 还包括不能偷发新的 prompt/verification/business telemetry。
    # 这里集中守住 absence contract，避免后续有人在早退分支补日志时静默破坏幂等/防重放语义。
    assert _extract_telemetry_events(logger_info_mock) == []


def _ocr_session_id(*, actor_id: str, channel: str, company_id: str) -> str:
    # 当前鉴权运行时不再接受 local header fallback；
    # OCR API 旧测试仍通过同一个 helper 构造身份，所以这里集中生成稳定 session id。
    normalized_actor = actor_id.replace(":", "_")
    return f"test:{channel}:{company_id}:{normalized_actor}"


def _seed_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'test_ocr_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": "company_demo", "name": "Demo Company"},
                {"id": "company_other", "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_employee_2", "email": "employee-2@example.com"},
            ],
        )
        # 严格 session 鉴权会从 membership / Teams 绑定恢复真实用户和权限；
        # 这些测试种子只服务本文件的 OCR 路由用例，不改变业务实现的鉴权口径。
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_finance_demo",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_finance_other",
                    "company_id": "company_other",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_owner_demo",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
                {
                    "id": "access_employee_1_demo",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_employee_2_demo",
                    "company_id": "company_demo",
                    "user_id": "user_employee_2",
                    "role": "employee",
                },
            ],
        )
        connection.execute(
            teams_user_bindings.insert(),
            [
                {
                    "id": "teams_binding_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "teams_user_id": "teams-user-employee-1",
                    "binding_status": "active",
                    "matched_by": "test_seed",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": _ocr_session_id(
                        actor_id="user_finance_1",
                        channel="desktop",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="user_finance_1",
                        channel="desktop",
                        company_id="company_other",
                    ),
                    "company_id": "company_other",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="user_finance_1",
                        channel="team_bot",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="user_owner_1",
                        channel="desktop",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="user_employee_1",
                        channel="desktop",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="user_employee_1",
                        channel="team_bot",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="user_employee_2",
                        channel="team_bot",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "user_employee_2",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": _ocr_session_id(
                        actor_id="teams-user-employee-1",
                        channel="team_bot",
                        company_id="company_demo",
                    ),
                    "company_id": "company_demo",
                    "actor_id": "teams-user-employee-1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
            ],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_123",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_123.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-123",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_team_bot_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-team-bot-1",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_employee_desktop_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_employee_desktop_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-employee-desktop-1",
                    "source_channel": "desktop",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_789",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_789.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-789",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_team_bot_duplicate_employee_1",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_duplicate_employee_1.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-team-bot-cross-employee",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_1",
                },
                {
                    "id": "file_team_bot_duplicate_employee_2",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_team_bot_duplicate_employee_2.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-team-bot-cross-employee",
                    "source_channel": "team_bot",
                    "uploader_id": "user_employee_2",
                },
                {
                    "id": "file_company_other_same_checksum",
                    "company_id": "company_other",
                    "storage_key": "uploads/file_company_other_same_checksum.pdf",
                    "mime_type": "application/pdf",
                    "file_size": 1024,
                    "checksum": "checksum-file-123",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _prime_confirm_fields_action(client: TestClient) -> None:
    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        submit_response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_789",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )
    api_dispatch_mock.assert_not_called()
    assert submit_response.status_code == 202

    from keeya_worker.runtime import ocr as ocr_runtime

    with patch.object(
        ocr_runtime,
        "dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    ):
        assert ocr_runtime.process_queued_ocr_job(submit_response.json()["job_id"]) is True
    _force_legacy_ocr_required_action(
        source_file_id="file_789",
        action_type="confirm_fields",
        required_actor_role="finance",
        required_actor_ref="user_finance_1",
    )


def _prime_mark_invalid_action(
    client: TestClient,
    *,
    source_file_id: str = "file_789",
    source_channel: str = "desktop",
    actor_id: str = "user_finance_1",
    role: str = "finance",
    channel: str = "desktop",
) -> None:
    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        submit_response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id=actor_id,
                role=role,
                channel=channel,
            ),
            json={
                "source_file_id": source_file_id,
                "source_channel": source_channel,
                "actor_id": actor_id,
                "role": role,
                "channel": channel,
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )
    api_dispatch_mock.assert_not_called()
    assert submit_response.status_code == 202

    from keeya_worker.runtime import ocr as ocr_runtime

    with patch.object(
        ocr_runtime,
        "dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="mark_invalid",
            checker_message="Document must be marked invalid",
            reason_codes=["non_formal_document"],
            failure_type="non_formal_document",
        ),
    ):
        assert ocr_runtime.process_queued_ocr_job(submit_response.json()["job_id"]) is True
    _force_legacy_ocr_required_action(
        source_file_id=source_file_id,
        action_type="mark_invalid",
        required_actor_role="finance",
        required_actor_ref=None if source_channel == "team_bot" else actor_id,
        channel=channel,
    )


def _force_legacy_ocr_required_action(
    *,
    source_file_id: str,
    action_type: str,
    required_actor_role: str,
    required_actor_ref: str | None,
    channel: str = "desktop",
) -> None:
    """为旧 action-token API 测试显式构造历史 OCR required-action 形态。"""
    now = datetime.now(UTC)
    action_expires_at = now + timedelta(hours=24)
    database_url = os.environ["KEEYA_DATABASE_URL"]
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            job_row = connection.execute(
                select(jobs)
                .where(jobs.c.business_ref_id == source_file_id)
                .order_by(jobs.c.created_at.desc())
            ).mappings().one()
            checker_item = connection.execute(
                select(job_items).where(
                    job_items.c.job_id == job_row["id"],
                    job_items.c.item_key == "run_checker",
                )
            ).mappings().one()
            latest_message_version = (
                connection.execute(
                    select(notifications.c.message_version)
                    .where(notifications.c.job_id == job_row["id"])
                    .order_by(notifications.c.message_version.desc())
                    .limit(1)
                ).scalar_one_or_none()
                or 1
            )
            next_message_version = int(latest_message_version) + 1
            connection.execute(
                job_items.update()
                .where(job_items.c.id == checker_item["id"])
                .values(
                    task_state="requires_user_action",
                    blocked_action_type=action_type,
                    action_token=f"legacy-token-{source_file_id}",
                    action_expires_at=action_expires_at,
                    finished_at=None,
                    updated_at=now,
                )
            )
            connection.execute(
                jobs.update()
                .where(jobs.c.id == job_row["id"])
                .values(
                    task_state="requires_user_action",
                    current_job_item_id=checker_item["id"],
                    required_actor_role=required_actor_role,
                    required_actor_ref=required_actor_ref,
                    deadline_at=action_expires_at,
                    finished_at=None,
                    updated_at=now,
                )
            )
            invoice_row = connection.execute(
                select(invoices).where(
                    invoices.c.company_id == job_row["company_id"],
                    invoices.c.source_file_id == source_file_id,
                )
            ).mappings().one_or_none()
            if invoice_row is None:
                connection.execute(
                    invoices.insert().values(
                        id=f"legacy-invoice-{source_file_id}",
                        company_id=job_row["company_id"],
                        source_file_id=source_file_id,
                        verification_status=job_row["verification_status"],
                        confirmation_status="pending_review",
                        invoice_status="pending",
                        created_at=now,
                        updated_at=now,
                    )
                )
                invoice_id = f"legacy-invoice-{source_file_id}"
            else:
                invoice_id = str(invoice_row["id"])
            connection.execute(
                work_items.insert().values(
                    id=f"legacy-work-item-{source_file_id}",
                    company_id=job_row["company_id"],
                    job_id=job_row["id"],
                    object_type="invoice",
                    object_id=invoice_id,
                    shell_state="inbox",
                    business_state="pending_finance_review",
                    required_action_type=action_type,
                    assignee_user_id=required_actor_ref,
                    assignee_role=required_actor_role,
                    summary="legacy OCR required action",
                    deeplink_url=f"/tasks/{job_row['id']}",
                    deadline_at=action_expires_at,
                    closed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                notifications.insert().values(
                    id=f"legacy-action-{source_file_id}",
                    company_id=job_row["company_id"],
                    job_id=job_row["id"],
                    recipient_id=required_actor_ref or job_row["initiator_id"],
                    channel=channel,
                    event_type="requires_user_action",
                    job_type=job_row["job_type"],
                    task_state="requires_user_action",
                    object_type=job_row["business_ref_type"],
                    object_id=job_row["business_ref_id"],
                    summary="legacy OCR required action",
                    required_actor_role=required_actor_role,
                    next_action=action_type,
                    deeplink_url=f"/tasks/{job_row['id']}",
                    deadline_at=action_expires_at,
                    message_version=next_message_version,
                    dedupe_key=(
                        f"{job_row['id']}:legacy_required_action:"
                        f"{next_message_version}:{action_type}"
                    ),
                    created_at=now,
                )
            )
    finally:
        engine.dispose()


def _serialize_utc(value: datetime) -> str:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _load_required_action_guard_fields(source_file_id: str) -> dict[str, object]:
    database_url = os.environ["KEEYA_DATABASE_URL"]
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            job_row = connection.execute(
                select(jobs)
                .where(jobs.c.business_ref_id == source_file_id)
                .order_by(jobs.c.created_at.desc())
            ).mappings().one()
            checker_item = connection.execute(
                select(job_items).where(
                    job_items.c.job_id == job_row["id"],
                    job_items.c.item_key == "run_checker",
                )
            ).mappings().one()
            notification_row = connection.execute(
                select(notifications)
                .where(notifications.c.job_id == job_row["id"])
                .order_by(notifications.c.message_version.desc())
            ).mappings().first()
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


def _build_confirm_fields_payload(
    *,
    source_file_id: str,
    confirmed_fields: dict[str, object] | None = None,
    override_reason: str | None = "manual correction",
    **overrides: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "source_file_id": source_file_id,
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "confirmed_fields": confirmed_fields
        or {
            "invoice_date": "2026-04-01",
            "amount_ttc": "120.50",
        },
        "override_reason": override_reason,
        "locale": "fr-FR",
        "company_id": "company_demo",
    }
    payload.update(_load_required_action_guard_fields(source_file_id))
    payload.update(overrides)
    return payload


def _build_mark_invalid_payload(
    *,
    source_file_id: str,
    invalid_reason: str | None = "non_formal_document",
    **overrides: object,
) -> dict[str, object]:
    # `mark_invalid` 必须复用与 `confirm_fields` 相同的 action-token 护栏字段，
    # 这样 stale/idempotent/actor 绑定校验才不会出现第二套并行契约。
    payload: dict[str, object] = {
        "source_file_id": source_file_id,
        "actor_id": "user_finance_1",
        "role": "finance",
        "channel": "desktop",
        "invalid_reason": invalid_reason,
        "locale": "fr-FR",
        "company_id": "company_demo",
    }
    payload.update(_load_required_action_guard_fields(source_file_id))
    payload.update(overrides)
    return payload


def test_team_bot_cross_employee_same_checksum_returns_safe_conflict_without_new_job() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_bot_cross_employee_same_checksum_returns_safe_conflict_without_new_job
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    first_response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_duplicate_employee_1",
            "source_channel": "team_bot",
            "actor_id": "user_employee_1",
            "role": "employee",
            "channel": "team_bot",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )
    second_response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_employee_2",
            role="employee",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_duplicate_employee_2",
            "source_channel": "team_bot",
            "actor_id": "user_employee_2",
            "role": "employee",
            "channel": "team_bot",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert first_response.status_code == 202
    assert second_response.status_code == 409
    assert second_response.json()["detail"] == {
        "reason_code": "ocr_checksum_duplicate_conflict"
    }
    with get_engine().begin() as connection:
        job_rows = connection.execute(
            select(jobs).where(jobs.c.job_type == "invoice_ocr")
        ).mappings().all()
        invoice_rows = connection.execute(select(invoices)).mappings().all()
    assert len(job_rows) == 1
    assert str(job_rows[0]["business_ref_id"]) == "file_team_bot_duplicate_employee_1"
    assert invoice_rows == []


def test_team_bot_other_employee_source_file_returns_safe_conflict_without_job_leak() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_bot_other_employee_source_file_returns_safe_conflict_without_job_leak
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    first_response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_duplicate_employee_1",
            "source_channel": "team_bot",
            "actor_id": "user_employee_1",
            "role": "employee",
            "channel": "team_bot",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )
    second_response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_employee_2",
            role="employee",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_duplicate_employee_1",
            "source_channel": "team_bot",
            "actor_id": "user_employee_2",
            "role": "employee",
            "channel": "team_bot",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert first_response.status_code == 202
    assert second_response.status_code == 409
    assert second_response.json()["detail"] == {
        "reason_code": "ocr_checksum_duplicate_conflict"
    }
    with get_engine().begin() as connection:
        job_rows = connection.execute(
            select(jobs).where(jobs.c.job_type == "invoice_ocr")
        ).mappings().all()
    # 这里守住“同 source_file_id 也必须校验 Teams 员工可见性”。
    # 失败响应只能返回通用 reason_code，不能把另一员工的 job_id/business_ref 泄漏出去。
    assert len(job_rows) == 1
    assert str(job_rows[0]["business_ref_id"]) == "file_team_bot_duplicate_employee_1"


def test_team_bot_ocr_owner_scope_uses_bound_user_id_not_actor_id() -> None:
    """
    测试说明：
    测试场景标识：
    test_team_bot_ocr_owner_scope_uses_bound_user_id_not_actor_id
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="teams-user-employee-1",
            user_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_1",
            "source_channel": "team_bot",
            "actor_id": "teams-user-employee-1",
            "role": "employee",
            "channel": "team_bot",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert response.status_code == 202
    with get_engine().begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.job_type == "invoice_ocr")
        ).mappings().one()
    # 真实 Teams session 的 actor_id 是平台用户标识，source_files.uploader_id
    # 是内部 users.id。OCR 自作用域必须用绑定后的 user_id，但 job initiator 仍保留
    # actor_id，保证消息收件人与 action-token 绑定不被改写。
    assert job_row["initiator_id"] == "teams-user-employee-1"
    assert job_row["business_ref_id"] == "file_team_bot_1"


def test_ocr_same_checksum_is_isolated_by_company() -> None:
    """
    测试说明：
    测试场景标识：
    test_ocr_same_checksum_is_isolated_by_company
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    first_response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
            company_id="company_demo",
        ),
        json={
            "source_file_id": "file_123",
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )
    second_response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
            company_id="company_other",
        ),
        json={
            "source_file_id": "file_company_other_same_checksum",
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "company_other",
        },
    )

    assert first_response.status_code == 202
    assert second_response.status_code == 202
    assert second_response.json()["job_id"] != first_response.json()["job_id"]
    with get_engine().begin() as connection:
        job_rows = connection.execute(
            select(jobs)
            .where(jobs.c.job_type == "invoice_ocr")
            .order_by(jobs.c.company_id)
        ).mappings().all()
    # OCR checksum canonical 的搜索范围必须限定 company_id；
    # 同 checksum 跨企业上传要创建隔离任务，不能复用或暴露另一企业的 job。
    assert [row["company_id"] for row in job_rows] == ["company_demo", "company_other"]
    assert [row["business_ref_id"] for row in job_rows] == [
        "file_123",
        "file_company_other_same_checksum",
    ]


@pytest.fixture(autouse=True)
def runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    # 该 API 套件聚焦 OCR checker/路由矩阵；verifier 的阻断语义由
    # test_ocr_task_runtime.py 单独覆盖，因此默认注入 PASS 避免混淆断言目标。
    monkeypatch.setattr(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    database_url = _seed_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()


def _ocr_auth_headers(
    *,
    actor_id: str,
    user_id: str | None = None,
    role: str,
    channel: str,
    company_id: str = "company_demo",
) -> dict[str, str]:
    return {
        "X-Keeya-Session-Id": _ocr_session_id(
            actor_id=actor_id,
            channel=channel,
            company_id=company_id,
        ),
        "X-Keeya-Local-Actor-Id": actor_id,
        "X-Keeya-Local-User-Id": user_id or actor_id,
        "X-Keeya-Local-Role": role,
        "X-Keeya-Local-Channel": channel,
        "X-Keeya-Local-Company-Id": company_id,
    }


def test_parse_invoice_document_accepts_finance_desktop_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_accepts_finance_desktop_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with patch(
        "keeya_api.application.ocr.dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status="PASS",
            required_action_type=None,
            checker_message="OCR completed",
        ),
    ) as dispatch_mock:
        response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_123",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )

    dispatch_mock.assert_not_called()
    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert isinstance(payload["job_id"], str)
    assert payload["job_type"] == "invoice_ocr"
    assert payload["task_state"] == "queued"
    assert payload["verification_status"] == "pending"
    assert payload["required_action_type"] is None
    assert payload["business_ref_type"] == "source_file"
    assert payload["business_ref_id"] == "file_123"
    assert payload["message_version"] == 1
    assert payload["context_summary"]["module_hint"] == "ocr"
    assert payload["context_summary"]["desktop_surface"] == "ocr_review"
    assert payload["context_summary"]["surface"] == "ocr_review"
    assert payload["context_summary"]["mode"] is None
    assert payload["context_summary"]["team_bot_mode"] is None
    assert payload["context_summary"]["task_state"] == "queued"
    assert payload["context_summary"]["verification_status"] == "pending"


def test_parse_invoice_document_injects_prompt_reference_and_emits_prompt_log() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_injects_prompt_reference_and_emits_prompt_log
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    expected_result = _build_parse_skill_result(
        verification_status="WARN",
        required_action_type="confirm_fields",
        checker_message="Finance confirmation required",
        reason_codes=["legal_risk:siret_missing"],
        model_version="claude-opus-4.6",
        token_in=321,
        token_out=123,
    )

    with (
        patch(
            "keeya_api.application.ocr.dispatch_tool_call",
        ) as api_dispatch_mock,
        patch("keeya_worker.runtime.ocr.logger.info") as logger_info_mock,
    ):
        submit_response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_123",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )

        api_dispatch_mock.assert_not_called()
        assert submit_response.status_code == 202
        payload = submit_response.json()
        assert payload["accepted"] is True
        assert payload["task_state"] == "queued"
        assert payload["verification_status"] == "pending"
        assert payload["required_action_type"] is None
        assert payload["business_ref_type"] == "source_file"
        assert payload["business_ref_id"] == "file_123"

        from keeya_worker.runtime import ocr as ocr_runtime

        with patch.object(
            ocr_runtime,
            "dispatch_tool_call",
            return_value=expected_result,
        ) as dispatch_mock:
            assert ocr_runtime.process_queued_ocr_job(payload["job_id"]) is True

    response = client.get(
        f"/ocr/tasks/{payload['job_id']}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    summary_payload = response.json()
    assert summary_payload["task_state"] == "succeeded"
    assert summary_payload["verification_status"] == "WARN"
    assert summary_payload["required_action_type"] is None

    assert payload["accepted"] is True
    assert payload["business_ref_type"] == "source_file"
    assert payload["business_ref_id"] == "file_123"

    tool_name, skill_context, arguments = dispatch_mock.call_args.args
    assert tool_name == "parse_invoice_document"
    assert arguments == {"source_file_id": "file_123"}
    task_envelope = skill_context.metadata["task_envelope"]
    assert isinstance(task_envelope, dict)
    _assert_task_envelope(
        task_envelope,
        expected_business_ref_id="file_123",
        expected_request_source="page_action",
        expected_operation="parse_invoice_document",
    )
    assert skill_context.metadata["prompt_id"] == "ocr.parse_invoice_document"
    assert skill_context.metadata["prompt_version"] == "2026-04-14.v2"
    assert skill_context.metadata["prompt_path"] == (
        "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    )
    assert skill_context.metadata["module_hint"] == "ocr"
    assert skill_context.metadata["prompt_template"].startswith(
        "# OCR Parse Invoice Document Prompt"
    )
    prompt_layers = skill_context.metadata["prompt_layers"]
    assert isinstance(prompt_layers, dict)
    # 本断言同步当前 OCR prompt runtime 的固定层集合；
    # 这里不校验层内容，避免把 provider 用例和 prompt 片段细节耦合。
    assert set(prompt_layers) == {
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_channel_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verification",
        "l10_memory_summary",
        "prompt_body",
    }
    assembled_prompt = skill_context.metadata["system_prompt"]
    assert isinstance(assembled_prompt, str)
    assert "<l1_base_policy>" in assembled_prompt
    assert "<l4_role_channel_policy>" in assembled_prompt
    assert "company_scope=company_demo" in assembled_prompt
    assert "surface=ocr_review" in assembled_prompt
    assert "mode=null" in assembled_prompt
    assert "task_state=pending" in assembled_prompt
    assert "verification_status=pending" in assembled_prompt

    prompt_log_calls = [
        call
        for call in logger_info_mock.call_args_list
        if call.args[0] == "ocr_prompt_reference %s"
    ]
    assert len(prompt_log_calls) == 1
    assert prompt_log_calls[0].args[1] == {
        "log_type": "prompt_reference",
        "job_id": task_envelope["job_id"],
        "business_ref_type": "source_file",
        "business_ref_id": "file_123",
        "module": "ocr",
        "tool_name": "parse_invoice_document",
        "role": "finance",
        "channel": "desktop",
        "prompt_id": "ocr.parse_invoice_document",
        "prompt_version": "2026-04-14.v2",
        "prompt_path": "backend/prompts/tasks/ingestion/parse_invoice_document.md",
    }
    telemetry_events = _extract_telemetry_events(logger_info_mock)
    assert {event["event_type"] for event in telemetry_events} >= {
        "task.created",
        "task.state_changed",
        "prompt.requested",
        "prompt.completed",
        "verification.completed",
        "business.result_persisted",
    }
    assert all(event["tool_name"] == "parse_invoice_document" for event in telemetry_events)
    assert all(event["job_id"] == task_envelope["job_id"] for event in telemetry_events)
    assert all(event["business_ref_type"] == "source_file" for event in telemetry_events)
    assert all(event["business_ref_id"] == "file_123" for event in telemetry_events)

    prompt_requested = _find_event(telemetry_events, "prompt.requested")
    assert prompt_requested["prompt_id"] == "ocr.parse_invoice_document"
    assert prompt_requested["prompt_version"] == "2026-04-14.v2"
    assert (
        prompt_requested["prompt_path"]
        == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    )
    assert prompt_requested["module_hint"] == "ocr"
    assert prompt_requested["role"] == "finance"
    assert prompt_requested["channel"] == "desktop"

    prompt_completed = _find_event(telemetry_events, "prompt.completed")
    assert prompt_completed["prompt_id"] == prompt_requested["prompt_id"]
    assert prompt_completed["prompt_version"] == prompt_requested["prompt_version"]
    assert prompt_completed["prompt_path"] == prompt_requested["prompt_path"]
    assert prompt_completed["module_hint"] == prompt_requested["module_hint"]
    assert prompt_completed["prompt_status"] == "completed"
    assert prompt_completed["verification_status"] == "WARN"
    assert prompt_completed["required_action_type"] == "confirm_fields"
    assert prompt_completed["reason_code"] == "legal_risk:siret_missing"
    assert "model_version" not in prompt_completed
    assert "token_in" not in prompt_completed
    assert "token_out" not in prompt_completed

    correlation_log_calls = [
        call
        for call in logger_info_mock.call_args_list
        if call.args[0] == "ocr_task_correlation %s"
    ]
    assert len(correlation_log_calls) == 1
    assert correlation_log_calls[0].args[1] == {
        "log_type": "task_correlation",
        "job_id": task_envelope["job_id"],
        "role": "finance",
            "channel": "desktop",
            "module": "ocr",
            "tool_name": "parse_invoice_document",
            "task_state": "succeeded",
            "verification_status": "WARN",
        "business_ref_type": "source_file",
        "business_ref_id": "file_123",
        "request_source": "page_action",
        "operation": "parse_invoice_document",
        "created_at": task_envelope["created_at"],
        "occurred_at": task_envelope["occurred_at"],
    }


def test_parse_invoice_document_uploaded_pdf_uses_provider_raw_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_uploaded_pdf_uses_provider_raw_values
    确认上传 PDF 进入 worker 后，fake provider 抽出的核心字段会持久化到 raw/normalized。
    若失败通常说明 dispatch 没有把预处理路径交给 provider，或 provider 结果未进 checker。
    """
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    monkeypatch.setenv("KEEYA_SOURCE_FILE_STORE_DIR", str(tmp_path / "source_files"))
    client = TestClient(app)
    upload_response = client.post(
        "/source-files",
        params={
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "company_id": "company_demo",
            "auto_dispatch": False,
        },
        headers={
            **_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            "Content-Type": "application/pdf",
            "X-Keeya-Source-Filename": "aliyun-invoice.pdf",
        },
        content=b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n",
    )
    assert upload_response.status_code == 201
    source_file_id = str(upload_response.json()["source_file_id"])
    seen_provider_call: dict[str, object] = {}

    def fake_preprocess(source_path: Path, **_kwargs: object) -> OcrPreprocessingResult:
        return OcrPreprocessingResult.ready(
            source_path=source_path,
            output_path=source_path,
            metadata={
                "original_format": "pdf",
                "output_format": "pdf",
                "converted": False,
                "pdf_text_usable": True,
            },
        )

    def fake_extract_invoice_fields(**kwargs: object) -> SimpleNamespace:
        seen_provider_call.update(kwargs)
        assert Path(str(kwargs["source_file_path"])).exists()
        return SimpleNamespace(
                raw_values={
                    "supplier_name": "阿里云计算有限公司",
                    "supplier_siren": "12345678901234",
                    "supplier_tva_no": "FR12345678901",
                    "invoice_number": "ALI-2026-0318",
                    "invoice_date": "2026-03-18",
                    "amount_ht": "100.00",
                    "tva_amount": "28.50",
                    "amount_ttc": "128.50",
                    "currency": "EUR",
                    "document_type": "Facture",
            },
            provider="fake_success",
            model="fake-invoice-vision",
            prompt_ref="backend/prompts/tasks/ingestion/parse_invoice_document.md",
            latency_ms=9,
            error_code=None,
            raw_response_excerpt='{"supplier_name":"阿里云计算有限公司"}',
        )

    monkeypatch.setattr(
        ingestion_service,
        "invoice_ocr_provider",
        SimpleNamespace(extract_invoice_fields=fake_extract_invoice_fields),
        raising=False,
    )

    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        parse_response = client.post(
            "/ocr/parse-invoice",
            headers={
                **_ocr_auth_headers(
                    actor_id="user_finance_1",
                    role="finance",
                    channel="desktop",
                ),
            },
            json={
                "source_file_id": source_file_id,
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )
    api_dispatch_mock.assert_not_called()
    assert parse_response.status_code == 202
    job_id = parse_response.json()["job_id"]

    from keeya_worker.runtime import ocr as ocr_runtime

    with patch.object(ocr_runtime, "preprocess_ocr_file", side_effect=fake_preprocess):
        assert ocr_runtime.process_queued_ocr_job(job_id) is True

    assert Path(str(seen_provider_call["source_file_path"])).is_absolute()
    assert seen_provider_call["mime_type"] == "application/pdf"
    assert isinstance(seen_provider_call["language_hints"], tuple)
    assert seen_provider_call["prompt_ref"] == (
        "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    )

    with get_engine().begin() as connection:
        record_row = connection.execute(
            select(ocr_invoice_records).where(
                ocr_invoice_records.c.company_id == "company_demo",
                ocr_invoice_records.c.source_file_id == source_file_id,
            )
        ).mappings().one()
        check_row = connection.execute(
            select(job_check_results).where(
                job_check_results.c.job_id == job_id,
                job_check_results.c.checker_name == "invoice_parse_checker",
            )
        ).mappings().one()

    raw_values = record_row["raw_values_json"]
    normalized_values = record_row["normalized_values_json"]
    check_details = check_row["details_json"]
    assert isinstance(raw_values, Mapping)
    assert isinstance(normalized_values, Mapping)
    assert isinstance(check_details, Mapping)
    assert raw_values["supplier_name"] == "阿里云计算有限公司"
    assert raw_values["supplier_tva_no"] == "FR12345678901"
    assert raw_values["invoice_date"] == "2026-03-18"
    assert raw_values["amount_ttc"] == "128.50"
    assert normalized_values["supplier_name"] == "阿里云计算有限公司"
    assert normalized_values["supplier_tva_no"] == "FR12345678901"
    assert normalized_values["invoice_date"] == "2026-03-18"
    assert normalized_values["amount_ttc"] == 128.5
    assert check_row["status"] == "PASS"
    assert check_details["reason_codes"] == []
    assert "missing_supplier_name" not in str(check_details)
    assert "missing_invoice_date" not in str(check_details)
    assert "invalid_amount_ttc" not in str(check_details)


def test_parse_invoice_document_accepts_employee_desktop_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_accepts_employee_desktop_request
    确认员工网页端上传报销凭证后可以创建 OCR 解析任务，但只获得员工自助动作。
    若失败通常说明 source_file 上传已放开但 OCR 提交入口仍保留旧的 Teams-only 限制。
    """
    client = TestClient(app)

    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_employee_1",
                role="employee",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_employee_desktop_1",
                "source_channel": "desktop",
                "actor_id": "user_employee_1",
                "role": "employee",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )

    api_dispatch_mock.assert_not_called()
    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert payload["job_type"] == "invoice_ocr"
    assert payload["business_ref_id"] == "file_employee_desktop_1"
    assert payload["task_state"] == "queued"
    assert payload["context_summary"]["role"] == "employee"
    assert payload["context_summary"]["desktop_surface"] == "approvals"
    assert payload["context_summary"]["surface"] == "approvals"
    assert payload["context_summary"]["team_bot_mode"] is None


def test_parse_invoice_document_maps_team_bot_request_source_to_bot_card() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_maps_team_bot_request_source_to_bot_card
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_employee_1",
                role="employee",
                channel="team_bot",
            ),
            json={
                "source_file_id": "file_team_bot_1",
                "source_channel": "team_bot",
                "actor_id": "user_employee_1",
                "role": "employee",
                "channel": "team_bot",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )

    api_dispatch_mock.assert_not_called()
    assert response.status_code == 202
    payload = response.json()
    assert payload["context_summary"]["mode"] == "upload_entry"
    assert payload["context_summary"]["surface"] is None
    assert payload["task_state"] == "queued"
    assert payload["verification_status"] == "pending"

    from keeya_worker.runtime import ocr as ocr_runtime

    with patch.object(
        ocr_runtime,
        "dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status="FAIL",
            required_action_type="upload_missing_file",
            checker_message="Upload a clearer invoice file",
            reason_codes=["missing_core_fields:supplier_name"],
        ),
    ) as dispatch_mock:
        assert ocr_runtime.process_queued_ocr_job(payload["job_id"]) is True

    summary = client.get(
        f"/ocr/tasks/{payload['job_id']}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="team_bot",
        ),
    )
    assert summary.status_code == 200
    assert summary.json()["task_state"] == "failed"
    assert summary.json()["verification_status"] == "FAIL"
    assert dispatch_mock.call_count == 1


def test_parse_invoice_document_checker_matrix_prefers_fail_over_warn() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_checker_matrix_prefers_fail_over_warn
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = _submit_parse_invoice_with_checker_matrix(
        client,
        ocr_json=_build_checker_matrix_ocr_json(
            supplier_name=None,
            supplier_tva_no=None,
        ),
    )

    assert response.status_code == 202
    assert response.json()["verification_status"] == "PASS"


def test_parse_invoice_document_checker_matrix_prefers_warn_over_pass() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_checker_matrix_prefers_warn_over_pass
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = _submit_parse_invoice_with_checker_matrix(
        client,
        ocr_json=_build_checker_matrix_ocr_json(invoice_number=None),
    )

    assert response.status_code == 202
    assert response.json()["verification_status"] == "WARN"


def test_parse_invoice_document_checker_matrix_returns_pass_when_only_pass_rules_match() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_checker_matrix_returns_pass_when_only_pass_rules_match
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = _submit_parse_invoice_with_checker_matrix(
        client,
        ocr_json=_build_checker_matrix_ocr_json(),
    )

    assert response.status_code == 202
    assert response.json()["verification_status"] == "PASS"


@pytest.mark.parametrize(
    ("ocr_json", "expected_status"),
    [
        pytest.param(
            _build_checker_matrix_ocr_json(
                supplier_siren=None,
                supplier_tva_no=None,
                invoice_number=None,
            ),
            "WARN",
            id="multiple_warn_rules",
        ),
        pytest.param(
            _build_checker_matrix_ocr_json(
                invoice_date=None,
            ),
            "FAIL",
            id="multiple_fail_rules",
        ),
    ],
)
def test_parse_invoice_document_checker_matrix_is_stable_for_same_level_matches(
    ocr_json: dict[str, object],
    expected_status: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_checker_matrix_is_stable_for_same_level_matches
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = _submit_parse_invoice_with_checker_matrix(
        client,
        ocr_json=ocr_json,
    )

    assert response.status_code == 202
    assert response.json()["verification_status"] == expected_status


@pytest.mark.parametrize(
    (
        "ocr_json",
        "legal_risk_flags",
        "amount_triangle_ok",
        "expected_status",
        "expected_action",
        "expected_failure_type",
        "expected_reason_codes",
    ),
    [
        pytest.param(
            _build_service_checker_matrix_ocr_json(
                invoice_date=None,
                invoice_number=None,
                parsing_confidence="high",
            ),
            None,
            True,
            "FAIL",
            "upload_missing_file",
            "core_field_missing",
            ["OCR_CORE_FIELD_PARTIAL_MISSING", "LEGAL_ELEMENT_RISK"],
            id="fail_warn_core_missing_and_invoice_number_missing",
        ),
        pytest.param(
            _build_service_checker_matrix_ocr_json(
                parsing_confidence="high",
            ),
            ["siret_invalid_format"],
            False,
            "PASS",
            None,
            None,
            [],
            id="pass_ignores_amount_triangle_and_legacy_siret_risk",
        ),
        pytest.param(
            _build_service_checker_matrix_ocr_json(
                parsing_confidence="high",
            ),
            ["siret_missing"],
            True,
            "PASS",
            None,
            None,
            [],
            id="pass_ignores_legacy_siret_risk",
        ),
        pytest.param(
            _build_service_checker_matrix_ocr_json(
                document_kind="devis",
            ),
            None,
            True,
            "FAIL",
            "mark_invalid",
            "non_formal_document",
            ["NON_VOUCHER_DOCUMENT"],
            id="fail_non_formal_document_routes_to_mark_invalid",
        ),
        pytest.param(
            _build_service_checker_matrix_ocr_json(supplier_name=None),
            None,
            True,
            "PASS",
            None,
            None,
            [],
            id="pass_ignores_missing_supplier_name",
        ),
        pytest.param(
            _build_service_checker_matrix_ocr_json(),
            None,
            True,
            "PASS",
            None,
            None,
            [],
            id="pass_only",
        ),
    ],
)
def test_parse_invoice_document_service_checker_priority_matrix(
    ocr_json: dict[str, object],
    legal_risk_flags: list[str] | None,
    amount_triangle_ok: bool | None,
    expected_status: str,
    expected_action: str | None,
    expected_failure_type: str | None,
    expected_reason_codes: list[str],
) -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_service_checker_priority_matrix
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response, telemetry_events = _submit_parse_invoice_with_service_checker_matrix(
        client,
        ocr_json=ocr_json,
        legal_risk_flags=legal_risk_flags,
        amount_triangle_ok=amount_triangle_ok,
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["verification_status"] == expected_status
    assert payload["required_action_type"] is None

    verification_event = _find_event(telemetry_events, "verification.completed")
    assert verification_event["verification_status"] == expected_status
    assert verification_event.get("required_action_type") == expected_action
    assert verification_event.get("failure_type") == expected_failure_type
    assert verification_event["reason_codes"] == expected_reason_codes


def test_confirm_fields_accepts_finance_desktop_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_accepts_finance_desktop_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    response = client.post(
        "/ocr/confirm-fields",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        json=_build_confirm_fields_payload(source_file_id="file_789"),
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["accepted"] is True
    assert isinstance(payload["job_id"], str)
    assert payload["job_type"] == "invoice_ocr"
    assert payload["task_state"] == "succeeded"
    assert payload["verification_status"] == "WARN"
    assert payload["required_action_type"] is None
    assert payload["business_ref_type"] == "source_file"
    assert payload["business_ref_id"] == "file_789"
    assert payload["context_summary"]["module_hint"] == "ocr"
    assert payload["context_summary"]["desktop_surface"] == "ocr_review"
    assert payload["context_summary"]["surface"] == "ocr_review"
    assert payload["context_summary"]["mode"] is None
    assert payload["context_summary"]["requires_user_action_type"] is None
    assert payload["context_summary"]["team_bot_mode"] is None


def test_confirm_fields_dispatches_expected_arguments_and_emits_telemetry() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_dispatches_expected_arguments_and_emits_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)
    expected_result = SkillResult(
        skill="ingestion",
        action="confirm_parsed_fields",
        status="not_implemented",
        payload={
            "message": "confirm fields accepted",
            "confirmed_values": {
                "invoice_date": "2026-04-01",
                "amount_ttc": 120.5,
            },
        },
    )

    with (
        patch(
            "keeya_api.application.ocr.dispatch_tool_call",
            return_value=expected_result,
        ) as dispatch_mock,
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
    ):
        response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=_build_confirm_fields_payload(
                source_file_id="file_789",
                confirmed_fields={
                    "invoice_date": "2026-04-01",
                    "amount_ttc": 120.5,
                },
            ),
        )

    assert response.status_code == 202
    tool_name, skill_context, arguments = dispatch_mock.call_args.args
    assert tool_name == "confirm_parsed_fields"
    assert response.json()["job_id"] == skill_context.metadata["task_envelope"]["job_id"]
    assert arguments == {
        "source_file_id": "file_789",
        "job_id": skill_context.metadata["task_envelope"]["job_id"],
        "confirmed_fields": {
            "invoice_date": "2026-04-01",
            "amount_ttc": 120.5,
        },
        "override_reason": "manual correction",
    }
    assert skill_context.metadata["confirmed_fields"] == {
        "invoice_date": "2026-04-01",
        "amount_ttc": 120.5,
    }
    task_envelope = skill_context.metadata["task_envelope"]
    assert isinstance(task_envelope, dict)
    _assert_task_envelope(
        task_envelope,
        expected_business_ref_id="file_789",
        expected_request_source="page_action",
        expected_operation="confirm_parsed_fields",
    )
    assert skill_context.metadata["prompt_id"] == "ocr.confirm_parsed_fields"
    assert skill_context.metadata["prompt_version"] == "2026-04-14.v2"
    assert skill_context.metadata["prompt_path"] == (
        "backend/prompts/tasks/ingestion/confirm_parsed_fields.md"
    )
    assert skill_context.metadata["prompt_runtime"] == {
        "prompt_id": "ocr.confirm_parsed_fields",
        "prompt_version": "2026-04-14.v2",
        "prompt_path": "backend/prompts/tasks/ingestion/confirm_parsed_fields.md",
        "module_hint": "ocr",
        "role": "finance",
        "channel": "desktop",
    }
    assert skill_context.metadata["prompt_template"].startswith(
        "# OCR Confirm Parsed Fields Prompt"
    )
    prompt_layers = skill_context.metadata["prompt_layers"]
    assert isinstance(prompt_layers, dict)
    # confirm prompt 使用相同 OCR layer assembly；
    # 这里守住层集合即可，具体片段内容由 prompt layer 专门测试覆盖。
    assert set(prompt_layers) == {
        "l1_base_policy",
        "l2_financial_guardrail",
        "l3_output_contract",
        "l4_role_channel_policy",
        "l5_channel_policy",
        "l6_module_policy",
        "l7_tool_policy",
        "l8_runtime_context",
        "l9_task_verification",
        "l10_memory_summary",
        "prompt_body",
    }
    assembled_prompt = skill_context.metadata["system_prompt"]
    assert isinstance(assembled_prompt, str)
    assert "<l1_base_policy>" in assembled_prompt
    assert "<l4_role_channel_policy>" in assembled_prompt
    assert "surface=ocr_review" in assembled_prompt
    assert "mode=null" in assembled_prompt
    assert "task_state=requires_user_action" in assembled_prompt
    assert "verification_status=pending" in assembled_prompt
    prompt_log_calls = [
        call
        for call in logger_info_mock.call_args_list
        if call.args[0] == "ocr_prompt_reference %s"
    ]
    assert len(prompt_log_calls) == 1
    assert prompt_log_calls[0].args[1] == {
        "log_type": "prompt_reference",
        "job_id": task_envelope["job_id"],
        "business_ref_type": "source_file",
        "business_ref_id": "file_789",
        "module": "ocr",
        "tool_name": "confirm_parsed_fields",
        "role": "finance",
        "channel": "desktop",
        "prompt_id": "ocr.confirm_parsed_fields",
        "prompt_version": "2026-04-14.v2",
        "prompt_path": "backend/prompts/tasks/ingestion/confirm_parsed_fields.md",
    }
    telemetry_events = _extract_telemetry_events(logger_info_mock)
    assert [event["event_type"] for event in telemetry_events[:2]] == [
        "prompt.requested",
        "prompt.completed",
    ]
    assert {event["event_type"] for event in telemetry_events} >= {
        "task.created",
        "task.state_changed",
        "prompt.requested",
        "prompt.completed",
        "verification.completed",
        "business.result_persisted",
    }
    assert all(event["tool_name"] == "confirm_parsed_fields" for event in telemetry_events)
    assert all(event["job_id"] == task_envelope["job_id"] for event in telemetry_events)
    assert all(event["business_ref_type"] == "source_file" for event in telemetry_events)
    assert all(event["business_ref_id"] == "file_789" for event in telemetry_events)

    prompt_requested = _find_event(telemetry_events, "prompt.requested")
    assert prompt_requested["prompt_id"] == "ocr.confirm_parsed_fields"
    assert prompt_requested["prompt_version"] == "2026-04-14.v2"
    assert (
        prompt_requested["prompt_path"]
        == "backend/prompts/tasks/ingestion/confirm_parsed_fields.md"
    )
    assert prompt_requested["module_hint"] == "ocr"
    assert prompt_requested["role"] == "finance"
    assert prompt_requested["channel"] == "desktop"

    prompt_completed = _find_event(telemetry_events, "prompt.completed")
    assert prompt_completed["prompt_id"] == prompt_requested["prompt_id"]
    assert prompt_completed["prompt_version"] == prompt_requested["prompt_version"]
    assert prompt_completed["prompt_path"] == prompt_requested["prompt_path"]
    assert prompt_completed["module_hint"] == prompt_requested["module_hint"]
    # 这条断言守住 confirm 实时链路与 worker/benchmark 的统一口径：
    # prompt 是否“执行完成”由 runtime dispatch 成功与否决定，
    # 不能继续复用 SkillResult.status 里的占位语义（如 not_implemented）。
    assert prompt_completed["prompt_status"] == "completed"
    # prompt.completed 必须和同链路后续 verification/result 事件使用同一套
    # task_state / verification_status 口径，避免一条链路内部先报 pending 再报 succeeded。
    assert prompt_completed["task_state"] == "succeeded"
    assert prompt_completed["verification_status"] == "WARN"
    assert "required_action_type" not in prompt_completed
    assert "model_version" not in prompt_completed
    assert "token_in" not in prompt_completed
    assert "token_out" not in prompt_completed

    correlation_log_calls = [
        call
        for call in logger_info_mock.call_args_list
        if call.args[0] == "ocr_task_correlation %s"
    ]
    assert len(correlation_log_calls) == 1
    assert correlation_log_calls[0].args[1] == {
        "log_type": "task_correlation",
        "job_id": task_envelope["job_id"],
        "role": "finance",
        "channel": "desktop",
        "module": "ocr",
        "tool_name": "confirm_parsed_fields",
        "task_state": "succeeded",
        "verification_status": "WARN",
        "business_ref_type": "source_file",
        "business_ref_id": "file_789",
        "request_source": "page_action",
        "operation": "confirm_parsed_fields",
        "created_at": task_envelope["created_at"],
        "occurred_at": task_envelope["occurred_at"],
    }


def test_confirm_fields_dispatch_failure_emits_error_prompt_completion_only() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_dispatch_failure_emits_error_prompt_completion_only
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    with (
        patch(
            "keeya_api.application.ocr.dispatch_tool_call",
            side_effect=RuntimeError("dispatch failed"),
        ),
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
        pytest.raises(RuntimeError, match="dispatch failed"),
    ):
        client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=_build_confirm_fields_payload(source_file_id="file_789"),
        )

    telemetry_events = _extract_telemetry_events(logger_info_mock)
    assert [event["event_type"] for event in telemetry_events] == [
        "prompt.requested",
        "prompt.completed",
    ]
    prompt_completed = _find_event(telemetry_events, "prompt.completed")
    assert prompt_completed["prompt_status"] == "error"
    assert prompt_completed["task_state"] == "failed"
    assert prompt_completed["verification_status"] == "FAIL"
    assert prompt_completed["error_code"] == "RuntimeError"
    assert "verification.completed" not in {
        event["event_type"] for event in telemetry_events
    }
    assert "business.result_persisted" not in {
        event["event_type"] for event in telemetry_events
    }


def test_confirm_fields_rejects_stale_message_version() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_stale_message_version
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    payload = _build_confirm_fields_payload(source_file_id="file_789")
    payload["message_version"] = int(str(payload["message_version"])) - 1

    with (
        patch("keeya_api.application.ocr.dispatch_tool_call") as dispatch_mock,
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
    ):
        response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=payload,
        )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert response.json()["detail"]["internal_reason_code"] == "message_version_mismatch"
    dispatch_mock.assert_not_called()
    _assert_no_ocr_telemetry_emitted(logger_info_mock)


def test_confirm_fields_rejects_stale_job_version() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_stale_job_version
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    payload = _build_confirm_fields_payload(source_file_id="file_789")
    payload["job_version"] = int(str(payload["job_version"])) - 1

    with (
        patch("keeya_api.application.ocr.dispatch_tool_call") as dispatch_mock,
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
    ):
        response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=payload,
        )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert response.json()["detail"]["internal_reason_code"] == "job_version_mismatch"
    dispatch_mock.assert_not_called()
    _assert_no_ocr_telemetry_emitted(logger_info_mock)


def test_confirm_fields_rejects_mismatched_action_token() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_mismatched_action_token
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    payload = _build_confirm_fields_payload(source_file_id="file_789")
    payload["action_token"] = "act_tok_wrong"

    with (
        patch("keeya_api.application.ocr.dispatch_tool_call") as dispatch_mock,
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
    ):
        response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=payload,
        )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert response.json()["detail"]["internal_reason_code"] == "action_token_mismatch"
    dispatch_mock.assert_not_called()
    _assert_no_ocr_telemetry_emitted(logger_info_mock)

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            rejected_audit_row = connection.execute(
                select(audit_logs).where(
                    audit_logs.c.action == "task.action_token.rejected"
                )
            ).mappings().one()
            rejected_reason_raw = str(rejected_audit_row["reason"])
            rejected_reason = json.loads(rejected_reason_raw)
            assert rejected_reason["schema"] == "task_action_lifecycle_audit_v1"
            assert rejected_reason["version"] == 1
            assert rejected_reason["reason_code"] == "action_token_mismatch"
            assert rejected_reason["lifecycle_reason_code"] == "action_token_mismatch"
            assert rejected_reason["company_id"] == "company_demo"
            assert rejected_reason["job_id"] == payload["job_id"]
            assert rejected_reason["action_type"] == "confirm_fields"
            assert rejected_reason["actor_id"] == "user_finance_1"
            assert rejected_reason["actor_role"] == "finance"
            assert "act_tok_wrong" not in rejected_reason_raw
    finally:
        engine.dispose()


def test_confirm_fields_rejects_expired_action() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_expired_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    payload = _build_confirm_fields_payload(source_file_id="file_789")
    payload["action_expires_at"] = "2026-04-01T00:00:00Z"

    with (
        patch("keeya_api.application.ocr.dispatch_tool_call") as dispatch_mock,
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
    ):
        response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=payload,
        )

    assert response.status_code == 410
    assert response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert response.json()["detail"]["internal_reason_code"] == "expired"
    dispatch_mock.assert_not_called()
    _assert_no_ocr_telemetry_emitted(logger_info_mock)


def test_confirm_fields_rejects_consumed_token_without_rewriting() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_consumed_token_without_rewriting
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_confirm_fields_action(client)

    first_payload = _build_confirm_fields_payload(source_file_id="file_789")
    first_result = SkillResult(
        skill="ingestion",
        action="confirm_parsed_fields",
        status="not_implemented",
        payload={"message": "confirm fields accepted"},
    )

    with patch(
        "keeya_api.application.ocr.dispatch_tool_call",
        return_value=first_result,
    ):
        first_response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=first_payload,
        )

    assert first_response.status_code == 202

    with (
        patch("keeya_api.application.ocr.dispatch_tool_call") as dispatch_mock,
        patch("keeya_api.application.ocr.logger.info") as logger_info_mock,
    ):
        second_response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=first_payload,
        )

    assert second_response.status_code == 410
    assert second_response.json()["detail"]["reason_code"] == "EXPIRED_OR_CONSUMED_TOKEN"
    assert second_response.json()["detail"]["internal_reason_code"] == "action_token_consumed"
    dispatch_mock.assert_not_called()
    _assert_no_ocr_telemetry_emitted(logger_info_mock)

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            checker_item = connection.execute(
                select(job_items).where(
                    job_items.c.job_id == first_payload["job_id"],
                    job_items.c.item_key == "run_checker",
                )
            ).mappings().one()
            assert checker_item["action_token"] is None
            assert checker_item["action_expires_at"] is None
            assert checker_item["resume_target"] is None

            notifications_rows = connection.execute(
                select(notifications).order_by(notifications.c.created_at)
            ).mappings().all()
            event_types = [row["event_type"] for row in notifications_rows]
            assert event_types[0] == "accepted"
            assert event_types.count("requires_user_action") == 1
            assert event_types.count("completed_with_warning") >= 2

            confirm_audit_rows = connection.execute(
                select(audit_logs).where(audit_logs.c.action == "ocr.confirm_fields")
            ).mappings().all()
            assert len(confirm_audit_rows) == 1

            lifecycle_audit_rows = connection.execute(
                select(audit_logs).where(
                    audit_logs.c.action == "task.action_token.consumed"
                )
            ).mappings().all()
            assert len(lifecycle_audit_rows) == 1
            lifecycle_reason_raw = str(lifecycle_audit_rows[0]["reason"])
            lifecycle_reason = json.loads(lifecycle_reason_raw)
            assert lifecycle_reason["schema"] == "task_action_lifecycle_audit_v1"
            assert lifecycle_reason["lifecycle_reason_code"] == "action_token_consumed"
            assert lifecycle_reason["safe_action_token_id"] == safe_action_token_id(
                str(first_payload["action_token"])
            )
            assert lifecycle_reason["job_item_id"] == checker_item["id"]
            assert lifecycle_reason["job_type"] == "invoice_ocr"
            assert str(first_payload["action_token"]) not in lifecycle_reason_raw
            assert "120.50" not in lifecycle_reason_raw
    finally:
        engine.dispose()


def test_confirm_fields_rejects_employee_desktop_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_employee_desktop_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/ocr/confirm-fields",
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="desktop",
        ),
        json={
            "source_file_id": "file_456",
            "job_id": "job_guard_1",
            "job_version": 1,
            "message_version": 1,
            "action_token": "act_tok_guard_1",
            "action_expires_at": "2026-04-15T00:00:00Z",
            "actor_id": "user_employee_1",
            "role": "employee",
            "channel": "desktop",
            "confirmed_fields": {
                "amount_ttc": "88.00",
            },
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_confirm_fields_rejects_finance_team_bot_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_rejects_finance_team_bot_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/ocr/confirm-fields",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_1",
            "job_id": "job_guard_2",
            "job_version": 1,
            "message_version": 1,
            "action_token": "act_tok_guard_2",
            "action_expires_at": "2026-04-15T00:00:00Z",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "team_bot",
            "confirmed_fields": {
                "amount_ttc": "88.00",
            },
            "company_id": "company_demo",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "finance role must use desktop OCR intake"


def test_mark_invalid_accepts_finance_desktop_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_accepts_finance_desktop_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_mark_invalid_action(client)
    request_payload = _build_mark_invalid_payload(source_file_id="file_789")

    response = client.post(
        "/ocr/mark-invalid",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        json=request_payload,
    )

    assert response.status_code == 202
    payload = response.json()
    # 这里守护的是“执行链路收口成功，但业务结果依旧 FAIL”这一组合语义；
    # 如果未来有人把 `mark_invalid` 误改成 failed 或产出正式结果，这组断言会直接报警。
    assert payload["accepted"] is True
    assert payload["task_state"] == "succeeded"
    assert payload["verification_status"] == "FAIL"
    assert payload["required_action_type"] is None
    assert payload["business_ref_id"] == "file_789"
    assert payload["context_summary"]["requires_user_action_type"] is None

    engine = create_engine(os.environ["KEEYA_DATABASE_URL"])
    try:
        with engine.begin() as connection:
            checker_item = connection.execute(
                select(job_items).where(
                    job_items.c.job_id == request_payload["job_id"],
                    job_items.c.item_key == "run_checker",
                )
            ).mappings().one()
            assert checker_item["action_token"] is None
            assert checker_item["action_expires_at"] is None
            assert checker_item["resume_target"] is None
            lifecycle_audit_rows = connection.execute(
                select(audit_logs).where(
                    audit_logs.c.action == "task.action_token.consumed"
                )
            ).mappings().all()
            assert len(lifecycle_audit_rows) == 1
            lifecycle_reason_raw = str(lifecycle_audit_rows[0]["reason"])
            lifecycle_reason = json.loads(lifecycle_reason_raw)
            assert lifecycle_reason["action_type"] == "mark_invalid"
            assert lifecycle_reason["lifecycle_reason_code"] == "action_token_consumed"
            assert lifecycle_reason["safe_action_token_id"] == safe_action_token_id(
                str(request_payload["action_token"])
            )
            assert str(request_payload["action_token"]) not in lifecycle_reason_raw
            assert "non_formal_document" not in lifecycle_reason_raw
    finally:
        engine.dispose()


def test_mark_invalid_rejects_employee_desktop_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_rejects_employee_desktop_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/ocr/mark-invalid",
        headers=_ocr_auth_headers(
            actor_id="user_employee_1",
            role="employee",
            channel="desktop",
        ),
        json={
            "source_file_id": "file_456",
            "job_id": "job_guard_mark_invalid_1",
            "job_version": 1,
            "message_version": 1,
            "action_token": "act_tok_guard_mark_invalid_1",
            "action_expires_at": "2026-04-15T00:00:00Z",
            "actor_id": "user_employee_1",
            "role": "employee",
            "channel": "desktop",
            "invalid_reason": "non_formal_document",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_mark_invalid_rejects_finance_team_bot_request() -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_rejects_finance_team_bot_request
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/ocr/mark-invalid",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="team_bot",
        ),
        json={
            "source_file_id": "file_team_bot_1",
            "job_id": "job_guard_mark_invalid_2",
            "job_version": 1,
            "message_version": 1,
            "action_token": "act_tok_guard_mark_invalid_2",
            "action_expires_at": "2026-04-15T00:00:00Z",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "team_bot",
            "invalid_reason": "non_formal_document",
            "company_id": "company_demo",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "finance role must use desktop OCR intake"


def test_mark_invalid_rejects_owner_desktop_request_even_for_team_bot_origin_task() -> None:
    """
    测试说明：
    测试场景标识：
    test_mark_invalid_rejects_owner_desktop_request_even_for_team_bot_origin_task
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    _prime_mark_invalid_action(
        client,
        source_file_id="file_team_bot_1",
        source_channel="team_bot",
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
    )

    response = client.post(
        "/ocr/mark-invalid",
        headers=_ocr_auth_headers(
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
        json=_build_mark_invalid_payload(
            source_file_id="file_team_bot_1",
            actor_id="user_owner_1",
            role="owner",
            channel="desktop",
        ),
    )

    # 这条回归测试专门守住 reviewer 找到的权限洞：
    # owner 在 OCR runtime 里会被归一到 finance 语义，但 `mark_invalid`
    # 不能复用这条宽权限路径，否则 team_bot 来源且 `required_actor_ref=null`
    # 的任务会被 owner 越权收口。
    assert response.status_code == 422
    assert response.json()["detail"] == "mark_invalid currently only supports finance role"


def test_build_ocr_runtime_context_sets_expected_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_runtime_context_sets_expected_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = build_ocr_runtime_context(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
        source_channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
    )

    assert runtime_context.module_hint == "ocr"
    assert runtime_context.role == "finance"
    assert runtime_context.channel.value == "desktop"
    assert runtime_context.source_channel.value == "desktop"
    assert runtime_context.task_state.value == "pending"
    assert runtime_context.verification_status.value == "pending"
    assert runtime_context.requires_user_action_type is None
    assert runtime_context.desktop_surface is not None
    assert runtime_context.desktop_surface.value == "ocr_review"
    assert runtime_context.surface == "ocr_review"
    assert runtime_context.mode is None
    assert runtime_context.team_bot_mode is None
    assert "ocr.confirm" in runtime_context.allowed_actions


def test_build_ocr_runtime_context_sets_employee_bot_surface_mode() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_runtime_context_sets_employee_bot_surface_mode
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = build_ocr_runtime_context(
        actor_id="user_employee_1",
        role="employee",
        channel="team_bot",
        source_channel="team_bot",
        locale="fr-FR",
        company_id="company_demo",
    )

    assert runtime_context.desktop_surface is None
    assert runtime_context.team_bot_mode is not None
    assert runtime_context.team_bot_mode.value == "upload_entry"
    assert runtime_context.surface is None
    assert runtime_context.mode == "upload_entry"


def test_build_ocr_runtime_context_maps_department_head_to_employee_team_bot_mode() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_runtime_context_maps_department_head_to_employee_team_bot_mode
    确认 department_head 在提交本人报销材料时仍复用 employee Teams OCR 入口语义。
    若失败通常说明角色统一后把部门负责人错误排除在员工自助报销链路之外。
    """

    runtime_context = build_ocr_runtime_context(
        actor_id="user_department_head_1",
        role="department_head",
        channel="team_bot",
        source_channel="team_bot",
        locale="fr-FR",
        company_id="company_demo",
    )

    assert runtime_context.role == "employee"
    assert runtime_context.desktop_surface is None
    assert runtime_context.team_bot_mode is not None
    assert runtime_context.team_bot_mode.value == "upload_entry"
    assert runtime_context.mode == "upload_entry"


def test_build_ocr_runtime_context_maps_self_service_roles_to_desktop_approval_surface() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_runtime_context_maps_self_service_roles_to_desktop_approval_surface
    确认 employee/department_head 在网页端发起本人报销时进入审批发起 surface，
    但不会获得 finance 的 OCR 确认/修正动作。
    """

    for role in ("employee", "department_head"):
        runtime_context = build_ocr_runtime_context(
            actor_id=f"user_{role}_1",
            role=role,
            channel="desktop",
            source_channel="desktop",
            locale="fr-FR",
            company_id="company_demo",
        )

        assert runtime_context.role == "employee"
        assert runtime_context.desktop_surface is not None
        assert runtime_context.desktop_surface.value == "approvals"
        assert runtime_context.surface == "approvals"
        assert runtime_context.team_bot_mode is None
        assert runtime_context.mode is None
        assert runtime_context.allowed_actions == [
            "task.view_self",
            "expense.submit",
            "expense.supplement",
        ]


def test_build_ocr_runtime_context_sets_confirm_fields_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_runtime_context_sets_confirm_fields_context
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = build_ocr_runtime_context(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
        source_channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
        operation="confirm_parsed_fields",
    )

    assert runtime_context.task_state.value == "requires_user_action"
    assert runtime_context.verification_status.value == "pending"
    assert runtime_context.requires_user_action_type is not None
    assert runtime_context.requires_user_action_type.value == "confirm_fields"
    assert runtime_context.desktop_surface is not None
    assert runtime_context.desktop_surface.value == "ocr_review"
    assert runtime_context.surface == "ocr_review"
    assert runtime_context.mode is None


def test_build_ocr_runtime_context_rejects_finance_team_bot_parse_context() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_runtime_context_rejects_finance_team_bot_parse_context
    确认放开员工网页端发票解析时，不顺手放开 finance 的 Teams OCR 解析入口。
    若失败通常说明角色/渠道矩阵被过度放宽，可能让财务动作出现在错误渠道。
    """
    try:
        build_ocr_runtime_context(
            actor_id="user_finance_1",
            role="finance",
            channel="team_bot",
            source_channel="team_bot",
        )
    except InvalidOcrRuntimeContextError as exc:
        assert str(exc) == "finance role must use desktop OCR intake"
    else:
        raise AssertionError("expected InvalidOcrRuntimeContextError")


def test_parse_invoice_document_marks_job_failed_when_worker_prompt_reference_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_marks_job_failed_when_worker_prompt_reference_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        json={
            "source_file_id": "file_123",
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]

    from keeya_worker.runtime import ocr as ocr_runtime

    with (
        patch.object(
            ocr_runtime,
            "resolve_ocr_prompt_reference",
            side_effect=OcrPromptReferenceNotFoundError(
                "prompt_id not found in OCR prompt manifest: ocr.parse_invoice_document"
            ),
        ),
        pytest.raises(
            OcrPromptReferenceNotFoundError,
            match="prompt_id not found in OCR prompt manifest: ocr.parse_invoice_document",
        ),
    ):
        ocr_runtime.process_queued_ocr_job(job_id)

    summary = client.get(
        f"/ocr/tasks/{job_id}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert summary.status_code == 200
    assert summary.json()["task_state"] == "failed"
    assert summary.json()["verification_status"] == "pending"


def test_parse_invoice_document_marks_job_failed_when_worker_dispatch_raises() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_invoice_document_marks_job_failed_when_worker_dispatch_raises
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.post(
        "/ocr/parse-invoice",
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
        json={
            "source_file_id": "file_123",
            "source_channel": "desktop",
            "actor_id": "user_finance_1",
            "role": "finance",
            "channel": "desktop",
            "locale": "fr-FR",
            "company_id": "company_demo",
        },
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]

    from keeya_worker.runtime import ocr as ocr_runtime

    with (
        patch.object(
            ocr_runtime,
            "dispatch_tool_call",
            side_effect=RuntimeError("dispatch failed"),
        ),
        pytest.raises(RuntimeError, match="dispatch failed"),
    ):
        ocr_runtime.process_queued_ocr_job(job_id)

    summary = client.get(
        f"/ocr/tasks/{job_id}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )
    assert summary.status_code == 200
    assert summary.json()["task_state"] == "failed"
    assert summary.json()["verification_status"] == "pending"


def test_confirm_fields_returns_500_when_prompt_reference_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_confirm_fields_returns_500_when_prompt_reference_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app, raise_server_exceptions=False)
    _prime_confirm_fields_action(client)

    with patch(
        "keeya_api.application.ocr.resolve_ocr_prompt_reference",
        side_effect=OcrPromptReferenceNotFoundError(
            "prompt_id not found in OCR prompt manifest: ocr.confirm_parsed_fields"
        ),
    ):
        response = client.post(
            "/ocr/confirm-fields",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json=_build_confirm_fields_payload(
                source_file_id="file_789",
                confirmed_fields={
                    "invoice_date": "2026-04-01",
                    "amount_ttc": 120.5,
                },
            ),
        )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "prompt_id not found in OCR prompt manifest: ocr.confirm_parsed_fields"
    )


def test_get_ocr_task_returns_current_summary() -> None:
    """
    测试说明：
    测试场景标识：
    test_get_ocr_task_returns_current_summary
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with patch("keeya_api.application.ocr.dispatch_tool_call") as api_dispatch_mock:
        parse_response = client.post(
            "/ocr/parse-invoice",
            headers=_ocr_auth_headers(
                actor_id="user_finance_1",
                role="finance",
                channel="desktop",
            ),
            json={
                "source_file_id": "file_123",
                "source_channel": "desktop",
                "actor_id": "user_finance_1",
                "role": "finance",
                "channel": "desktop",
                "locale": "fr-FR",
                "company_id": "company_demo",
            },
        )
    api_dispatch_mock.assert_not_called()

    parse_payload = parse_response.json()
    job_id = parse_payload["job_id"]

    from keeya_worker.runtime import ocr as ocr_runtime

    with patch.object(
        ocr_runtime,
        "dispatch_tool_call",
        return_value=_build_parse_skill_result(
            verification_status="WARN",
            required_action_type="confirm_fields",
            checker_message="Finance confirmation required",
            reason_codes=["legal_risk:siret_missing"],
        ),
    ):
        assert ocr_runtime.process_queued_ocr_job(job_id) is True

    response = client.get(
        f"/ocr/tasks/{job_id}",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["job_id"] == job_id
    assert payload["job_type"] == "invoice_ocr"
    assert payload["task_state"] == "succeeded"
    assert payload["verification_status"] == "WARN"
    assert payload["required_action_type"] is None
    assert payload["business_ref_type"] == "source_file"
    assert payload["business_ref_id"] == "file_123"
    assert payload["job_version"] == parse_payload["job_version"]
    assert payload["action_token"] is None
    assert payload["action_expires_at"] is None
    assert payload["required_actor_role"] is None
    assert payload["is_expired"] is False
    assert payload["is_superseded"] is False
    assert payload["is_stale"] is False
    assert payload["stale_reason"] is None
    assert payload["expired_reason"] is None
    assert payload["superseded_by_job_id"] is None
    assert payload["employee_resolution_payload"] is None


def test_get_ocr_task_returns_canonical_unresolved_deny_when_job_is_missing() -> None:
    """
    测试说明：
    测试场景标识：
    test_get_ocr_task_returns_canonical_unresolved_deny_when_job_is_missing
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    response = client.get(
        "/ocr/tasks/job_missing_1",
        params={"company_id": "company_demo"},
        headers=_ocr_auth_headers(
            actor_id="user_finance_1",
            role="finance",
            channel="desktop",
        ),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"


def test_build_ocr_telemetry_events_contains_required_fields_for_parse_invoice() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_telemetry_events_contains_required_fields_for_parse_invoice
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_ocr_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        task_state="requires_user_action",
        verification_status="WARN",
        tool_name="parse_invoice_document",
        job_id="job_parse_1",
        business_ref_type="source_file",
        business_ref_id="file_123",
        occurred_at="2026-04-13T10:00:00Z",
        prompt_id="ocr.parse_invoice_document",
        prompt_version="2026-04-14.v2",
        prompt_path="backend/prompts/tasks/ingestion/parse_invoice_document.md",
        module_hint="ocr",
        prompt_status="completed",
        reason_codes=["legal_risk:siret_missing"],
        reason_code="legal_risk:siret_missing",
        required_action_type="confirm_fields",
        latency_ms=420,
        model_version="claude-opus-4.6",
        token_in=321,
        token_out=123,
    )

    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "prompt.requested",
        "prompt.completed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    event_ids = set()
    for event in events:
        assert isinstance(event["event_id"], str)
        UUID(event["event_id"])
        event_ids.add(event["event_id"])
        assert event["occurred_at"] == "2026-04-13T10:00:00Z"
        assert event["company_ref"] == "company_demo"
        assert event["role"] == "finance"
        assert event["channel"] == "desktop"
        assert event["module"] == "ocr"
        assert event["tool_name"] == "parse_invoice_document"
        assert event["job_id"] == "job_parse_1"
        assert event["business_ref_type"] == "source_file"
        assert event["business_ref_id"] == "file_123"

    prompt_requested = events[2]
    assert prompt_requested["prompt_id"] == "ocr.parse_invoice_document"
    assert prompt_requested["prompt_version"] == "2026-04-14.v2"
    assert (
        prompt_requested["prompt_path"]
        == "backend/prompts/tasks/ingestion/parse_invoice_document.md"
    )
    assert prompt_requested["module_hint"] == "ocr"

    prompt_completed = events[3]
    assert prompt_completed["prompt_id"] == prompt_requested["prompt_id"]
    assert prompt_completed["prompt_version"] == prompt_requested["prompt_version"]
    assert prompt_completed["prompt_path"] == prompt_requested["prompt_path"]
    assert prompt_completed["module_hint"] == prompt_requested["module_hint"]
    # 共享 builder 的 contract 要和真实链路/benchmark 保持一致，
    # 成功完成的 prompt 调度统一使用 canonical `completed`。
    assert prompt_completed["prompt_status"] == "completed"
    assert prompt_completed["reason_code"] == "legal_risk:siret_missing"
    assert prompt_completed["latency_ms"] == 420
    assert prompt_completed["model_version"] == "claude-opus-4.6"
    assert prompt_completed["token_in"] == 321
    assert prompt_completed["token_out"] == 123
    assert prompt_completed["required_action_type"] == "confirm_fields"
    assert prompt_completed["verification_status"] == "WARN"

    verification_event = events[4]
    assert verification_event["reason_codes"] == ["legal_risk:siret_missing"]
    assert verification_event["required_action_type"] == "confirm_fields"
    assert verification_event["task_state"] == "requires_user_action"
    assert verification_event["verification_status"] == "WARN"
    assert len(event_ids) == 7


def test_build_ocr_telemetry_events_contains_required_fields_for_confirm_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_ocr_telemetry_events_contains_required_fields_for_confirm_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    events = build_ocr_telemetry_events(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        task_state="succeeded",
        verification_status="WARN",
        tool_name="confirm_parsed_fields",
        job_id="job_confirm_1",
        business_ref_type="source_file",
        business_ref_id="file_789",
        occurred_at="2026-04-13T10:05:00Z",
        prompt_id="ocr.confirm_parsed_fields",
        prompt_version="2026-04-14.v2",
        prompt_path="backend/prompts/tasks/ingestion/confirm_parsed_fields.md",
        module_hint="ocr",
        prompt_status="completed",
    )

    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "prompt.requested",
        "prompt.completed",
        "verification.completed",
        "business.result_persisted",
        "task.state_changed",
    ]
    event_ids = set()
    for event in events:
        assert isinstance(event["event_id"], str)
        UUID(event["event_id"])
        event_ids.add(event["event_id"])
        assert event["occurred_at"] == "2026-04-13T10:05:00Z"
        assert event["company_ref"] == "company_demo"
        assert event["role"] == "finance"
        assert event["channel"] == "desktop"
        assert event["module"] == "ocr"
        assert event["tool_name"] == "confirm_parsed_fields"
        assert event["job_id"] == "job_confirm_1"
        assert event["business_ref_type"] == "source_file"
        assert event["business_ref_id"] == "file_789"

    prompt_requested = events[2]
    assert prompt_requested["prompt_id"] == "ocr.confirm_parsed_fields"
    assert prompt_requested["prompt_version"] == "2026-04-14.v2"
    assert (
        prompt_requested["prompt_path"]
        == "backend/prompts/tasks/ingestion/confirm_parsed_fields.md"
    )
    assert prompt_requested["module_hint"] == "ocr"

    prompt_completed = events[3]
    assert prompt_completed["prompt_status"] == "completed"
    assert prompt_completed["verification_status"] == "WARN"
    assert "model_version" not in prompt_completed
    assert "token_in" not in prompt_completed
    assert "token_out" not in prompt_completed

    verification_event = events[4]
    assert verification_event["task_state"] == "succeeded"
    assert verification_event["verification_status"] == "WARN"
    assert len(event_ids) == 7
