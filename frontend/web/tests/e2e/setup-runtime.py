"""Prepare the local runtime database used by Web Playwright smoke tests."""

from __future__ import annotations

import argparse
import json
import os
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from keeya_api.app import app
from keeya_api.application.approval_submit_card_mapper import (
    build_approval_submit_card_from_detail_response,
)
from keeya_api.application.chat_history import archive_main_chat_run
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records, upsert_ocr_invoice_record
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ApprovalTicketDetailResponseContract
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
    companies,
    job_check_results,
    job_items,
    jobs,
    metadata,
    notifications,
    sessions,
    source_files,
    user_company_access,
    users,
    work_items,
)

COMPANY_ID = "company_demo"

EMPLOYEE_SESSION_ID = "web:desktop:employee-session"
DEPARTMENT_HEAD_SESSION_ID = "web:desktop:department-head-session"
FINANCE_SESSION_ID = "web:desktop:finance-session"

REVIEW_TICKET_ID_FILE = "review-ticket-id.txt"
STATUS_FIXTURE_IDS = {
    "pass": "e2e-invoice-ocr-pass",
    "warn": "e2e-invoice-ocr-warn",
    "fail": "e2e-invoice-ocr-fail",
}

REVIEW_SOURCE_FILE_ID = "e2e-review-failed-voucher"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("prepare",))
    args = parser.parse_args()

    if args.command == "prepare":
        prepare_runtime()


def prepare_runtime() -> None:
    runtime_dir = _runtime_dir()
    database_path = _database_path()
    _clean_runtime_dir(runtime_dir)
    _clean_old_runtime_dirs(runtime_dir.parent)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    _seed_base_runtime_db(database_path)

    os.environ["KEEYA_DATABASE_URL"] = f"sqlite:///{database_path}"
    os.environ["AUTH_ENABLED"] = "true"
    reset_engine_cache()
    _seed_status_fixtures(database_path)
    _seed_review_fixture(runtime_dir)
    reset_engine_cache()

    print(f"prepared Playwright runtime database at {database_path}")


def _runtime_dir() -> Path:
    configured = os.environ.get("KEEYA_E2E_RUNTIME_DIR")
    if configured:
        return Path(configured).resolve()
    return Path(__file__).resolve().parents[2] / ".playwright-runtime" / "20260426-05" / "local"


def _database_path() -> Path:
    configured = os.environ.get("KEEYA_E2E_DATABASE_PATH")
    if configured:
        return Path(configured).resolve()
    return _runtime_dir() / "e2e.sqlite"


def _clean_runtime_dir(runtime_dir: Path) -> None:
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)


def _clean_old_runtime_dirs(root: Path) -> None:
    if not root.exists():
        return
    cutoff = datetime.now(UTC) - timedelta(days=7)
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            modified = datetime.fromtimestamp(child.stat().st_mtime, tz=UTC)
        except OSError:
            continue
        if modified >= cutoff:
            continue
        shutil.rmtree(child, ignore_errors=True)


def _seed_base_runtime_db(database_path: Path) -> None:
    engine = create_engine(f"sqlite:///{database_path}")
    metadata.create_all(engine)
    ocr_invoice_records.metadata.create_all(engine, checkfirst=True)
    with engine.begin() as connection:
        # 中文注释：Playwright runtime 不依赖 backend/tests 下的未跟踪 helper。
        # 这里直接创建浏览器 smoke 所需的最小公司、成员和 session 真相源，
        # 让 `tests/e2e` 目录单独可复现，同时仍然通过真实 auth/context 恢复角色。
        connection.execute(
            companies.insert().values(
                id=COMPANY_ID,
                name="Keeya Demo Company",
                country_code="FR",
                default_locale="en-US",
            )
        )
        connection.execute(
            users.insert(),
            [
                {
                    "id": "user_employee_1",
                    "email": "employee@example.com",
                    "name": "Employee One",
                },
                {
                    "id": "user_department_head_1",
                    "email": "manager@example.com",
                    "name": "Manager One",
                },
                {
                    "id": "user_finance_1",
                    "email": "finance@example.com",
                    "name": "Finance One",
                },
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_employee_1",
                    "company_id": COMPANY_ID,
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_department_head_1",
                    "company_id": COMPANY_ID,
                    "user_id": "user_department_head_1",
                    "role": "department_head",
                },
                {
                    "id": "access_finance_1",
                    "company_id": COMPANY_ID,
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": EMPLOYEE_SESSION_ID,
                    "company_id": COMPANY_ID,
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": DEPARTMENT_HEAD_SESSION_ID,
                    "company_id": COMPANY_ID,
                    "actor_id": "user_department_head_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": FINANCE_SESSION_ID,
                    "company_id": COMPANY_ID,
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
    engine.dispose()


def _seed_status_fixtures(database_path: Path) -> None:
    engine = create_engine(f"sqlite:///{database_path}")
    ocr_invoice_records.metadata.create_all(engine, checkfirst=True)
    with engine.begin() as connection:
        for fixture in _status_fixture_payloads():
            source_file_id = str(fixture["source_file_id"])
            job_id = str(fixture["job_id"])
            now = datetime.now(UTC)
            connection.execute(
                source_files.insert().values(
                    id=source_file_id,
                    company_id=COMPANY_ID,
                    storage_key=f"uploads/{COMPANY_ID}/{source_file_id}.pdf",
                    original_filename=f"{source_file_id}.pdf",
                    mime_type="application/pdf",
                    file_size=512,
                    checksum=f"checksum-{source_file_id}",
                    source_channel="desktop",
                    uploader_id="user_finance_1",
                    created_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                jobs.insert().values(
                    id=job_id,
                    company_id=COMPANY_ID,
                    job_type="invoice_ocr",
                    source_channel="desktop",
                    initiator_id="user_finance_1",
                    required_actor_role=fixture["required_actor_role"],
                    required_actor_ref=None,
                    business_ref_type="source_file",
                    business_ref_id=source_file_id,
                    task_state=fixture["task_state"],
                    verification_status=fixture["verification_status"],
                    dedupe_key=f"{job_id}:dedupe",
                    job_version=1,
                    latest_message=fixture["latest_message"],
                    current_job_item_id=fixture["item_id"],
                    failure_reason=_json_text_or_none(fixture["failure_reason"]),
                    finished_at=now if fixture["task_state"] in {"succeeded", "failed"} else None,
                    created_at=now,
                    updated_at=now,
                )
            )
            if fixture["item_id"]:
                _insert_open_item_stack(connection, fixture=fixture, now=now)
            connection.execute(
                job_check_results.insert().values(
                    id=f"check:{job_id}",
                    job_id=job_id,
                    checker_name="invoice_ocr_checker",
                    status=fixture["verification_status"],
                    reason_code=fixture["reason_code"],
                    summary=fixture["summary"],
                    details_json=fixture["check_details"],
                    checked_version=1,
                    rule_version="20260426-05-e2e",
                    checked_at=now,
                    created_at=now,
                )
            )
            if fixture["ocr_record"]:
                # 中文注释：Task Inbox 的候选字段只读取 OCR side table。
                # 这里为 PASS/WARN 填 normalized/confirmed 的最小字段，用于浏览器断言
                # 真实详情页的候选/确认区域，不绕过前端展示逻辑。
                upsert_ocr_invoice_record(
                    connection,
                    company_id=COMPANY_ID,
                    invoice_id=f"invoice:{source_file_id}",
                    source_file_id=source_file_id,
                    job_id=job_id,
                    raw_values=None,
                    normalized_values=fixture["ocr_record"],
                    confirmed_fields=fixture["confirmed_fields"],
                    override_by="user_finance_1",
                    override_reason="playwright e2e fixture",
                    override_at=now,
                    now=now,
                )
    engine.dispose()


def _insert_open_item_stack(connection, *, fixture: Mapping[str, Any], now: datetime) -> None:
    item_id = str(fixture["item_id"])
    job_id = str(fixture["job_id"])
    source_file_id = str(fixture["source_file_id"])
    connection.execute(
        job_items.insert().values(
            id=item_id,
            job_id=job_id,
            item_key="confirm_fields",
            seq_no=1,
            task_state="requires_user_action",
            job_version=1,
            blocked_action_type="confirm_fields",
            action_token=f"token:{job_id}",
            action_expires_at=datetime(2030, 4, 26, 12, 0, tzinfo=UTC),
            created_at=now,
            updated_at=now,
        )
    )
    connection.execute(
        work_items.insert().values(
            id=f"work:{job_id}",
            company_id=COMPANY_ID,
            job_id=job_id,
            object_type="source_file",
            object_id=source_file_id,
            shell_state="inbox",
            business_state="pending_finance_review",
            required_action_type="confirm_fields",
            assignee_user_id=None,
            assignee_role="finance",
            summary=str(fixture["summary"]),
            deeplink_url=f"/app/tasks/{job_id}?ref_type=job",
            deadline_at=datetime(2030, 4, 26, 12, 0, tzinfo=UTC),
            created_at=now,
            updated_at=now,
        )
    )
    connection.execute(
        notifications.insert().values(
            id=f"notif:{job_id}",
            company_id=COMPANY_ID,
            job_id=job_id,
            recipient_id="user_finance_1",
            channel="desktop",
            event_type="requires_user_action",
            job_type="invoice_ocr",
            task_state="requires_user_action",
            object_type="source_file",
            object_id=source_file_id,
            summary=str(fixture["summary"]),
            required_actor_role="finance",
            next_action="confirm_fields",
            deeplink_url=f"/app/tasks/{job_id}?ref_type=job",
            deadline_at=datetime(2030, 4, 26, 12, 0, tzinfo=UTC),
            message_version=1,
            dedupe_key=f"{job_id}:requires_user_action:user_finance_1:desktop:1",
            created_at=now,
        )
    )


def _status_fixture_payloads() -> list[dict[str, Any]]:
    return [
        {
            "job_id": STATUS_FIXTURE_IDS["pass"],
            "source_file_id": "e2e-source-pass",
            "task_state": "succeeded",
            "verification_status": "PASS",
            "required_actor_role": None,
            "item_id": None,
            "reason_code": None,
            "summary": "PASS voucher OCR identified all required fields.",
            "latest_message": "PASS voucher OCR identified all required fields.",
            "failure_reason": None,
            "check_details": {"source_file_id": "e2e-source-pass"},
            "ocr_record": _normalized_invoice("E2E PASS Supplier", "E2E-PASS-001"),
            "confirmed_fields": _normalized_invoice("E2E PASS Supplier", "E2E-PASS-001"),
        },
        {
            "job_id": STATUS_FIXTURE_IDS["warn"],
            "source_file_id": "e2e-source-warn",
            "task_state": "requires_user_action",
            "verification_status": "WARN",
            "required_actor_role": "finance",
            "item_id": "item:e2e-invoice-ocr-warn",
            "reason_code": "LEGAL_ELEMENT_RISK",
            "summary": "WARN voucher OCR needs legal element review.",
            "latest_message": "WARN voucher OCR needs legal element review.",
            "failure_reason": None,
            "check_details": {
                "source_file_id": "e2e-source-warn",
                "reason_code": "LEGAL_ELEMENT_RISK",
                "reason_codes": ["LEGAL_ELEMENT_RISK"],
                "blocker_surface": "checker",
                "recommended_action": "contact_finance",
                "next_action": "open_task_detail",
            },
            "ocr_record": _normalized_invoice("E2E WARN Supplier", "E2E-WARN-001"),
            "confirmed_fields": None,
        },
        {
            "job_id": STATUS_FIXTURE_IDS["fail"],
            "source_file_id": "e2e-source-fail",
            "task_state": "failed",
            "verification_status": "FAIL",
            "required_actor_role": None,
            "item_id": None,
            "reason_code": "AMOUNT_INCONSISTENCY_FAIL",
            "summary": "FAIL voucher OCR found inconsistent amounts.",
            "latest_message": "FAIL voucher OCR found inconsistent amounts.",
            "failure_reason": {
                "source_file_id": "e2e-source-fail",
                "reason_code": "AMOUNT_INCONSISTENCY_FAIL",
                "reason_message": "FAIL voucher OCR found inconsistent amounts.",
                "blocker_surface": "checker",
                "recommended_action": "mark_invalid",
            },
            "check_details": {
                "source_file_id": "e2e-source-fail",
                "reason_code": "AMOUNT_INCONSISTENCY_FAIL",
                "reason_codes": ["AMOUNT_INCONSISTENCY_FAIL"],
                "blocker_surface": "checker",
                "recommended_action": "mark_invalid",
                "next_action": "open_task_detail",
            },
            "ocr_record": None,
            "confirmed_fields": None,
        },
    ]


def _normalized_invoice(supplier_name: str, invoice_number: str) -> dict[str, object]:
    return {
        "amount_ttc": 120.5,
        "currency": "EUR",
        "document_type": "invoice",
        "invoice_date": "2026-04-26",
        "invoice_number": invoice_number,
        "supplier_name": supplier_name,
    }


def _seed_review_fixture(runtime_dir: Path) -> None:
    _seed_failed_source_file(REVIEW_SOURCE_FILE_ID)
    client = TestClient(app)
    response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers={"X-Keeya-Session-Id": EMPLOYEE_SESSION_ID},
        json={
            "source_file_id": REVIEW_SOURCE_FILE_ID,
            "approval_intent": "expense",
            "purpose_description": "Playwright review fixture",
        },
    )
    response.raise_for_status()
    ticket_id = str(response.json()["ticket"]["id"])
    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers={"X-Keeya-Session-Id": EMPLOYEE_SESSION_ID},
    )
    detail_response.raise_for_status()
    detail = ApprovalTicketDetailResponseContract.model_validate(detail_response.json())
    approval_submit_card = build_approval_submit_card_from_detail_response(detail)
    _archive_review_card(approval_submit_card=approval_submit_card)
    (runtime_dir / REVIEW_TICKET_ID_FILE).write_text(ticket_id, encoding="utf-8")


def _seed_failed_source_file(source_file_id: str) -> None:
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id=COMPANY_ID,
                storage_key=f"uploads/{COMPANY_ID}/{source_file_id}.pdf",
                original_filename="review-failed-voucher.pdf",
                mime_type="application/pdf",
                file_size=1024,
                checksum=f"checksum-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_employee_1",
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            jobs.insert().values(
                id=f"job:{source_file_id}",
                company_id=COMPANY_ID,
                job_type="invoice_ocr",
                source_channel="desktop",
                initiator_id="user_employee_1",
                business_ref_type="source_file",
                business_ref_id=source_file_id,
                task_state="failed",
                verification_status="FAIL",
                latest_message="OCR failed: amount and core fields need review",
                failure_reason=json.dumps({
                    "source_file_id": source_file_id,
                    "reason_code": "AMOUNT_INCONSISTENCY_FAIL",
                    "reason_message": "OCR failed: amount and core fields need review",
                    "blocker_surface": "checker",
                    "recommended_action": "mark_invalid",
                }),
                finished_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def _archive_review_card(*, approval_submit_card: Mapping[str, object]) -> None:
    archive_main_chat_run(
        auth_context=_auth_context(
            session_id=EMPLOYEE_SESSION_ID,
            user_id="user_employee_1",
            role=AppRole.EMPLOYEE,
        ),
        request_payload={
            "messages": [
                {
                    "id": "user-e2e-review-fixture",
                    "role": "user",
                    "content": "Create a reimbursement draft for this voucher.",
                    "metadata": {},
                }
            ]
        },
        agent_id="default",
        thread_id="keeya-main-chat",
        client_platform="web",
        assistant_message_id="assistant-e2e-review-fixture",
        final_reply_text="Created a reimbursement draft for review.",
        final_reply_result={
            "status": "completed",
            "reply_kind": "approval_submit_card",
            "approval_submit_card": dict(approval_submit_card),
        },
    )


def _auth_context(*, session_id: str, user_id: str, role: AppRole) -> AuthContext:
    return AuthContext(
        user_id=user_id,
        actor_id=user_id,
        actor_type=ActorType.USER,
        company_id=COMPANY_ID,
        role=role,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=[
            "approval.draft.create",
            "approval.draft.submit",
            "approval.draft.review_evidence",
            "expense.submit",
            "task.view_self",
        ],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier(session_id, Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _json_text_or_none(value: object) -> str | None:
    if value is None:
        return None
    return json.dumps(value)


if __name__ == "__main__":
    main()
