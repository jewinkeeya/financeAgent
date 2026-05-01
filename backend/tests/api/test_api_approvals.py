"""审批 API 路由测试。

这个文件验证从 HTTP 路由到应用层再到技能状态机的端到端行为。
可类比 Java 项目里的 Controller + Service 集成测试，重点覆盖权限、状态流转和错误码。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from starlette.websockets import WebSocketDisconnect

from keeya_api.app import app
from keeya_api.application.approval_realtime import approval_realtime_hub
from keeya_api.application.approval_submit_card_mapper import (
    build_approval_submit_card_from_detail_response,
)
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records, upsert_ocr_invoice_record
from keeya_api.memory.files import read_working_set_payload
from keeya_contracts.shared import ApprovalTicketContract, ApprovalTicketDetailResponseContract
from keeya_domain import SourceChannel, VerificationStatus
from migrations.schema import (
    accounting_events,
    approval_action_logs,
    approval_posting_links,
    approval_rule_hits,
    approval_tickets,
    audit_logs,
    companies,
    invoices,
    job_check_results,
    jobs,
    metadata,
    sessions,
    source_files,
    teams_user_bindings,
    user_company_access,
    users,
)


def _seed_approval_runtime_db(tmp_path: Path) -> str:
    """初始化审批测试所需的最小运行时数据。"""
    database_url = f"sqlite:///{tmp_path / 'approval_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)

    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_department_head_1", "email": "manager@example.com"},
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_employee_1",
                    "company_id": "company_demo",
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_department_head_1",
                    "company_id": "company_demo",
                    "user_id": "user_department_head_1",
                    "role": "department_head",
                },
                {
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_owner_1",
                    "company_id": "company_demo",
                    "user_id": "user_owner_1",
                    "role": "owner",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "teams:chat:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": "company_demo",
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:department-head-session",
                    "company_id": "company_demo",
                    "actor_id": "user_department_head_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:owner-session",
                    "company_id": "company_demo",
                    "actor_id": "user_owner_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )

    engine.dispose()
    return database_url


def _seed_ocr_evidence(
    *,
    source_file_id: str,
    invoice_id: str,
    company_id: str = "company_demo",
    original_filename: str | None = None,
    verification_status: str = "PASS",
    confirmation_status: str = "confirmed",
    confirmed_fields: dict[str, object] | None = None,
    write_ocr_record: bool = True,
) -> None:
    """写入审批证据联动测试所需的最小 OCR 结果。

    这里直接准备 source_file / invoice / confirmed_value 三层数据，
    是为了测试 approval 应用层的证据绑定行为，而不是重复覆盖 OCR worker 自身流程。
    """
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id=company_id,
                storage_key=f"uploads/{company_id}/{source_file_id}.pdf",
                original_filename=original_filename,
                mime_type="application/pdf",
                file_size=1024,
                checksum=f"checksum-{company_id}-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_employee_1" if company_id == "company_demo" else None,
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            invoices.insert().values(
                id=invoice_id,
                company_id=company_id,
                source_file_id=source_file_id,
                verification_status=verification_status,
                confirmation_status=confirmation_status,
                supplier_name="ACME SAS",
                invoice_number="INV-2026-100",
                invoice_date=now,
                invoice_amount_minor=12050,
                currency="EUR",
                suggested_pcg_code="6064",
                invoice_status="confirmed" if confirmation_status == "confirmed" else "pending",
                created_at=now,
                updated_at=now,
            )
        )
        if write_ocr_record:
            upsert_ocr_invoice_record(
                connection,
                company_id=company_id,
                invoice_id=invoice_id,
                source_file_id=source_file_id,
                job_id=f"job:{source_file_id}",
                raw_values=None,
                normalized_values=None,
                confirmed_fields=confirmed_fields
                if confirmed_fields is not None
                else {
                    "supplier_name": "ACME SAS",
                    "invoice_number": "INV-2026-100",
                    "invoice_date": "2026-04-16",
                    "amount_ttc": 120.5,
                    "currency": "EUR",
                },
                override_by="user_finance_1",
                override_reason="test fixture",
                override_at=now,
                now=now,
            )


def _seed_ocr_result_for_existing_source_file(
    *,
    source_file_id: str,
    invoice_id: str,
    company_id: str = "company_demo",
) -> None:
    """给已经上传的 source_file 补写 OCR 成功结果，用于模拟后台处理完成。"""
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            invoices.insert().values(
                id=invoice_id,
                company_id=company_id,
                source_file_id=source_file_id,
                verification_status="PASS",
                confirmation_status="confirmed",
                supplier_name="ACME SAS",
                invoice_number="INV-2026-101",
                invoice_date=now,
                invoice_amount_minor=12050,
                currency="EUR",
                suggested_pcg_code="6064",
                invoice_status="confirmed",
                created_at=now,
                updated_at=now,
            )
        )
        upsert_ocr_invoice_record(
            connection,
            company_id=company_id,
            invoice_id=invoice_id,
            source_file_id=source_file_id,
            job_id=f"job:{source_file_id}",
            raw_values=None,
            normalized_values=None,
            confirmed_fields={
                "supplier_name": "ACME SAS",
                "invoice_number": "INV-2026-101",
                "invoice_date": "2026-04-17",
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            override_by="user_finance_1",
            override_reason="test fixture completed after draft",
            override_at=now,
            now=now,
        )


def _seed_pending_review_ocr_candidate(
    *,
    source_file_id: str,
    invoice_id: str,
    normalized_values: dict[str, object],
    reason_codes: list[str] | None = None,
) -> None:
    """写入 WARN 待复核 OCR 候选，用于守护审批卡 Review 预填字段。

    中文注释：真实 worker 在 checker WARN 时只保存 raw/normalized 候选，
    不会写 confirmed_fields_json。本夹具刻意模拟这条边界，确保审批草稿可以
    展示候选字段供 Review，但不会把候选误当成已确认凭证。
    """

    _seed_ocr_evidence(
        source_file_id=source_file_id,
        invoice_id=invoice_id,
        original_filename="InterGaz 05.pdf",
        verification_status="WARN",
        confirmation_status="pending_review",
        confirmed_fields=None,
        write_ocr_record=False,
    )
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        upsert_ocr_invoice_record(
            connection,
            company_id="company_demo",
            invoice_id=invoice_id,
            source_file_id=source_file_id,
            job_id=f"job:{source_file_id}",
            raw_values=None,
            normalized_values=normalized_values,
            confirmed_fields=None,
            override_by=None,
            override_reason=None,
            override_at=None,
            now=now,
        )
        if reason_codes is not None:
            connection.execute(
                jobs.insert().values(
                    id=f"job:{source_file_id}",
                    company_id="company_demo",
                    job_type="invoice_ocr",
                    source_channel="desktop",
                    initiator_id="user_employee_1",
                    business_ref_type="source_file",
                    business_ref_id=source_file_id,
                    task_state="failed",
                    verification_status="WARN",
                    latest_message="invoice OCR checker requires review",
                    created_at=now,
                    updated_at=now,
                )
            )
            connection.execute(
                job_check_results.insert().values(
                    id=f"check:{source_file_id}",
                    job_id=f"job:{source_file_id}",
                    checker_name="invoice_ocr_checker",
                    status="WARN",
                    reason_code=reason_codes[0],
                    summary="invoice OCR checker requires review",
                    details_json={"reason_codes": reason_codes},
                    checked_version=1,
                    rule_version="test",
                    checked_at=now,
                    created_at=now,
                )
            )


def _seed_source_file_only(
    *,
    source_file_id: str,
    company_id: str = "company_demo",
    original_filename: str | None = None,
) -> None:
    """只写入 source_file，用于验证 OCR 尚未产出发票行时也能生成审批草稿。"""
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id=company_id,
                storage_key=f"uploads/{company_id}/{source_file_id}.pdf",
                original_filename=original_filename,
                mime_type="application/pdf",
                file_size=1024,
                checksum=f"checksum-{company_id}-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_employee_1" if company_id == "company_demo" else None,
                created_at=now,
                updated_at=now,
            )
        )


def _seed_failed_ocr_source_file(
    *,
    source_file_id: str,
    company_id: str = "company_demo",
    original_filename: str | None = None,
) -> None:
    """写入 OCR worker 失败后的证据形态：只有 source_file 与 failed job，没有 invoice。"""
    # 这里先复用“仅上传成功”的基础夹具，再补一条 failed job，
    # 明确模拟“文件已入库，但 OCR 在产出 invoice 之前终止”的运行时形态。
    _seed_source_file_only(
        source_file_id=source_file_id,
        company_id=company_id,
        original_filename=original_filename,
    )
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            jobs.insert().values(
                id=f"job:{source_file_id}",
                company_id=company_id,
                job_type="invoice_ocr",
                source_channel="desktop",
                initiator_id="user_employee_1",
                business_ref_type="source_file",
                business_ref_id=source_file_id,
                task_state="failed",
                verification_status="FAIL",
                latest_message="OCR failed: document is not a voucher",
                failure_reason="document is not a voucher",
                finished_at=now,
                created_at=now,
                updated_at=now,
            )
        )


def _latest_ocr_evidence_precheck(ticket_id: str) -> dict[str, object]:
    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(approval_rule_hits)
                .where(
                    approval_rule_hits.c.ticket_id == ticket_id,
                    approval_rule_hits.c.rule_code == "ocr_evidence_precheck",
                )
                .order_by(approval_rule_hits.c.created_at.desc())
            )
            .mappings()
            .first()
        )
    assert row is not None
    snapshot = row["snapshot_json"]
    assert isinstance(snapshot, dict)
    return snapshot


def _assert_ocr_precheck_rejected(response: object, expected_code: str) -> None:
    """提交前 OCR 证据门禁应直接阻断，不能生成 pending_supplemental 审批单。"""
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "approval_ocr_evidence_not_ready"
    assert detail["consumer_readiness"] == "blocked"
    assert expected_code in detail["blocking_codes"]


def _approval_audit_counts(ticket_id: str) -> tuple[int, int]:
    """读取审批动作日志和 rule_hit 数量，用于确认 OCR 幂等不会写审批副作用。"""
    with get_engine().begin() as connection:
        action_log_count = len(
            connection.execute(
                select(approval_action_logs.c.id).where(
                    approval_action_logs.c.ticket_id == ticket_id
                )
            )
            .mappings()
            .all()
        )
        rule_hit_count = len(
            connection.execute(
                select(approval_rule_hits.c.id).where(approval_rule_hits.c.ticket_id == ticket_id)
            )
            .mappings()
            .all()
        )
    return action_log_count, rule_hit_count


def _approval_downstream_jobs(ticket_id: str) -> list[dict[str, object]]:
    """读取某个审批单触发的 PRD09 下游任务。"""
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(jobs)
                .where(
                    jobs.c.business_ref_type == "reconciliation_approval_ticket",
                    jobs.c.business_ref_id == ticket_id,
                )
                .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _count_sql_debug_messages(messages: list[str], sql_fragment: str) -> int:
    return sum(1 for message in messages if sql_fragment in message)


def _json_mapping(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(key): item_value for key, item_value in value.items()}
    return {str(key): item_value for key, item_value in json.loads(str(value)).items()}


def _read_approval_detail_log_payloads(
    caplog: pytest.LogCaptureFixture,
) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    for record in caplog.records:
        if record.name != "keeya_api.routers.approvals":
            continue
        message = record.getMessage()
        if "this is debug info " not in message:
            continue
        payload = json.loads(message.split("this is debug info ", 1)[1])
        if isinstance(payload, dict) and str(payload.get("event_type", "")).startswith(
            "approval.detail."
        ):
            payloads.append({str(key): value for key, value in payload.items()})
    return payloads


def _seed_approval_detail_ticket(
    *,
    ticket_id: str,
    source_file_ids: list[str],
    applicant_id: str = "user_employee_1",
) -> None:
    """写入审批详情读取测试所需的最小审批单。"""

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                company_id="company_demo",
                ticket_type="expense",
                source_doc_id=source_file_ids[0],
                status="pending_finance",
                current_node="finance_review",
                applicant_id=applicant_id,
                amount_minor=24_100,
                currency="EUR",
                source_channel="desktop",
                counterparty_name="ACME SAS",
                external_reference="Approval detail perf fixture",
                evidence_source_file_ids=source_file_ids,
                reconciliation_status="pending",
                ticket_version=1,
                created_at=now,
                updated_at=now,
            )
        )


def _seed_approval_list_ticket(
    *,
    ticket_id: str,
    company_id: str = "company_demo",
    applicant_id: str = "user_employee_1",
    approver_id: str | None = None,
    counterparty_name: str = "ACME SAS",
    current_node: str | None = "finance_review",
    external_reference: str | None = None,
    purpose_description: str | None = None,
    status: str = "pending_finance",
) -> None:
    """写入审批列表 read model 测试所需的最小审批单。

    AI 编辑注释：列表接口验证的是审批对象投影和可见性，不应先通过状态机动作
    间接造数据；这里直接写 approval_tickets 与可选 action_log，保证测试只关注
    `all / 待我处理 / 我创建的 / 我审批的` 四个列表 scope 的查询边界。
    """
    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                company_id=company_id,
                ticket_type="expense",
                source_doc_id=f"doc-{ticket_id}",
                status=status,
                current_node=current_node,
                applicant_id=applicant_id,
                amount_minor=12_050,
                currency="EUR",
                source_channel="desktop",
                counterparty_name=counterparty_name,
                external_reference=external_reference,
                due_date=now,
                evidence_source_file_ids=[f"source-{ticket_id}"],
                reconciliation_status="pending",
                ticket_version=1,
                created_at=now,
                updated_at=now,
            )
        )
        if approver_id is not None:
            connection.execute(
                approval_action_logs.insert().values(
                    id=f"log-{ticket_id}",
                    company_id=company_id,
                    ticket_id=ticket_id,
                    node_code=current_node or "closed",
                    approver_id=approver_id,
                    action="approval.approve",
                    comment="reviewed in a previous node",
                    acted_at=now,
                )
            )
        if purpose_description is not None:
            connection.execute(
                approval_rule_hits.insert().values(
                    id=f"context-{ticket_id}",
                    company_id=company_id,
                    ticket_id=ticket_id,
                    rule_code="workflow_context_snapshot",
                    hit_result="info",
                    reason=None,
                    snapshot_json={"purpose_description": purpose_description},
                    created_at=now,
                )
            )

def _approval_working_set_path(memory_root: Path, filename: str) -> Path:
    candidates = sorted(memory_root.glob(f"companies/company_demo/sessions/*/*/{filename}"))
    assert candidates
    return candidates[0]


@pytest.fixture(autouse=True)
def approval_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """为每个测试方法准备独立数据库与鉴权配置。"""
    database_url = _seed_approval_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(
        "keeya_api.application.approval.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    # 路由测试默认不触发真实邮件通道；邮件通知行为由专门用例显式 monkeypatch 捕获。
    # 这样本机 application-local.yml 即使开启真实阿里云发送，也不会在全量 API 测试中误发。
    monkeypatch.setattr(
        "keeya_api.application.approval.dispatch_approval_email_notifications",
        lambda **_kwargs: None,
    )
    # 中文注释：审批 WebSocket hub 是进程级单例；测试里的 TestClient 会创建并关闭
    # 临时事件循环。这里按用例隔离订阅和 loop 引用，避免后续普通 HTTP 用例把广播投递
    # 到已经关闭的 loop。
    with approval_realtime_hub._lock:
        approval_realtime_hub._subscriptions.clear()
        approval_realtime_hub._socket_subscriptions.clear()
        approval_realtime_hub._event_loop = None
    reset_engine_cache()
    yield
    with approval_realtime_hub._lock:
        approval_realtime_hub._subscriptions.clear()
        approval_realtime_hub._socket_subscriptions.clear()
        approval_realtime_hub._event_loop = None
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
        },
    )


def _extract_approval_task_events(
    caplog: pytest.LogCaptureFixture,
    *,
    tool_name: str,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "approval_telemetry %s" or not record.args:
            continue
        event = record.args[0] if isinstance(record.args, tuple) else record.args
        if not isinstance(event, dict):
            continue
        if event.get("event_type") not in {"task.created", "task.state_changed"}:
            continue
        if event.get("tool_name") != tool_name:
            continue
        events.append(event)
    return events


def _assert_approval_task_contract(
    events: list[dict[str, object]],
    *,
    expected_role: str,
    expected_channel: str,
    expected_business_ref_id: str,
) -> None:
    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "task.state_changed",
    ]
    assert all(event["module"] == "approval" for event in events)
    assert all(event["company_ref"] == "company_demo" for event in events)
    assert all(event["role"] == expected_role for event in events)
    assert all(event["channel"] == expected_channel for event in events)
    assert all(event["business_ref_type"] == "approval_ticket" for event in events)
    assert all(event["business_ref_id"] == expected_business_ref_id for event in events)
    assert all(event["verification_status"] == "pending" for event in events)
    assert events[1]["previous_task_state"] == "queued"
    assert events[1]["next_task_state"] == "running"
    assert events[2]["previous_task_state"] == "running"
    assert events[2]["next_task_state"] == "succeeded"


def test_approval_list_route_scopes_visible_tickets_by_actor_role() -> None:
    """Approvals 列表在 All 和 Draft scope 中展示当前申请人的未删除草稿。"""
    client = TestClient(app)
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}

    _seed_approval_list_ticket(
        ticket_id="approval_finance_action",
        counterparty_name="Finance action vendor",
        current_node="finance_review",
        purpose_description="Team lunch reimbursement",
        status="pending_finance",
    )
    _seed_approval_list_ticket(
        ticket_id="approval_employee_draft",
        counterparty_name="Employee draft vendor",
        current_node="applicant_draft",
        status="draft",
    )
    _seed_approval_list_ticket(
        ticket_id="approval_finance_reviewed",
        approver_id="user_finance_1",
        counterparty_name="Reviewed vendor",
        current_node="closed",
        status="approved",
    )
    _seed_approval_list_ticket(
        ticket_id="approval_owner_action",
        counterparty_name="Owner action vendor",
        current_node="owner_review",
        status="pending_owner",
    )
    _seed_approval_list_ticket(
        ticket_id="approval_other_company",
        company_id="company_other",
        counterparty_name="Other company vendor",
        current_node="finance_review",
        status="pending_finance",
    )

    all_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=finance_headers,
    )
    assert all_response.status_code == 200
    all_payload = all_response.json()
    assert all_payload["scope"] == "all"
    assert all_payload["total"] == 2
    assert {item["ticket"]["id"] for item in all_payload["items"]} == {
        "approval_finance_action",
        "approval_finance_reviewed",
    }
    assert "approval_owner_action" not in {
        item["ticket"]["id"] for item in all_payload["items"]
    }
    assert "approval_other_company" not in {
        item["ticket"]["id"] for item in all_payload["items"]
    }
    owner_all_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=owner_headers,
    )
    assert owner_all_response.status_code == 200
    assert {item["ticket"]["id"] for item in owner_all_response.json()["items"]} == {
        "approval_owner_action"
    }
    employee_all_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=employee_headers,
    )
    assert employee_all_response.status_code == 200
    assert {item["ticket"]["id"] for item in employee_all_response.json()["items"]} == {
        "approval_employee_draft",
        "approval_finance_action",
        "approval_finance_reviewed",
        "approval_owner_action",
    }
    finance_item = next(
        item for item in all_payload["items"] if item["ticket"]["id"] == "approval_finance_action"
    )
    assert finance_item["title"] == "Finance action vendor"
    assert finance_item["applicant_label"] == "employee@example.com"
    assert finance_item["purpose"] == "Team lunch reimbursement"

    action_response = client.get(
        "/api/approvals?scope=action_required&page=1&page_size=20",
        headers=finance_headers,
    )
    assert action_response.status_code == 200
    assert [item["ticket"]["id"] for item in action_response.json()["items"]] == [
        "approval_finance_action"
    ]
    assert action_response.json()["items"][0]["requires_action"] is True

    draft_response = client.get(
        "/api/approvals?scope=draft&page=1&page_size=20",
        headers=employee_headers,
    )
    finance_draft_response = client.get(
        "/api/approvals?scope=draft&page=1&page_size=20",
        headers=finance_headers,
    )
    assert draft_response.status_code == 200
    assert draft_response.json()["scope"] == "draft"
    assert [item["ticket"]["id"] for item in draft_response.json()["items"]] == [
        "approval_employee_draft"
    ]
    assert draft_response.json()["items"][0]["requires_action"] is True
    assert finance_draft_response.status_code == 200
    assert finance_draft_response.json()["items"] == []

    submitted_response = client.get(
        "/api/approvals?scope=submitted_by_me&page=1&page_size=20",
        headers=employee_headers,
    )
    assert submitted_response.status_code == 200
    assert {item["ticket"]["id"] for item in submitted_response.json()["items"]} == {
        "approval_employee_draft",
        "approval_finance_action",
        "approval_finance_reviewed",
        "approval_owner_action",
    }
    assert all(item["submitted_by_me"] is True for item in submitted_response.json()["items"])
    submitted_draft_item = next(
        item
        for item in submitted_response.json()["items"]
        if item["ticket"]["id"] == "approval_employee_draft"
    )
    assert submitted_draft_item["ticket"]["status"] == "draft"
    assert submitted_draft_item["requires_action"] is True

    reviewed_response = client.get(
        "/api/approvals?scope=reviewed_by_me&page=1&page_size=20",
        headers=finance_headers,
    )
    assert reviewed_response.status_code == 200
    assert {item["ticket"]["id"] for item in reviewed_response.json()["items"]} == {
        "approval_finance_action",
        "approval_finance_reviewed",
    }
    assert all(item["reviewed_by_me"] is True for item in reviewed_response.json()["items"])

    search_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20&search=Reviewed",
        headers=finance_headers,
    )
    assert search_response.status_code == 200
    assert [item["ticket"]["id"] for item in search_response.json()["items"]] == [
        "approval_finance_reviewed"
    ]


def test_approval_detail_keeps_historical_reviewer_access_after_node_moves() -> None:
    """部门负责人审批后，即使节点流转到财务，也应继续可回看详情。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_detail_reviewed_1",
            "source_doc_id": "invoice_demo_api_detail_reviewed_1",
            "amount_minor": 120000,
            "currency": "EUR",
            "source_channel": "team_bot",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "department head approved", "ticket_version": 1},
    )
    assert approve_response.status_code == 200
    assert approve_response.json()["ticket"]["current_node"] == "finance_review"

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=department_head_headers,
    )

    assert detail_response.status_code == 200
    assert detail_response.json()["ticket"]["id"] == ticket_id
    assert any(
        log["approver_id"] == "user_department_head_1"
        for log in detail_response.json()["action_logs"]
    )


def test_approval_list_keeps_department_head_reviewed_ticket_after_node_moves() -> None:
    """部门负责人审批后，列表仍应展示自己处理过的审批单。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_list_reviewed_1",
            "source_doc_id": "invoice_demo_api_list_reviewed_1",
            "amount_minor": 120000,
            "currency": "EUR",
            "source_channel": "team_bot",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "department head approved", "ticket_version": 1},
    )
    assert approve_response.status_code == 200
    assert approve_response.json()["ticket"]["current_node"] == "finance_review"

    reviewed_response = client.get(
        "/api/approvals?scope=reviewed_by_me&page=1&page_size=20",
        headers=department_head_headers,
    )
    reviewed_items = reviewed_response.json()["items"]

    assert reviewed_response.status_code == 200
    assert ticket_id in {item["ticket"]["id"] for item in reviewed_items}
    assert next(item for item in reviewed_items if item["ticket"]["id"] == ticket_id)[
        "reviewed_by_me"
    ] is True


def test_approval_detail_allows_applicant_alias_session_to_read_draft_and_save() -> None:
    """同一申请人跨端 actor_id / user_id 不一致时，仍应能查看并继续编辑自己的 draft。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_alias_view_1",
        invoice_id="invoice_alias_view_1",
    )
    with get_engine().begin() as connection:
        # 中文注释：真实环境里 Teams actor_id 可能是 Graph/Teams 用户标识，
        # Desktop actor_id 则是内部 user_id。这里显式写入 binding + 双 session，
        # 用回归测试守住“同一人跨端查看自己的审批草稿”这条权限边界。
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "teams:chat:employee-alias-session",
                    "company_id": "company_demo",
                    "actor_id": "teams-user-employee-alias",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_company_demo_employee_alias",
                company_id="company_demo",
                user_id="user_employee_1",
                teams_user_id="teams-user-employee-alias",
                teams_tenant_id="tenant-employee",
                teams_object_id="object-employee",
                teams_conversation_id="conversation-employee",
                teams_user_name="Employee Alias",
                conversation_reference={
                    "service_url": "https://service.example.com",
                    "conversation_id": "conversation-employee",
                    "bot_id": "bot-employee",
                },
                binding_status="active",
                matched_by="tid_oid",
            )
        )

    client = TestClient(app)
    teams_headers = {"X-Keeya-Session-Id": "teams:chat:employee-alias-session"}
    desktop_headers = {"X-Keeya-Session-Id": "web:desktop:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=teams_headers,
        json={
            "source_file_id": "file_invoice_alias_view_1",
            "approval_intent": "expense",
            "purpose_description": "Alias employee taxi",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=desktop_headers,
    )
    save_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/save",
        headers=desktop_headers,
        json={
            "ticket_version": 1,
            "purpose_description": "Desktop alias update",
        },
    )
    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=desktop_headers,
        json={
            "ticket_version": 2,
            "purpose_description": "Desktop alias update",
            "amount_minor": 12345,
        },
    )

    assert detail_response.status_code == 200
    assert detail_response.json()["ticket"]["id"] == ticket_id
    assert save_response.status_code == 200
    assert save_response.json()["workflow_context"]["purpose_description"] == "Desktop alias update"
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"


def test_approval_detail_allows_historical_reviewer_alias_session_after_owner_node_moves() -> None:
    """同一审批人跨端身份别名不一致时，审批完成后仍应保留只读回看权限。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    with get_engine().begin() as connection:
        # 中文注释：owner 在 Teams 轻审批与 Desktop 详情回看之间会跨 `actor_id` /
        # `user_id` 两套身份键；这条测试验证“我审批过的单据”不会因为端切换而丢失详情权限。
        connection.execute(
            sessions.insert().values(
                id="teams:chat:owner-alias-session",
                company_id="company_demo",
                actor_id="teams-user-owner-alias",
                actor_type="user",
                channel="team_bot",
            )
        )
        connection.execute(
            teams_user_bindings.insert().values(
                id="binding_company_demo_owner_alias",
                company_id="company_demo",
                user_id="user_owner_1",
                teams_user_id="teams-user-owner-alias",
                teams_tenant_id="tenant-owner",
                teams_object_id="object-owner",
                teams_conversation_id="conversation-owner",
                teams_user_name="Owner Alias",
                conversation_reference={
                    "service_url": "https://service.example.com",
                    "conversation_id": "conversation-owner",
                    "bot_id": "bot-owner",
                },
                binding_status="active",
                matched_by="tid_oid",
            )
        )

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_owner_alias_review_1",
            "source_doc_id": "invoice_demo_owner_alias_review_1",
            "amount_minor": 300000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    assert (
        client.post(
            f"/api/approvals/{ticket_id}/approve",
            headers=department_head_headers,
            json={"comment": "department head approved", "ticket_version": 1},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/approvals/{ticket_id}/approve",
            headers=finance_headers,
            json={"comment": "finance approved", "ticket_version": 1},
        ).status_code
        == 200
    )

    owner_teams_headers = {"X-Keeya-Session-Id": "teams:chat:owner-alias-session"}
    owner_desktop_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}
    owner_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=owner_teams_headers,
        json={"comment": "owner teams approved", "ticket_version": 1},
    )
    assert owner_approve_response.status_code == 200

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=owner_desktop_headers,
    )

    assert detail_response.status_code == 200
    # 中文注释：详情响应对 approver_id 做 canonical user_id 归一，
    # 这样前端时间线和回看权限都基于稳定成员身份，而不是 Teams 临时 actor id。
    assert any(
        log["approver_id"] == "user_owner_1"
        for log in detail_response.json()["action_logs"]
    )


def test_approval_route_dispatches_email_notification_on_approved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批终局通过并归档时，应调用邮件发送接口处理 email 通知计划。"""
    captured_notifications: list[list[object]] = []

    def _capture_send(
        *,
        company_id: str,
        ticket_id: str,
        notifications: list[object],
    ) -> None:
        assert company_id == "company_demo"
        assert ticket_id
        captured_notifications.append(list(notifications))

    monkeypatch.setattr(
        "keeya_api.application.approval.dispatch_approval_email_notifications",
        _capture_send,
    )

    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    submit_response = client.post(
        "/api/approvals/external-service/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_purchase_api_mail_1",
            "source_doc_id": "service_purchase_quote_api_mail_1",
            "amount_minor": 20_000,
            "currency": "EUR",
            "verification_status": "PASS",
            "requires_department_review": False,
            "risk_tags": [],
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=finance_headers,
        json={"comment": "财务通过，小额采购直接通过", "ticket_version": 1},
    )
    assert approve_response.status_code == 200
    assert approve_response.json()["ticket"]["status"] == "closed"

    approved_receivers = [
        getattr(item, "receiver", "")
        for batch in captured_notifications
        for item in batch
        if getattr(item, "event_type", "") == "approval.approved"
        and getattr(item, "channel", "") == "email"
    ]

    assert approved_receivers == ["user_employee_1"]


def test_approval_route_dispatches_pending_finance_email_to_all_finance_approvers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批单到达财务节点时，应通知公司内全部 finance 角色成员。"""
    with get_engine().begin() as connection:
        connection.execute(
            users.insert().values(
                id="user_finance_2",
                email="finance2@example.com",
            )
        )
        connection.execute(
            user_company_access.insert().values(
                id="access_finance_2",
                company_id="company_demo",
                user_id="user_finance_2",
                role="finance",
            )
        )

    captured_notifications: list[list[object]] = []

    def _capture_send(
        *,
        company_id: str,
        ticket_id: str,
        notifications: list[object],
    ) -> None:
        assert company_id == "company_demo"
        assert ticket_id == "approval_purchase_api_pending_finance_mail_1"
        captured_notifications.append(list(notifications))

    monkeypatch.setattr(
        "keeya_api.application.approval.dispatch_approval_email_notifications",
        _capture_send,
    )

    client = TestClient(app)
    submit_response = client.post(
        "/api/approvals/external-service/submit",
        headers={"X-Keeya-Session-Id": "teams:chat:employee-session"},
        json={
            "ticket_id": "approval_purchase_api_pending_finance_mail_1",
            "source_doc_id": "service_purchase_quote_pending_finance_mail_1",
            "amount_minor": 20_000,
            "currency": "EUR",
            "verification_status": "PASS",
            "requires_department_review": False,
            "risk_tags": [],
        },
    )

    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_finance"

    pending_finance_receivers = [
        getattr(item, "receiver", "")
        for batch in captured_notifications
        for item in batch
        if getattr(item, "event_type", "") == "approval.pending_finance"
        and getattr(item, "channel", "") == "email"
    ]
    pending_finance_actions = [
        getattr(item, "next_action", "")
        for batch in captured_notifications
        for item in batch
        if getattr(item, "event_type", "") == "approval.pending_finance"
    ]

    assert pending_finance_receivers == ["user_finance_1", "user_finance_2"]
    assert "user_employee_1" not in pending_finance_receivers
    assert pending_finance_actions == ["review_approval_request", "review_approval_request"]


def _email_receivers_for_event(
    notification_batches: list[list[object]],
    event_type: str,
) -> list[str]:
    return [
        getattr(item, "receiver", "")
        for batch in notification_batches
        for item in batch
        if getattr(item, "event_type", "") == event_type
        and getattr(item, "channel", "") == "email"
    ]


def test_approval_route_dispatches_applicant_only_email_on_reject_and_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """驳回终局和退回补件邮件都只应发给单据申请人。"""
    captured_notifications: list[list[object]] = []

    def _capture_send(
        *,
        company_id: str,
        ticket_id: str,
        notifications: list[object],
    ) -> None:
        assert company_id == "company_demo"
        assert ticket_id
        captured_notifications.append(list(notifications))

    monkeypatch.setattr(
        "keeya_api.application.approval.dispatch_approval_email_notifications",
        _capture_send,
    )

    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}

    reject_submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_reject_mail_1",
            "source_doc_id": "invoice_demo_api_reject_mail_1",
            "amount_minor": 50_000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert reject_submit_response.status_code == 200
    reject_response = client.post(
        "/api/approvals/approval_expense_api_reject_mail_1/reject",
        headers=department_head_headers,
        json={"comment": "资料不完整，驳回", "ticket_version": 1},
    )
    assert reject_response.status_code == 200
    assert reject_response.json()["ticket"]["status"] == "closed"

    return_submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_return_mail_1",
            "source_doc_id": "invoice_demo_api_return_mail_1",
            "amount_minor": 50_000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert return_submit_response.status_code == 200
    return_response = client.post(
        "/api/approvals/approval_expense_api_return_mail_1/return",
        headers=department_head_headers,
        json={
            "comment": "请补充发票原件",
            "missing_fields": ["invoice_original"],
            "ticket_version": 1,
        },
    )
    assert return_response.status_code == 200
    assert return_response.json()["ticket"]["status"] == "pending_supplemental"

    rejected_receivers = _email_receivers_for_event(captured_notifications, "approval.rejected")
    supplemental_receivers = _email_receivers_for_event(
        captured_notifications,
        "approval.pending_supplemental",
    )

    assert rejected_receivers == ["user_employee_1"]
    assert supplemental_receivers == ["user_employee_1"]


def test_approval_route_refreshes_team_bot_card_after_approved_state_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Teams 来源审批单在正式状态推进后，应主动触发原卡刷新。"""

    refresh_calls: list[dict[str, object]] = []

    def _capture_refresh(*, company_id: str, ticket_id: str) -> None:
        refresh_calls.append(
            {
                "company_id": company_id,
                "ticket_id": ticket_id,
            }
        )

    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    submit_response = client.post(
        "/api/approvals/external-service/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_purchase_api_team_sync_1",
            "source_doc_id": "service_purchase_quote_team_sync_1",
            "amount_minor": 20_000,
            "currency": "EUR",
            "verification_status": "PASS",
            "source_channel": "team_bot",
            "requires_department_review": False,
            "risk_tags": [],
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    monkeypatch.setattr(
        "keeya_api.application.approval.refresh_team_bot_approval_card_for_ticket",
        _capture_refresh,
        raising=False,
    )

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=finance_headers,
        json={"comment": "财务通过，小额采购直接通过", "ticket_version": 1},
    )
    assert approve_response.status_code == 200
    assert approve_response.json()["ticket"]["status"] == "closed"
    assert refresh_calls == [
        {
            "company_id": "company_demo",
            "ticket_id": ticket_id,
        }
    ]


def test_confirmed_ocr_creates_idempotent_approval_draft() -> None:
    """confirmed OCR + legacy 请求应继续创建同一个可追溯 draft ticket。"""
    _seed_ocr_evidence(source_file_id="file_invoice_draft_1", invoice_id="invoice_draft_1")
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    request_payload = {
        "source_file_id": "file_invoice_draft_1",
        "approval_intent": "expense",
        "purpose_description": "Team lunch reimbursement",
    }
    first_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json=request_payload,
    )
    second_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json=request_payload,
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    first_payload = first_response.json()
    second_payload = second_response.json()
    ticket = first_payload["ticket"]
    workflow_context = first_payload["workflow_context"]

    assert ticket["id"] == second_payload["ticket"]["id"]
    assert ticket["id"].startswith("approval_")
    assert "approval_draft" not in ticket["id"]
    assert ticket["status"] == "draft"
    assert ticket["current_node"] == "applicant_draft"
    assert ticket["ticket_type"] == "expense"
    assert ticket["source_doc_id"] == "file_invoice_draft_1"
    assert ticket["evidence_source_file_ids"] == ["file_invoice_draft_1"]
    assert ticket["applicant_id"] == "user_employee_1"
    assert ticket["amount_minor"] == 12050
    assert workflow_context["approval_intent"] == "expense"
    assert workflow_context["purpose_description"] == "Team lunch reimbursement"
    assert workflow_context["ocr_evidence_items"][0]["evidence_status"] == "confirmed"
    assert _approval_downstream_jobs(ticket["id"]) == []

    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == "company_demo",
                    approval_tickets.c.id == ticket["id"],
                )
            )
            .mappings()
            .all()
        )
    assert len(rows) == 1


def test_confirmed_ocr_request_instance_allows_reusing_same_voucher() -> None:
    """同一凭证在不同审批请求实例下应创建独立 draft，实例内重试仍幂等。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_reusable_instance_1",
        invoice_id="invoice_reusable_instance_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    request_payload = {
        "source_file_id": "file_invoice_reusable_instance_1",
        "approval_intent": "expense",
        "purpose_description": "Reusable voucher reimbursement",
    }

    first_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={**request_payload, "approval_request_instance_id": "msg-reuse-1"},
    )
    retry_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={**request_payload, "approval_request_instance_id": "msg-reuse-1"},
    )
    second_instance_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={**request_payload, "approval_request_instance_id": "msg-reuse-2"},
    )

    assert first_response.status_code == 200
    assert retry_response.status_code == 200
    assert second_instance_response.status_code == 200
    first_payload = first_response.json()
    retry_payload = retry_response.json()
    second_payload = second_instance_response.json()
    assert first_payload["ticket"]["id"] == retry_payload["ticket"]["id"]
    assert first_payload["ticket"]["id"] != second_payload["ticket"]["id"]
    assert first_payload["workflow_context"]["approval_request_instance_id"] == "msg-reuse-1"
    assert second_payload["workflow_context"]["approval_request_instance_id"] == "msg-reuse-2"

    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == "company_demo",
                    approval_tickets.c.source_doc_id == "file_invoice_reusable_instance_1",
                )
            )
            .mappings()
            .all()
        )
    assert len(rows) == 2


def test_reused_voucher_new_instance_carries_duplicate_claim_but_can_submit() -> None:
    """新审批实例复用已提交凭证时应提示 duplicate_claim，但不把风险当提交阻断。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_reused_duplicate_1",
        invoice_id="invoice_reused_duplicate_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    request_payload = {
        "source_file_id": "file_invoice_reused_duplicate_1",
        "approval_intent": "expense",
        "purpose_description": "Duplicate warning reimbursement",
    }

    original_draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={**request_payload, "approval_request_instance_id": "msg-duplicate-original"},
    )
    assert original_draft_response.status_code == 200
    original_ticket_id = original_draft_response.json()["ticket"]["id"]
    original_submit_response = client.post(
        f"/api/approvals/drafts/{original_ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )
    assert original_submit_response.status_code == 200
    assert original_submit_response.json()["ticket"]["status"] == "pending_department_head"

    duplicate_draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={**request_payload, "approval_request_instance_id": "msg-duplicate-new"},
    )

    assert duplicate_draft_response.status_code == 200
    duplicate_payload = duplicate_draft_response.json()
    duplicate_ticket_id = duplicate_payload["ticket"]["id"]
    workflow_context = duplicate_payload["workflow_context"]
    assert duplicate_ticket_id != original_ticket_id
    assert workflow_context["duplicate_claim_detected"] is True
    assert workflow_context["duplicate_claim_candidate_count"] == 1
    assert workflow_context["duplicate_claim_source_file_ids"] == [
        "file_invoice_reused_duplicate_1"
    ]
    assert "duplicate_claim" in workflow_context["ocr_evidence_warnings"]
    assert "duplicate_claim" not in workflow_context["draft_missing_fields"]

    duplicate_submit_response = client.post(
        f"/api/approvals/drafts/{duplicate_ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )

    assert duplicate_submit_response.status_code == 200
    submitted_payload = duplicate_submit_response.json()
    assert submitted_payload["ticket"]["status"] == "pending_department_head"
    assert any(
        item["rule_code"] == "risk_tag:duplicate_claim"
        for item in submitted_payload["rule_hits"]
    )


def test_repeated_ocr_intake_for_submitted_ticket_rehydrates_evidence_missing_snapshot() -> None:
    """已提交审批单重复 intake 时，不能因为历史 snapshot 缺失丢失凭证行。

    AI 编辑注释：用户清理测试数据或历史版本迁移后，非 draft ticket 仍可能保留
    source_file 绑定但缺少 workflow_context_snapshot。本用例删除 snapshot 后再次
    调用 from-ocr，要求应用层从当前 source_file / invoice / OCR record 重新拼出
    evidence，避免 Main Chat 只拿到一张没有凭证行的历史审批卡。
    """
    _seed_ocr_evidence(
        source_file_id="file_invoice_reupload_submitted_1",
        invoice_id="invoice_reupload_submitted_1",
        original_filename="submitted-reupload.pdf",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    request_payload = {
        "source_file_id": "file_invoice_reupload_submitted_1",
        "approval_intent": "expense",
        "purpose_description": "Already submitted reimbursement",
    }

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json=request_payload,
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"

    with get_engine().begin() as connection:
        connection.execute(
            approval_rule_hits.delete().where(
                approval_rule_hits.c.company_id == "company_demo",
                approval_rule_hits.c.ticket_id == ticket_id,
                approval_rule_hits.c.rule_code == "workflow_context_snapshot",
            )
        )

    repeat_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json=request_payload,
    )

    assert repeat_response.status_code == 200
    repeat_payload = repeat_response.json()
    evidence_items = repeat_payload["workflow_context"]["ocr_evidence_items"]
    assert repeat_payload["message"] == "approval draft already submitted"
    assert repeat_payload["ticket"]["id"] == ticket_id
    assert repeat_payload["ticket"]["status"] == "pending_department_head"
    assert repeat_payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"
    assert repeat_payload["workflow_context"]["evidence_source_file_ids"] == [
        "file_invoice_reupload_submitted_1"
    ]
    assert evidence_items[0]["source_file_id"] == "file_invoice_reupload_submitted_1"
    assert evidence_items[0]["evidence_status"] == "confirmed"
    assert evidence_items[0]["amount_ttc"] == 120.5


def test_approval_draft_intake_keeps_multiple_invoice_rows() -> None:
    """多张发票应进入同一草稿，并在凭证列表里各自保留处理状态。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_multi_1",
        invoice_id="invoice_draft_multi_1",
        original_filename="taxi-1.pdf",
        confirmed_fields={
            "supplier_name": "Taxi One",
            "invoice_number": "INV-MULTI-1",
            "invoice_date": "2026-04-16",
            "amount_ttc": 100,
            "currency": "EUR",
        },
    )
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_multi_2",
        invoice_id="invoice_draft_multi_2",
        original_filename="taxi-2.pdf",
        confirmed_fields={
            "supplier_name": "Taxi Two",
            "invoice_number": "INV-MULTI-2",
            "invoice_date": "2026-04-17",
            "amount_ttc": 200,
            "currency": "EUR",
        },
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_multi_1",
            "source_file_ids": [
                "file_invoice_draft_multi_1",
                "file_invoice_draft_multi_2",
            ],
            "approval_intent": "expense",
            "purpose_description": "Multi invoice reimbursement",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ticket"]["source_doc_id"] == "file_invoice_draft_multi_1"
    assert payload["ticket"]["evidence_source_file_ids"] == [
        "file_invoice_draft_multi_1",
        "file_invoice_draft_multi_2",
    ]
    assert payload["ticket"]["amount_minor"] == 30000
    evidence_items = payload["workflow_context"]["ocr_evidence_items"]
    assert [item["source_file_id"] for item in evidence_items] == [
        "file_invoice_draft_multi_1",
        "file_invoice_draft_multi_2",
    ]
    assert [item["evidence_status"] for item in evidence_items] == [
        "confirmed",
        "confirmed",
    ]


def test_approval_draft_intake_accepts_non_ready_ocr_but_rejects_cross_company() -> None:
    """draft intake 可展示同公司非 ready OCR 证据，但不能跨租户绑定。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_pending_1",
        invoice_id="invoice_draft_pending_1",
        confirmation_status="pending_review",
    )
    _seed_source_file_only(source_file_id="file_invoice_draft_missing_ocr_1")
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_other_company_1",
        invoice_id="invoice_draft_other_company_1",
        company_id="company_other",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    pending_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_pending_1",
            "approval_intent": "expense",
            "purpose_description": "Pending OCR draft",
        },
    )
    missing_ocr_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_missing_ocr_1",
            "approval_intent": "external_service_purchase",
            "purpose_description": "OCR still running draft",
        },
    )
    cross_company_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_other_company_1",
            "approval_intent": "expense",
            "purpose_description": "Cross company draft",
        },
    )

    assert pending_response.status_code == 200
    pending_payload = pending_response.json()
    assert pending_payload["ticket"]["status"] == "draft"
    assert pending_payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"
    assert pending_payload["workflow_context"]["ocr_evidence_items"][0]["evidence_status"] == (
        "pending_confirmation"
    )
    assert pending_payload["workflow_context"]["ocr_evidence_items"][0]["blocking_codes"] == []
    assert pending_payload["workflow_context"]["ocr_evidence_items"][0]["warning_codes"] == [
        "ocr_evidence_pending_confirmation"
    ]
    assert missing_ocr_response.status_code == 200
    missing_ocr_payload = missing_ocr_response.json()
    assert missing_ocr_payload["ticket"]["ticket_type"] == "external_service_purchase"
    assert missing_ocr_payload["ticket"]["amount_minor"] == 0
    missing_ocr_item = missing_ocr_payload["workflow_context"]["ocr_evidence_items"][0]
    assert missing_ocr_item["evidence_status"] == "confirmed"
    assert missing_ocr_item["document_type"] == "external_service_material"
    assert missing_ocr_item["supplier_name"] is None
    assert missing_ocr_item["invoice_date"] is None
    assert missing_ocr_item["amount_ttc"] is None
    assert missing_ocr_item["currency"] is None
    assert missing_ocr_item["blocking_codes"] == []
    assert "external_service_non_ocr_evidence" in missing_ocr_item["warning_codes"]
    assert missing_ocr_payload["workflow_context"]["ocr_evidence_blocking_codes"] == []
    assert missing_ocr_payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"
    assert cross_company_response.status_code == 403
    assert cross_company_response.json()["detail"] == "approval evidence belongs to another company"


def test_collection_draft_shows_pending_review_ocr_candidates() -> None:
    """回款 legal-only WARN 应展示 OCR 候选字段但不强制 Review。"""

    _seed_pending_review_ocr_candidate(
        source_file_id="file_collection_intergaz_pending_1",
        invoice_id="invoice_collection_intergaz_pending_1",
        reason_codes=["LEGAL_ELEMENT_RISK"],
        normalized_values={
            "supplier_name": "Intergaz SIA",
            "invoice_number": "IGD268837",
            "invoice_date": "2021-05-20",
            "amount_ht": 88.97,
            "tva_amount": 18.68,
            "amount_ttc": 107.65,
            "currency": "EUR",
            "document_type": "facture",
        },
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_collection_intergaz_pending_1",
            "approval_intent": "customer_collection",
            "purpose_description": "提交收款确认审批",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ticket"]["ticket_type"] == "customer_collection"
    # AI 编辑注释：OCR WARN 候选值只能作为草稿表单预填，不能把 evidence
    # 直接标成 confirmed；legal-only 风险在回款审批里只作为非阻断 warning 留痕。
    assert payload["ticket"]["amount_minor"] == 10765
    assert payload["ticket"]["counterparty_name"] == "Intergaz SIA"
    evidence = payload["workflow_context"]["ocr_evidence_items"][0]
    assert evidence["evidence_status"] == "review_recommended"
    assert evidence["supplier_name"] == "Intergaz SIA"
    assert evidence["invoice_number"] == "IGD268837"
    assert evidence["invoice_date"] == "2021-05-20"
    assert evidence["amount_ttc"] == 107.65
    assert evidence["currency"] == "EUR"
    assert evidence["warning_codes"] == ["LEGAL_ELEMENT_RISK"]
    assert evidence["blocking_codes"] == []
    assert payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"

    submit_response = client.post(
        f"/api/approvals/drafts/{payload['ticket']['id']}/submit",
        headers=employee_headers,
        json={"ticket_version": payload["ticket"]["ticket_version"]},
    )
    assert submit_response.status_code == 200
    submit_payload = submit_response.json()
    assert submit_payload["ticket"]["status"] == "pending_finance"
    submitted_snapshot = _latest_ocr_evidence_precheck(payload["ticket"]["id"])
    submitted_evidence = submitted_snapshot["ocr_evidence_items"][0]
    assert submitted_evidence["evidence_status"] == "review_recommended"
    assert submitted_evidence["warning_codes"] == ["LEGAL_ELEMENT_RISK"]


def test_collection_review_recommended_evidence_maps_to_recognized_card_status() -> None:
    """回款非阻断 legal 风险在 Main Chat 卡片中不应重新变成 Review 动作。"""

    card = build_approval_submit_card_from_detail_response(
        ApprovalTicketDetailResponseContract(
            ticket=ApprovalTicketContract(
                id="approval_collection_legal_warn_1",
                company_id="company_demo",
                ticket_type="customer_collection",
                source_doc_id="file_collection_legal_warn_1",
                status="draft",
                current_node="applicant_draft",
                applicant_id="user_employee_1",
                amount_minor=10765,
                currency="EUR",
                source_channel=SourceChannel.DESKTOP,
                counterparty_name="Intergaz SIA",
                evidence_source_file_ids=["file_collection_legal_warn_1"],
            ),
            action_logs=[],
            rule_hits=[],
            workflow_context={
                "ocr_evidence_items": [
                    {
                        "source_file_id": "file_collection_legal_warn_1",
                        "source_name": "InterGaz 08.pdf",
                        "evidence_status": "review_recommended",
                        "verification_status": "WARN",
                        "confirmation_status": "pending_review",
                        "supplier_name": "Intergaz SIA",
                        "invoice_date": "2021-08-26",
                        "amount_ttc": 107.65,
                        "currency": "EUR",
                        "warning_codes": ["LEGAL_ELEMENT_RISK"],
                        "blocking_codes": [],
                    }
                ],
                "ocr_evidence_warnings": ["LEGAL_ELEMENT_RISK"],
                "ocr_evidence_blocking_codes": [],
                "ocr_evidence_consumer_readiness": "ready",
            },
        )
    )

    evidence_row = card["evidence_rows"][0]
    assert evidence_row["evidence_status"] == "review_recommended"
    assert evidence_row["card_status"] == "recognized"
    assert evidence_row["display_status"] == "Recognized"
    assert card["submit_action"]["enabled"] is True


def test_collection_detail_refreshes_processing_draft_when_ocr_finishes() -> None:
    """回款草稿也必须跟随 OCR 完成刷新 evidence 字段。"""

    _seed_source_file_only(source_file_id="file_collection_draft_refresh_1")
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_collection_draft_refresh_1",
            "approval_intent": "customer_collection",
            "purpose_description": "Refresh collection OCR draft",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]
    assert draft_response.json()["workflow_context"]["ocr_evidence_items"][0][
        "evidence_status"
    ] == "missing_ocr_result"

    _seed_ocr_result_for_existing_source_file(
        source_file_id="file_collection_draft_refresh_1",
        invoice_id="invoice_collection_draft_refresh_1",
    )

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )

    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["ticket"]["amount_minor"] == 12050
    evidence = detail_payload["workflow_context"]["ocr_evidence_items"][0]
    assert evidence["evidence_status"] == "confirmed"
    assert evidence["supplier_name"] == "ACME SAS"
    assert evidence["invoice_date"] == "2026-04-17"
    assert evidence["amount_ttc"] == 120.5


def test_approval_detail_refreshes_processing_draft_when_ocr_finishes() -> None:
    """详情轮询应把后台完成的 OCR 结果回填到 draft，而不是一直停在处理中。"""
    _seed_source_file_only(source_file_id="file_invoice_draft_refresh_1")
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_refresh_1",
            "approval_intent": "expense",
            "purpose_description": "Refresh OCR draft",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]
    assert draft_response.json()["ticket"]["amount_minor"] == 0
    assert draft_response.json()["workflow_context"]["ocr_evidence_items"][0][
        "evidence_status"
    ] == "missing_ocr_result"

    _seed_ocr_result_for_existing_source_file(
        source_file_id="file_invoice_draft_refresh_1",
        invoice_id="invoice_draft_refresh_1",
    )

    first_detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )
    second_detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )

    assert first_detail_response.status_code == 200
    first_payload = first_detail_response.json()
    assert first_payload["ticket"]["status"] == "draft"
    assert first_payload["ticket"]["amount_minor"] == 12050
    assert first_payload["ticket"]["ticket_version"] == 2
    assert first_payload["workflow_context"]["draft_missing_fields"] == []
    assert first_payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"
    assert first_payload["workflow_context"]["ocr_evidence_items"][0][
        "evidence_status"
    ] == "confirmed"
    assert second_detail_response.status_code == 200
    assert second_detail_response.json()["ticket"]["ticket_version"] == 2


def test_approval_detail_refreshes_each_processing_evidence_row_independently() -> None:
    """多凭证草稿轮询时，先完成的凭证应单行更新，未完成的继续保持处理中。"""

    _seed_source_file_only(
        source_file_id="file_invoice_draft_refresh_many_1",
        original_filename="first-processing.pdf",
    )
    _seed_source_file_only(
        source_file_id="file_invoice_draft_refresh_many_2",
        original_filename="second-processing.pdf",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_refresh_many_1",
            "source_file_ids": [
                "file_invoice_draft_refresh_many_1",
                "file_invoice_draft_refresh_many_2",
            ],
            "approval_intent": "expense",
            "purpose_description": "Refresh mixed OCR draft",
        },
    )

    assert draft_response.status_code == 200
    draft_payload = draft_response.json()
    ticket_id = draft_payload["ticket"]["id"]
    draft_items = {
        item["source_file_id"]: item
        for item in draft_payload["workflow_context"]["ocr_evidence_items"]
    }
    assert draft_items["file_invoice_draft_refresh_many_1"]["evidence_status"] == (
        "missing_ocr_result"
    )
    assert draft_items["file_invoice_draft_refresh_many_2"]["evidence_status"] == (
        "missing_ocr_result"
    )

    _seed_ocr_result_for_existing_source_file(
        source_file_id="file_invoice_draft_refresh_many_2",
        invoice_id="invoice_draft_refresh_many_2",
    )

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )

    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    detail_items = {
        item["source_file_id"]: item
        for item in detail_payload["workflow_context"]["ocr_evidence_items"]
    }
    assert detail_items["file_invoice_draft_refresh_many_1"]["evidence_status"] == (
        "missing_ocr_result"
    )
    assert detail_items["file_invoice_draft_refresh_many_2"]["evidence_status"] == "confirmed"
    assert detail_payload["ticket"]["amount_minor"] == 12050
    assert "ocr_evidence_missing_ocr_result" in detail_payload["workflow_context"][
        "ocr_evidence_blocking_codes"
    ]


def test_approval_draft_intake_accepts_failed_ocr_and_submit_uses_manual_amount() -> None:
    """FAIL 凭证不再因 OCR 状态阻断审批；手工金额可进入正式审批。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_fail_1",
        invoice_id="invoice_draft_fail_1",
        verification_status="FAIL",
        confirmation_status="pending_upload",
        confirmed_fields={},
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_fail_1",
            "approval_intent": "expense",
            "purpose_description": "Failed OCR draft",
        },
    )

    assert draft_response.status_code == 200
    draft_payload = draft_response.json()
    ticket_id = draft_payload["ticket"]["id"]
    assert draft_payload["workflow_context"]["ocr_evidence_items"][0]["evidence_status"] == (
        "failed"
    )
    assert draft_payload["workflow_context"]["ocr_evidence_items"][0]["warning_codes"] == [
        "ocr_evidence_failed"
    ]

    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"amount_minor": 14567, "ticket_version": 1},
    )

    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"
    assert submit_response.json()["ticket"]["amount_minor"] == 14567


def test_review_failed_ocr_evidence_updates_draft_amount_and_submit() -> None:
    """Review 弹窗保存字段后，草稿金额按 Review 金额重算并可提交审批。"""

    _seed_failed_ocr_source_file(
        source_file_id="file_invoice_draft_review_fail_1",
        original_filename="review-failed.pdf",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_review_fail_1",
            "approval_intent": "expense",
            "purpose_description": "Review failed OCR draft",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    review_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/evidence/file_invoice_draft_review_fail_1/review",
        headers=employee_headers,
        json={
            "ticket_version": 1,
            "reviewed_fields": {
                "amount_ttc": 191.45,
                "currency": "EUR",
                "document_type": "facture",
                "invoice_date": "2026-04-24",
                "invoice_number": "MANUAL-2026-01",
                "pcg_account": "626",
                "suggested_category_id": "telecom_internet",
                "supplier_name": "Manual Supplier SAS",
            },
        },
    )

    assert review_response.status_code == 200
    reviewed_payload = review_response.json()
    assert reviewed_payload["ticket"]["amount_minor"] == 19145
    assert reviewed_payload["ticket"]["ticket_version"] == 2
    reviewed_item = reviewed_payload["workflow_context"]["ocr_evidence_items"][0]
    assert reviewed_item["evidence_status"] == "reviewed"
    assert reviewed_item["amount_ttc"] == 191.45
    assert reviewed_item["invoice_number"] == "MANUAL-2026-01"
    assert reviewed_item["suggested_category_id"] == "telecom_internet"
    assert reviewed_item["pcg_account"] == "626"
    assert reviewed_payload["workflow_context"]["draft_missing_fields"] == []
    assert reviewed_payload["workflow_context"]["evidence_reviews"][0]["source_file_id"] == (
        "file_invoice_draft_review_fail_1"
    )
    assert reviewed_payload["workflow_context"]["evidence_reviews"][0]["reviewed_fields"][
        "suggested_category_id"
    ] == "telecom_internet"
    assert reviewed_payload["workflow_context"]["evidence_reviews"][0]["reviewed_fields"][
        "pcg_account"
    ] == "626"

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    detail_item = detail_payload["workflow_context"]["ocr_evidence_items"][0]
    assert detail_payload["ticket"]["amount_minor"] == 19145
    assert detail_item["evidence_status"] == "reviewed"
    assert detail_item["amount_ttc"] == 191.45
    assert detail_item["currency"] == "EUR"
    assert detail_item["invoice_number"] == "MANUAL-2026-01"
    assert detail_item["suggested_category_id"] == "telecom_internet"
    assert detail_item["pcg_account"] == "626"
    assert detail_payload["workflow_context"]["ocr_evidence_blocking_codes"] == []
    assert detail_payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"
    with get_engine().begin() as connection:
        assert (
            connection.execute(
                select(invoices).where(
                    invoices.c.company_id == "company_demo",
                    invoices.c.source_file_id == "file_invoice_draft_review_fail_1",
                )
            )
            .mappings()
            .one_or_none()
            is None
        )
        assert (
            connection.execute(
                select(ocr_invoice_records).where(
                    ocr_invoice_records.c.company_id == "company_demo",
                    ocr_invoice_records.c.source_file_id == "file_invoice_draft_review_fail_1",
                )
            )
            .mappings()
            .one_or_none()
            is None
        )

    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 2},
    )

    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"
    assert submit_response.json()["ticket"]["amount_minor"] == 19145
    with get_engine().begin() as connection:
        invoice_row = (
            connection.execute(
                select(invoices).where(
                    invoices.c.company_id == "company_demo",
                    invoices.c.source_file_id == "file_invoice_draft_review_fail_1",
                )
            )
            .mappings()
            .one()
        )
        ocr_record_row = (
            connection.execute(
                select(ocr_invoice_records).where(
                    ocr_invoice_records.c.company_id == "company_demo",
                    ocr_invoice_records.c.source_file_id == "file_invoice_draft_review_fail_1",
                )
            )
            .mappings()
            .one()
        )
    confirmed_fields = _json_mapping(ocr_record_row["confirmed_fields_json"])
    assert invoice_row["verification_status"] == "WARN"
    assert invoice_row["confirmation_status"] == "confirmed"
    assert invoice_row["supplier_name"] == "Manual Supplier SAS"
    assert invoice_row["invoice_number"] == "MANUAL-2026-01"
    assert invoice_row["invoice_amount_minor"] == 19145
    assert invoice_row["suggested_category_id"] == "telecom_internet"
    assert invoice_row["suggested_pcg_code"] == "626"
    assert confirmed_fields["supplier_name"] == "Manual Supplier SAS"
    assert confirmed_fields["invoice_number"] == "MANUAL-2026-01"
    assert confirmed_fields["invoice_date"] == "2026-04-24"
    assert confirmed_fields["amount_ttc"] == 191.45
    assert confirmed_fields["currency"] == "EUR"
    assert confirmed_fields["suggested_category_id"] == "telecom_internet"
    assert confirmed_fields["pcg_account"] == "626"
    assert ocr_record_row["override_by"] == "user_employee_1"
    assert ocr_record_row["override_reason"] == "approval_draft_evidence_review_submit"
    assert ocr_record_row["override_at"] is not None

    post_submit_detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )
    assert post_submit_detail_response.status_code == 200
    post_submit_item = post_submit_detail_response.json()["workflow_context"][
        "ocr_evidence_items"
    ][0]
    assert post_submit_item["evidence_status"] == "confirmed"
    assert post_submit_item["amount_ttc"] == 191.45
    assert post_submit_item["invoice_number"] == "MANUAL-2026-01"
    assert post_submit_item["suggested_category_id"] == "telecom_internet"
    assert post_submit_item["pcg_account"] == "626"


def test_submit_approval_draft_does_not_promote_reviewed_evidence_when_submit_fails() -> None:
    """提交审批失败时，Review 字段不得提前晋升为正式发票 confirmed fields。"""

    _seed_failed_ocr_source_file(
        source_file_id="file_invoice_draft_review_fail_stale_1",
        original_filename="review-failed-stale.pdf",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_review_fail_stale_1",
            "approval_intent": "expense",
            "purpose_description": "Review failed stale draft",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    review_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/evidence/file_invoice_draft_review_fail_stale_1/review",
        headers=employee_headers,
        json={
            "ticket_version": 1,
            "reviewed_fields": {
                "amount_ttc": 88.12,
                "currency": "EUR",
                "invoice_date": "2026-04-25",
                "invoice_number": "STALE-REVIEW-1",
                "supplier_name": "Stale Review Supplier",
            },
        },
    )
    assert review_response.status_code == 200

    stale_submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )

    assert stale_submit_response.status_code == 409
    assert stale_submit_response.json()["detail"]["reason_code"] == (
        "approval_ticket_version_conflict"
    )
    with get_engine().begin() as connection:
        assert (
            connection.execute(
                select(invoices).where(
                    invoices.c.company_id == "company_demo",
                    invoices.c.source_file_id == "file_invoice_draft_review_fail_stale_1",
                )
            )
            .mappings()
            .one_or_none()
            is None
        )
        assert (
            connection.execute(
                select(ocr_invoice_records).where(
                    ocr_invoice_records.c.company_id == "company_demo",
                    ocr_invoice_records.c.source_file_id
                    == "file_invoice_draft_review_fail_stale_1",
                )
            )
            .mappings()
            .one_or_none()
            is None
        )


def test_submit_approval_draft_keeps_existing_confirmed_invoice_fields_over_review() -> None:
    """已有 confirmed OCR 字段时，提交审批不得用旧 Review 草稿覆盖正式凭证字段。"""

    _seed_ocr_evidence(
        source_file_id="file_invoice_review_existing_confirmed_1",
        invoice_id="invoice_review_existing_confirmed_1",
        confirmed_fields={
            "supplier_name": "Confirmed Supplier GmbH",
            "invoice_number": "CONFIRMED-2026-01",
            "invoice_date": "2026-04-20",
            "amount_ttc": 321.09,
            "currency": "EUR",
        },
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_review_existing_confirmed_1",
            "approval_intent": "expense",
            "purpose_description": "Confirmed OCR draft",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    review_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/evidence/file_invoice_review_existing_confirmed_1/review",
        headers=employee_headers,
        json={
            "ticket_version": 1,
            "reviewed_fields": {
                "amount_ttc": 111.11,
                "currency": "EUR",
                "invoice_date": "2026-04-21",
                "invoice_number": "STALE-REVIEW-OVERWRITE",
                "supplier_name": "Stale Review Supplier",
            },
        },
    )
    assert review_response.status_code == 200

    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 2},
    )

    assert submit_response.status_code == 200
    with get_engine().begin() as connection:
        invoice_row = (
            connection.execute(
                select(invoices).where(
                    invoices.c.company_id == "company_demo",
                    invoices.c.source_file_id == "file_invoice_review_existing_confirmed_1",
                )
            )
            .mappings()
            .one()
        )
        ocr_record_row = (
            connection.execute(
                select(ocr_invoice_records).where(
                    ocr_invoice_records.c.company_id == "company_demo",
                    ocr_invoice_records.c.source_file_id
                    == "file_invoice_review_existing_confirmed_1",
                )
            )
            .mappings()
            .one()
        )
    confirmed_fields = _json_mapping(ocr_record_row["confirmed_fields_json"])
    assert invoice_row["supplier_name"] == "ACME SAS"
    assert invoice_row["invoice_number"] == "INV-2026-100"
    assert confirmed_fields["supplier_name"] == "Confirmed Supplier GmbH"
    assert confirmed_fields["invoice_number"] == "CONFIRMED-2026-01"
    assert confirmed_fields["amount_ttc"] == 321.09


def test_save_approval_draft_persists_user_edit_without_submitting() -> None:
    """保存草稿应持久化申请人修改金额/说明，但不能创建正式审批副作用。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_save_1",
        invoice_id="invoice_draft_save_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_save_1",
            "approval_intent": "expense",
            "purpose_description": "Original reimbursement",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    save_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/save",
        headers=employee_headers,
        json={
            "amount_minor": 50_000,
            "purpose_description": "Only reimburse the allowed 500 EUR",
            "ticket_version": 1,
        },
    )

    assert save_response.status_code == 200
    saved_payload = save_response.json()
    assert saved_payload["message"] == "approval draft saved"
    assert saved_payload["ticket"]["status"] == "draft"
    assert saved_payload["ticket"]["amount_minor"] == 50_000
    assert saved_payload["ticket"]["ticket_version"] == 2
    assert saved_payload["workflow_context"]["purpose_description"] == (
        "Only reimburse the allowed 500 EUR"
    )
    assert saved_payload["workflow_context"]["draft_amount_manually_saved"] is True
    assert _approval_downstream_jobs(ticket_id) == []
    assert _approval_audit_counts(ticket_id)[0] == 0

    stale_submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )
    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 2},
    )

    assert stale_submit_response.status_code == 409
    assert stale_submit_response.json()["detail"]["reason_code"] == (
        "approval_ticket_version_conflict"
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["amount_minor"] == 50_000
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"


def test_delete_approval_draft_soft_deletes_and_filters_list() -> None:
    """删除草稿只做软删除，列表和详情读取都必须过滤它。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_delete_1",
        invoice_id="invoice_draft_delete_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_delete_1",
            "approval_intent": "expense",
            "purpose_description": "Delete this draft",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    before_all_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=employee_headers,
    )
    before_draft_response = client.get(
        "/api/approvals?scope=draft&page=1&page_size=20",
        headers=employee_headers,
    )
    non_applicant_delete_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/delete",
        headers=finance_headers,
        json={"ticket_version": 1},
    )
    delete_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/delete",
        headers=employee_headers,
        json={"ticket_version": 1},
    )

    assert ticket_id in {item["ticket"]["id"] for item in before_all_response.json()["items"]}
    assert ticket_id in {item["ticket"]["id"] for item in before_draft_response.json()["items"]}
    assert non_applicant_delete_response.status_code == 403
    assert non_applicant_delete_response.json()["detail"] == (
        "only applicant can delete approval draft"
    )
    assert delete_response.status_code == 200
    deleted_payload = delete_response.json()
    assert deleted_payload["message"] == "approval draft deleted"
    assert deleted_payload["ticket"]["status"] == "draft_deleted"
    with get_engine().begin() as connection:
        action_rows = list(
            connection.execute(
                select(approval_action_logs.c.action).where(
                    approval_action_logs.c.ticket_id == ticket_id
                )
            )
            .mappings()
            .all()
        )
    assert {row["action"] for row in action_rows} == {"approval.draft_delete"}

    after_all_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=employee_headers,
    )
    after_draft_response = client.get(
        "/api/approvals?scope=draft&page=1&page_size=20",
        headers=employee_headers,
    )
    detail_response = client.get(f"/api/approvals/{ticket_id}", headers=employee_headers)
    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )

    assert ticket_id not in {item["ticket"]["id"] for item in after_all_response.json()["items"]}
    assert after_draft_response.json()["items"] == []
    assert detail_response.status_code == 404
    assert submit_response.status_code == 409
    assert submit_response.json()["detail"] == "approval draft is no longer editable"


def test_payment_intent_failed_ocr_creates_idempotent_service_purchase_review_draft() -> None:
    """支付/付款意图的 OCR FAIL 只进入 Review 风险，不再作为提交硬阻断。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_payment_fail_1",
        invoice_id="invoice_payment_fail_1",
        verification_status="FAIL",
        confirmation_status="pending_upload",
        confirmed_fields={},
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    request_payload = {
        "source_file_id": "file_invoice_payment_fail_1",
        "approval_intent": "external_service_purchase",
        "purpose_description": "申请支付供应商发票",
    }

    first_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json=request_payload,
    )
    second_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json=request_payload,
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    first_payload = first_response.json()
    second_payload = second_response.json()
    ticket_id = first_payload["ticket"]["id"]
    assert ticket_id == second_payload["ticket"]["id"]
    assert first_payload["ticket"]["status"] == "draft"
    assert first_payload["ticket"]["ticket_type"] == "external_service_purchase"
    assert first_payload["ticket"]["amount_minor"] == 0
    evidence_item = first_payload["workflow_context"]["ocr_evidence_items"][0]
    assert evidence_item["evidence_status"] == "failed"
    assert evidence_item["blocking_codes"] == []
    assert evidence_item["warning_codes"] == ["ocr_evidence_failed"]
    assert "ocr_evidence" not in first_payload["workflow_context"]["draft_missing_fields"]
    assert "counterparty_name" in first_payload["workflow_context"]["draft_missing_fields"]
    assert first_payload["workflow_context"]["ocr_evidence_consumer_readiness"] == "ready"

    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == "company_demo",
                    approval_tickets.c.source_doc_id == "file_invoice_payment_fail_1",
                    approval_tickets.c.ticket_type == "external_service_purchase",
                )
            )
            .mappings()
            .all()
        )
    assert len(rows) == 1

    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"amount_minor": 14567, "ticket_version": 1},
    )

    assert submit_response.status_code == 422
    assert submit_response.json()["detail"]["reason_code"] == "approval_draft_missing_fields"
    assert submit_response.json()["detail"]["missing_fields"] == ["counterparty_name"]
    assert _approval_downstream_jobs(ticket_id) == []


def test_submit_approval_draft_enters_workflow_and_guards_actor_and_version() -> None:
    """提交 draft 时必须校验申请人、ticket_version 与 confirmed evidence。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_submit_1", invoice_id="invoice_draft_submit_1"
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_submit_1",
            "approval_intent": "expense",
            "purpose_description": "Taxi reimbursement",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]

    non_applicant_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=finance_headers,
        json={"ticket_version": 1},
    )
    stale_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 0},
    )
    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"amount_minor": 14567, "ticket_version": 1},
    )

    assert non_applicant_response.status_code == 403
    assert non_applicant_response.json()["detail"] == "only applicant can submit approval draft"
    assert stale_response.status_code == 409
    assert stale_response.json()["detail"]["reason_code"] == "approval_ticket_version_conflict"
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["id"] == ticket_id
    assert submit_response.json()["ticket"]["amount_minor"] == 14567
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"
    # OCR 草稿发起的是员工报销链路，首个处理状态和节点都必须落到部门负责人。
    assert submit_response.json()["ticket"]["current_node"] == "department_review"
    with get_engine().begin() as connection:
        persisted_ticket = (
            connection.execute(
                select(approval_tickets).where(approval_tickets.c.id == ticket_id)
            )
            .mappings()
            .one()
        )
        action_rows = (
            connection.execute(
                select(
                    approval_action_logs.c.action,
                    approval_action_logs.c.approver_id,
                    approval_action_logs.c.node_code,
                ).where(approval_action_logs.c.ticket_id == ticket_id)
            )
            .mappings()
            .all()
        )
    assert persisted_ticket["status"] == "pending_department_head"
    assert persisted_ticket["current_node"] == "department_review"
    assert persisted_ticket["amount_minor"] == 14567
    assert any(
        row["action"] == "expense.submit" and row["approver_id"] == "user_employee_1"
        for row in action_rows
    )
    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )
    submitted_list_response = client.get(
        "/api/approvals?scope=submitted_by_me&page=1&page_size=20",
        headers=employee_headers,
    )
    department_list_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=department_head_headers,
    )
    finance_list_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=finance_headers,
    )
    owner_list_response = client.get(
        "/api/approvals?scope=all&page=1&page_size=20",
        headers=owner_headers,
    )
    future_finance_detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=finance_headers,
    )
    future_owner_detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=owner_headers,
    )
    assert detail_response.status_code == 200
    # AI 编辑注释：发起页的报销事由必须在正式提交后的最新 workflow context
    # 里继续可读；详情页和审批页都以该快照为真相源，不能只在草稿响应中存在。
    assert detail_response.json()["workflow_context"]["purpose_description"] == (
        "Taxi reimbursement"
    )
    assert submitted_list_response.status_code == 200
    assert department_list_response.status_code == 200
    assert finance_list_response.status_code == 200
    assert owner_list_response.status_code == 200
    submitted_item = next(
        item
        for item in submitted_list_response.json()["items"]
        if item["ticket"]["id"] == ticket_id
    )
    assert submitted_item["purpose"] == "Taxi reimbursement"
    # 当前只到 department_review，后续 finance/owner 节点还不能在列表或详情提前看到。
    assert ticket_id in {item["ticket"]["id"] for item in department_list_response.json()["items"]}
    assert ticket_id not in {item["ticket"]["id"] for item in finance_list_response.json()["items"]}
    assert ticket_id not in {item["ticket"]["id"] for item in owner_list_response.json()["items"]}
    assert future_finance_detail_response.status_code == 403
    assert future_owner_detail_response.status_code == 403
    assert _approval_downstream_jobs(ticket_id) == []


def test_approved_ocr_approval_creates_prd09_intake_once() -> None:
    """只有 approved 的 OCR 证据审批单才能按 approval_ticket_id 入 PRD09。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_draft_approved_bridge_1",
        invoice_id="invoice_draft_approved_bridge_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}

    draft_response = client.post(
        "/api/approvals/drafts/from-ocr",
        headers=employee_headers,
        json={
            "source_file_id": "file_invoice_draft_approved_bridge_1",
            "approval_intent": "external_service_purchase",
            "purpose_description": "Cloud hosting service",
        },
    )
    assert draft_response.status_code == 200
    ticket_id = draft_response.json()["ticket"]["id"]
    assert _approval_downstream_jobs(ticket_id) == []

    submit_response = client.post(
        f"/api/approvals/drafts/{ticket_id}/submit",
        headers=employee_headers,
        json={"ticket_version": 1},
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_finance"
    assert _approval_downstream_jobs(ticket_id) == []

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=finance_headers,
        json={"comment": "发票已确认，审批通过", "ticket_version": 1},
    )
    assert approve_response.status_code == 200
    assert approve_response.json()["ticket"]["status"] == "pending_owner"
    assert _approval_downstream_jobs(ticket_id) == []

    owner_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=owner_headers,
        json={"comment": "首次收款方复核通过", "ticket_version": 1},
    )
    assert owner_approve_response.status_code == 200
    assert owner_approve_response.json()["ticket"]["status"] == "closed"
    downstream = _approval_downstream_jobs(ticket_id)
    assert len(downstream) == 1
    assert downstream[0]["job_type"] == "reconciliation"
    assert downstream[0]["business_ref_id"] == ticket_id
    assert downstream[0]["dedupe_key"] == f"reconciliation:v1:a:{len(ticket_id)}:{ticket_id}:active"

    from keeya_api.infra.prd09_intake_store import create_approved_approval_prd09_intake

    with get_engine().begin() as connection:
        reentered = create_approved_approval_prd09_intake(
            connection,
            company_id="company_demo",
            ticket_id=ticket_id,
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
        )
    assert reentered.accepted is True
    assert set(reentered.downstream_job_ids) == {str(downstream[0]["id"])}
    assert len(_approval_downstream_jobs(ticket_id)) == 1


def test_approval_submit_exposes_confirmed_ocr_evidence_in_detail() -> None:
    """提交绑定 OCR source_file 后，详情应动态展示 confirmed 发票证据。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_confirmed_1",
        invoice_id="invoice_ocr_1",
        original_filename="invoce Maik Bollig-1.pdf",
        confirmed_fields={
            "amount_ht": 100.0,
            "amount_ttc": 120.5,
            "currency": "EUR",
            "document_type": "facture",
            "due_date": "2026-05-16",
            "invoice_date": "2026-04-16",
            "invoice_number": "INV-2026-100",
            "supplier_name": "ACME SAS",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "tva_amount": 20.5,
            "tva_rate": 21.0,
        },
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_ocr_confirmed_1",
            "source_doc_id": "invoice_ocr_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_invoice_confirmed_1"],
        },
    )

    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"
    detail_response = client.get(
        "/api/approvals/approval_ocr_confirmed_1",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    workflow_context = detail_response.json()["workflow_context"]
    assert workflow_context["ocr_evidence_warnings"] == []
    assert workflow_context["ocr_evidence_items"] == [
        {
            "source_file_id": "file_invoice_confirmed_1",
            "source_name": "invoce Maik Bollig-1.pdf",
            "mime_type": "application/pdf",
            "file_type": "pdf",
            "invoice_id": "invoice_ocr_1",
            "verification_status": "PASS",
            "confirmation_status": "confirmed",
            "evidence_status": "confirmed",
            "amount_ht": 100.0,
            "document_type": "facture",
            "due_date": "2026-05-16",
            "invoice_number": "INV-2026-100",
            "supplier_name": "ACME SAS",
            "supplier_siren": "12345678901234",
            "supplier_tva_no": "FRAB123456789",
            "invoice_date": "2026-04-16",
            "tva_amount": 20.5,
            "tva_rate": 21.0,
            "amount_ttc": 120.5,
            "currency": "EUR",
            "warning_codes": [],
            "blocking_codes": [],
        }
    ]


def test_approval_detail_batches_ocr_evidence_sql(caplog: pytest.LogCaptureFixture) -> None:
    """审批详情页多凭证 evidence 读取必须批量查询，避免 source_file 维度 N+1。"""

    source_file_ids = ["file_approval_detail_batch_1", "file_approval_detail_batch_2"]
    for index, source_file_id in enumerate(source_file_ids, start=1):
        _seed_ocr_evidence(
            source_file_id=source_file_id,
            invoice_id=f"invoice_approval_detail_batch_{index}",
            original_filename=f"approval-detail-{index}.pdf",
        )
    _seed_approval_detail_ticket(
        ticket_id="approval_detail_batch_1",
        source_file_ids=source_file_ids,
    )
    client = TestClient(app)
    caplog.set_level(logging.DEBUG, logger="keeya_api.infra.sql_debug_logging")

    response = client.get(
        "/api/approvals/approval_detail_batch_1",
        headers={
            "X-Keeya-Session-Id": "teams:chat:employee-session",
            "X-Request-Id": "req-approval-detail-batch-1",
        },
    )

    assert response.status_code == 200
    assert [
        item["source_file_id"]
        for item in response.json()["workflow_context"]["ocr_evidence_items"]
    ] == source_file_ids
    sql_debug_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "keeya_api.infra.sql_debug_logging"
        and "path=/api/approvals/approval_detail_batch_1" in record.getMessage()
    ]
    # AI 编辑注释：这三个断言守护真实慢点：同一个审批详情请求中，
    # evidence 证据集合应按当前 ticket 一次批量读取，而不是每个 source_file
    # 单独查 source_files / invoices / ocr_invoice_records。
    assert _count_sql_debug_messages(sql_debug_messages, "FROM source_files") == 1
    assert _count_sql_debug_messages(sql_debug_messages, "FROM invoices") <= 2
    assert _count_sql_debug_messages(sql_debug_messages, "FROM ocr_invoice_records") == 1


def test_approval_detail_logs_entry_and_exit(caplog: pytest.LogCaptureFixture) -> None:
    """审批详情入口和出口应有克制的 debug 日志，辅助和 SQL request_id 串联分析。"""

    _seed_ocr_evidence(
        source_file_id="file_approval_detail_log_1",
        invoice_id="invoice_approval_detail_log_1",
        original_filename="approval-detail-log.pdf",
    )
    _seed_approval_detail_ticket(
        ticket_id="approval_detail_log_1",
        source_file_ids=["file_approval_detail_log_1"],
    )
    client = TestClient(app)
    caplog.set_level(logging.DEBUG, logger="keeya_api.routers.approvals")

    response = client.get(
        "/api/approvals/approval_detail_log_1",
        headers={
            "X-Keeya-Session-Id": "teams:chat:employee-session",
            "X-Request-Id": "req-approval-detail-log-1",
        },
    )

    assert response.status_code == 200
    events = _read_approval_detail_log_payloads(caplog)
    assert [event["event_type"] for event in events] == [
        "approval.detail.started",
        "approval.detail.finished",
    ]
    assert events[0]["ticket_id"] == "approval_detail_log_1"
    assert events[0]["request_id"] == "req-approval-detail-log-1"
    assert events[0]["path"] == "/api/approvals/approval_detail_log_1"
    assert events[1]["ticket_status"] == "pending_finance"
    assert events[1]["evidence_count"] == 1
    assert events[1]["duration_ms"] >= 0


def test_approval_submit_persists_short_term_memory_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """审批成功提交后，应把 ticket/action 摘要写入当前短期 working set。"""

    memory_root = tmp_path / "runtime-memory"
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(memory_root))
    _seed_ocr_evidence(
        source_file_id="file_invoice_memory_submit_1",
        invoice_id="invoice_memory_submit_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_memory_submit_1",
            "source_doc_id": "invoice_memory_submit_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "missing_fields": ["receipt_missing"],
            "evidence_source_file_ids": ["file_invoice_memory_submit_1"],
        },
    )

    assert response.status_code == 200
    request_context = read_working_set_payload(
        _approval_working_set_path(memory_root, "request-context.md")
    )
    session_memory = read_working_set_payload(
        _approval_working_set_path(memory_root, "session-memory.md")
    )
    recent_turns = read_working_set_payload(
        _approval_working_set_path(memory_root, "recent-turns.md")
    )

    assert request_context["submit_result"] == "accepted"
    assert request_context["ticket_id"] == "approval_memory_submit_1"
    assert request_context["card_action_type"] == "approval.submit"
    assert request_context["latest_ticket_state"] == "pending_supplemental"
    assert request_context["next_required_action"] == "pending_supplemental"
    assert request_context["missing_items"] == ["receipt_missing"]
    assert request_context["file_ids"] == ["file_invoice_memory_submit_1"]
    assert session_memory["latest_approval_action"] == "approval.submit"
    assert session_memory["latest_ticket_state"] == "pending_supplemental"
    assert session_memory["pending_fields"] == ["receipt_missing"]
    assert recent_turns[-1]["actor"] == "team_bot"


def test_approval_submit_rejects_bound_ocr_pending_before_workflow() -> None:
    """绑定未确认 OCR 证据时，提交前应停在确认页，不创建补件审批单。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_pending_1",
        invoice_id="invoice_ocr_pending_1",
        verification_status="WARN",
        confirmation_status="pending_review",
        confirmed_fields=None,
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_ocr_pending_1",
            "source_doc_id": "invoice_ocr_pending_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_invoice_pending_1"],
        },
    )

    _assert_ocr_precheck_rejected(
        submit_response,
        "ocr_evidence_pending_confirmation",
    )


def test_approval_submit_blocks_fail_and_missing_core_ocr_evidence() -> None:
    """FAIL 或 confirmed 但缺核心字段的 OCR 证据都不得进入审批流。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_fail_1",
        invoice_id="invoice_ocr_fail_1",
        verification_status="FAIL",
        confirmation_status="pending_upload",
        confirmed_fields={},
    )
    _seed_ocr_evidence(
        source_file_id="file_invoice_missing_core_1",
        invoice_id="invoice_ocr_missing_core_1",
        verification_status="PASS",
        confirmation_status="confirmed",
        confirmed_fields={
            "invoice_date": "2026-04-16",
            "currency": "EUR",
        },
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    fail_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_ocr_fail_1",
            "source_doc_id": "invoice_ocr_fail_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_invoice_fail_1"],
        },
    )
    missing_core_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_ocr_missing_core_1",
            "source_doc_id": "invoice_ocr_missing_core_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_invoice_missing_core_1"],
        },
    )

    _assert_ocr_precheck_rejected(fail_response, "ocr_evidence_failed")
    _assert_ocr_precheck_rejected(
        missing_core_response,
        "ocr_evidence_missing_core_fields",
    )


def test_approval_submit_marks_failed_ocr_job_without_invoice_as_failed_evidence() -> None:
    """OCR worker 失败且未生成 invoice 时，审批证据应呈现 failed 而非 missing。"""
    _seed_failed_ocr_source_file(
        source_file_id="file_invoice_failed_no_invoice_1",
        original_filename="失败凭证.pdf",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_failed_no_invoice_1",
            "source_doc_id": "file_invoice_failed_no_invoice_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_invoice_failed_no_invoice_1"],
        },
    )

    _assert_ocr_precheck_rejected(response, "ocr_evidence_failed")
    item = response.json()["detail"]["ocr_evidence_items"][0]
    assert item["evidence_status"] == "failed"
    assert item["verification_status"] == "FAIL"
    assert item["invoice_id"] is None
    assert item["source_name"] == "失败凭证.pdf"
    assert item["file_type"] == "pdf"


def test_approval_submit_requires_audited_ocr_confirmed_record() -> None:
    """仅有 invoices 主表 confirmed 不足以成为审批/对账可消费证据。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_without_ocr_record_1",
        invoice_id="invoice_without_ocr_record_1",
        verification_status="PASS",
        confirmation_status="confirmed",
        write_ocr_record=False,
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_without_ocr_record_1",
            "source_doc_id": "invoice_without_ocr_record_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_invoice_without_ocr_record_1"],
        },
    )

    _assert_ocr_precheck_rejected(response, "ocr_evidence_missing_core_fields")


def test_approval_submit_resolves_source_doc_source_file_and_legacy_warning() -> None:
    """source_doc_id 可解析为 source_file；legacy ref 只产生 warning，不伪造证据。"""
    _seed_ocr_evidence(
        source_file_id="file_source_doc_direct_1",
        invoice_id="invoice_source_doc_direct_1",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    direct_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_source_doc_file_1",
            "source_doc_id": "file_source_doc_direct_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    legacy_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_source_doc_legacy_1",
            "source_doc_id": "legacy_unresolved_doc_ref",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )

    assert direct_response.status_code == 200
    assert direct_response.json()["ticket"]["evidence_source_file_ids"] == [
        "file_source_doc_direct_1"
    ]
    assert (
        _latest_ocr_evidence_precheck("approval_source_doc_file_1")["consumer_readiness"] == "ready"
    )
    assert legacy_response.status_code == 200
    legacy_snapshot = _latest_ocr_evidence_precheck("approval_source_doc_legacy_1")
    assert legacy_snapshot["consumer_readiness"] == "ready"
    assert "source_doc_id_unresolved" in legacy_snapshot["warning_codes"]


def test_approval_submit_blocks_source_doc_collision() -> None:
    """同一 source_doc_id 同时命中不同 invoice/source_file 时不得自动消费。"""
    _seed_ocr_evidence(source_file_id="file_collision_target_1", invoice_id="doc_collision_1")
    _seed_ocr_evidence(source_file_id="doc_collision_1", invoice_id="invoice_for_file_collision_1")
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_source_doc_collision_1",
            "source_doc_id": "doc_collision_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )

    _assert_ocr_precheck_rejected(response, "source_doc_id_collision")


def test_approval_submit_rejects_cross_company_source_doc_id() -> None:
    """source_doc_id 命中其他公司 invoice/source_file 时必须拒绝绑定。"""
    _seed_ocr_evidence(
        source_file_id="file_other_company_source_doc_1",
        invoice_id="invoice_other_company_source_doc_1",
        company_id="company_other",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_cross_company_source_doc_1",
            "source_doc_id": "invoice_other_company_source_doc_1",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "approval evidence belongs to another company"


def test_approval_supplement_merges_evidence_and_stays_pending_when_ocr_unusable() -> None:
    """补件新增不可用 OCR 证据时，应保留补件状态并追溯合并后的证据列表。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_pending_supplement_1",
        invoice_id="invoice_ocr_pending_supplement_1",
        verification_status="WARN",
        confirmation_status="pending_review",
        confirmed_fields=None,
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_ocr_supplement_1",
            "source_doc_id": "legacy_receipt_ref",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "FAIL",
            "missing_fields": ["receipt_image"],
        },
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_supplemental"

    supplement_response = client.post(
        "/api/approvals/approval_ocr_supplement_1/supplement",
        headers=employee_headers,
        json={
            "supplement_items": ["receipt_image"],
            "evidence_source_file_ids": ["file_invoice_pending_supplement_1"],
        },
    )

    assert supplement_response.status_code == 200
    payload = supplement_response.json()
    assert payload["ticket"]["status"] == "pending_supplemental"
    assert payload["ticket"]["evidence_source_file_ids"] == ["file_invoice_pending_supplement_1"]
    snapshot = _latest_ocr_evidence_precheck("approval_ocr_supplement_1")
    assert snapshot["action"] == "supplement"
    assert snapshot["consumer_readiness"] == "blocked"


def test_approval_supplement_rechecks_existing_unusable_evidence_without_new_ids() -> None:
    """补件未重复上传 evidence id 时，也不能绕过当前已绑定 OCR 证据门禁。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_existing_pending_1",
        invoice_id="invoice_existing_pending_1",
        verification_status="WARN",
        confirmation_status="pending_review",
        confirmed_fields=None,
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_existing_ocr_blocked_1",
            "source_doc_id": "legacy_receipt_ref",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "FAIL",
            "missing_fields": ["receipt_image"],
        },
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_supplemental"

    first_supplement_response = client.post(
        "/api/approvals/approval_existing_ocr_blocked_1/supplement",
        headers=employee_headers,
        json={
            "supplement_items": ["receipt_image"],
            "evidence_source_file_ids": ["file_invoice_existing_pending_1"],
        },
    )
    assert first_supplement_response.status_code == 200
    assert (
        first_supplement_response.json()["ticket"]["evidence_source_file_ids"]
        == ["file_invoice_existing_pending_1"]
    )

    supplement_response = client.post(
        "/api/approvals/approval_existing_ocr_blocked_1/supplement",
        headers=employee_headers,
        json={"supplement_items": ["receipt_image"]},
    )

    assert supplement_response.status_code == 200
    payload = supplement_response.json()
    assert payload["ticket"]["status"] == "pending_supplemental"
    assert payload["ticket"]["evidence_source_file_ids"] == ["file_invoice_existing_pending_1"]
    snapshot = _latest_ocr_evidence_precheck("approval_existing_ocr_blocked_1")
    assert snapshot["action"] == "supplement"
    assert snapshot["consumer_readiness"] == "blocked"
    assert "ocr_evidence_pending_confirmation" in snapshot["blocking_codes"]


def test_approval_submit_rejects_cross_company_evidence_source_file() -> None:
    """跨公司 source_file 不能绑定到当前公司的审批单。"""
    _seed_ocr_evidence(
        source_file_id="file_other_company_invoice_1",
        invoice_id="invoice_other_company_1",
        company_id="company_other",
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_cross_company_1",
            "source_doc_id": "invoice_demo_cross_company",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "PASS",
            "evidence_source_file_ids": ["file_other_company_invoice_1"],
        },
    )

    assert submit_response.status_code == 403
    assert submit_response.json()["detail"] == "approval evidence belongs to another company"


def test_ocr_confirmation_updates_detail_evidence_without_advancing_approval_status() -> None:
    """OCR 结果变为 confirmed 后，详情证据更新，但审批状态不被 OCR 自动推进。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_late_confirm_1",
        invoice_id="invoice_late_confirm_1",
        verification_status="WARN",
        confirmation_status="pending_review",
        confirmed_fields=None,
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_late_confirm_1",
            "source_doc_id": "legacy_receipt_ref",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "FAIL",
            "missing_fields": ["receipt_image"],
        },
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_supplemental"
    supplement_response = client.post(
        "/api/approvals/approval_late_confirm_1/supplement",
        headers=employee_headers,
        json={
            "supplement_items": ["receipt_image"],
            "evidence_source_file_ids": ["file_invoice_late_confirm_1"],
        },
    )
    assert supplement_response.status_code == 200
    assert supplement_response.json()["ticket"]["status"] == "pending_supplemental"

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            invoices.update()
            .where(invoices.c.id == "invoice_late_confirm_1")
            .values(verification_status="WARN", confirmation_status="confirmed", updated_at=now)
        )
        upsert_ocr_invoice_record(
            connection,
            company_id="company_demo",
            invoice_id="invoice_late_confirm_1",
            source_file_id="file_invoice_late_confirm_1",
            job_id="job:file_invoice_late_confirm_1",
            raw_values=None,
            normalized_values=None,
            confirmed_fields={
                "supplier_name": "ACME SAS",
                "invoice_date": "2026-04-16",
                "amount_ttc": 120.5,
                "currency": "EUR",
            },
            override_by="user_finance_1",
            override_reason="late confirmation",
            override_at=now,
            now=now,
        )

    detail_response = client.get(
        "/api/approvals/approval_late_confirm_1",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    payload = detail_response.json()
    assert payload["ticket"]["status"] == "pending_supplemental"
    evidence = payload["workflow_context"]["ocr_evidence_items"][0]
    assert evidence["evidence_status"] == "confirmed"
    assert evidence["verification_status"] == "WARN"
    assert evidence["warning_codes"] == ["ocr_evidence_warn_confirmed"]


def test_repeated_ocr_confirmation_does_not_write_approval_side_effects() -> None:
    """重复 OCR 确认只更新 OCR 真相源，不应新增审批日志或推进审批状态。"""
    _seed_ocr_evidence(
        source_file_id="file_invoice_repeat_confirm_1",
        invoice_id="invoice_repeat_confirm_1",
        verification_status="WARN",
        confirmation_status="pending_review",
        confirmed_fields=None,
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_repeat_confirm_1",
            "source_doc_id": "legacy_receipt_ref",
            "amount_minor": 12050,
            "currency": "EUR",
            "verification_status": "FAIL",
            "missing_fields": ["receipt_image"],
        },
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_supplemental"
    supplement_response = client.post(
        "/api/approvals/approval_repeat_confirm_1/supplement",
        headers=employee_headers,
        json={
            "supplement_items": ["receipt_image"],
            "evidence_source_file_ids": ["file_invoice_repeat_confirm_1"],
        },
    )
    assert supplement_response.status_code == 200
    assert supplement_response.json()["ticket"]["status"] == "pending_supplemental"

    now = datetime.now(UTC)
    confirmed_fields = {
        "supplier_name": "ACME SAS",
        "invoice_date": "2026-04-16",
        "amount_ttc": 120.5,
        "currency": "EUR",
    }
    with get_engine().begin() as connection:
        connection.execute(
            invoices.update()
            .where(invoices.c.id == "invoice_repeat_confirm_1")
            .values(verification_status="WARN", confirmation_status="confirmed", updated_at=now)
        )
        for reason in ("first confirmation", "duplicate confirmation"):
            upsert_ocr_invoice_record(
                connection,
                company_id="company_demo",
                invoice_id="invoice_repeat_confirm_1",
                source_file_id="file_invoice_repeat_confirm_1",
                job_id="job:file_invoice_repeat_confirm_1",
                raw_values=None,
                normalized_values=None,
                confirmed_fields=confirmed_fields,
                override_by="user_finance_1",
                override_reason=reason,
                override_at=now,
                now=now,
            )

    audit_counts = _approval_audit_counts("approval_repeat_confirm_1")
    detail_response = client.get(
        "/api/approvals/approval_repeat_confirm_1",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["ticket"]["status"] == "pending_supplemental"
    assert (
        detail_payload["workflow_context"]["ocr_evidence_items"][0]["evidence_status"]
        == "confirmed"
    )
    assert _approval_audit_counts("approval_repeat_confirm_1") == audit_counts


def test_approval_route_full_flow_submit_approve_owner_close(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """验证完整链路：提交 -> 部门通过 -> 财务通过 -> 老板通过 -> 归档。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}
    caplog.set_level(logging.INFO)

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_1",
            "source_doc_id": "invoice_demo_api_1",
            "amount_minor": 300000,
            "currency": "EUR",
            "source_channel": "team_bot",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    submit_payload = submit_response.json()
    assert submit_payload["ticket"]["status"] == "pending_department_head"
    assert submit_payload["ticket"]["current_node"] == "department_review"
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="submit_expense"),
        expected_role="employee",
        expected_channel="team_bot",
        expected_business_ref_id="approval_expense_api_1",
    )

    ticket_id = submit_payload["ticket"]["id"]
    assert ticket_id == "approval_expense_api_1"

    # 第一次 approve 处理部门节点，通过后进入财务待审。
    caplog.clear()
    dept_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "部门负责人通过", "ticket_version": 1},
    )
    assert dept_approve_response.status_code == 200
    dept_payload = dept_approve_response.json()
    assert dept_payload["ticket"]["status"] == "pending_finance"
    assert dept_payload["ticket"]["current_node"] == "finance_review"
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="approve_request"),
        expected_role="department_head",
        expected_channel="desktop",
        expected_business_ref_id=ticket_id,
    )

    # 第二次 approve 处理财务节点，命中金额升级后进入 pending_owner。
    caplog.clear()
    finance_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=finance_headers,
        json={"comment": "财务通过，触发老板审批", "ticket_version": 1},
    )
    assert finance_approve_response.status_code == 200
    finance_payload = finance_approve_response.json()
    assert finance_payload["ticket"]["status"] == "pending_owner"
    assert finance_payload["ticket"]["current_node"] == "owner_review"
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="approve_request"),
        expected_role="finance",
        expected_channel="desktop",
        expected_business_ref_id=ticket_id,
    )

    caplog.clear()
    owner_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=owner_headers,
        json={"comment": "老板最终通过", "ticket_version": 1},
    )
    assert owner_approve_response.status_code == 200
    owner_payload = owner_approve_response.json()
    assert owner_payload["ticket"]["status"] == "closed"
    channels = {item["channel"] for item in owner_payload["notifications"]}
    assert channels == {"email", "team_bot"}
    assert any(
        "Expense reimbursement approval passed." in item["summary"]
        for item in owner_payload["notifications"]
    )
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="approve_request"),
        expected_role="owner",
        expected_channel="desktop",
        expected_business_ref_id=ticket_id,
    )

    detail_response = client.get(
        f"/api/approvals/{ticket_id}",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["ticket"]["id"] == ticket_id
    assert len(detail_payload["action_logs"]) >= 4
    assert any(item["rule_code"] == "owner_escalation" for item in detail_payload["rule_hits"])


def test_approval_route_external_service_purchase_escalates_by_risk_tag() -> None:
    """外部服务购买提交后，服务端派生的首次收款方风险应触发老板审批。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}

    submit_response = client.post(
        "/api/approvals/external-service/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_purchase_api_1",
            "source_doc_id": "service_purchase_quote_api_1",
            "amount_minor": 90000,
            "currency": "EUR",
            "locale": "fr-FR",
            "source_channel": "team_bot",
            "verification_status": "PASS",
            "counterparty_name": "Cabinet Martin Conseil",
            "payee_account_number": "FR76 3000 6000 0112 3456 7890 189",
            "payee_bank_code": "AGRIFRPP",
            "contract_ref": "CTR-EXT-2026-001",
            "quote_ref": "QT-EXT-2026-001",
            "service_type": "legal_consulting",
            "is_first_payee": False,
            "requires_department_review": False,
        },
    )
    assert submit_response.status_code == 200
    submit_payload = submit_response.json()
    assert submit_payload["ticket"]["ticket_type"] == "external_service_purchase"
    assert submit_payload["ticket"]["status"] == "pending_finance"
    assert submit_payload["ticket"]["current_node"] == "finance_review"
    assert any(item["rule_code"] == "risk_tag:first_payee" for item in submit_payload["rule_hits"])
    ticket_id = submit_payload["ticket"]["id"]

    finance_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=finance_headers,
        json={"comment": "首次收款方，提交老板审批", "ticket_version": 1},
    )
    assert finance_approve_response.status_code == 200
    finance_payload = finance_approve_response.json()
    assert finance_payload["ticket"]["status"] == "pending_owner"
    assert finance_payload["ticket"]["current_node"] == "owner_review"

    owner_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=owner_headers,
        json={"comment": "老板审批通过", "ticket_version": 1},
    )
    assert owner_approve_response.status_code == 200
    owner_payload = owner_approve_response.json()
    channels = {item["channel"] for item in owner_payload["notifications"]}

    assert owner_payload["ticket"]["status"] == "closed"
    assert channels == {"email", "team_bot"}
    assert any(
        "L'achat de service externe est approuvé." in item["summary"]
        for item in owner_payload["notifications"]
    )
    with get_engine().begin() as connection:
        event_row = (
            connection.execute(
                select(accounting_events).where(accounting_events.c.source_id == ticket_id)
            )
            .mappings()
            .one()
        )
        link_row = (
            connection.execute(
                select(approval_posting_links).where(
                    approval_posting_links.c.ticket_id == ticket_id
                )
            )
            .mappings()
            .one()
        )
    assert event_row["event_type"] == "expense_recognition"
    assert event_row["status"] == "drafted"
    assert link_row["posting_status"] == "pending_posting"
    assert event_row["event_id"] in link_row["posting_refs_json"]["recognition_event_ids"]


def test_approval_route_supports_supplement_after_precheck_fail(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """预审失败后，员工补件应把状态恢复到部门负责人待审。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    caplog.set_level(logging.INFO)

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_2",
            "source_doc_id": "invoice_demo_api_2",
            "amount_minor": 98000,
            "currency": "EUR",
            "source_channel": "team_bot",
            "verification_status": "FAIL",
            "missing_fields": ["invoice_number", "receipt_image"],
        },
    )
    assert submit_response.status_code == 200
    submit_payload = submit_response.json()
    assert submit_payload["ticket"]["status"] == "pending_supplemental"
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="submit_expense"),
        expected_role="employee",
        expected_channel="team_bot",
        expected_business_ref_id="approval_expense_api_2",
    )

    caplog.clear()
    supplement_response = client.post(
        "/api/approvals/approval_expense_api_2/supplement",
        headers=employee_headers,
        json={"supplement_items": ["invoice_number", "receipt_image"]},
    )
    assert supplement_response.status_code == 200
    supplement_payload = supplement_response.json()
    assert supplement_payload["ticket"]["status"] == "pending_department_head"
    assert supplement_payload["ticket"]["ticket_version"] == 2
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="supplement_expense"),
        expected_role="employee",
        expected_channel="team_bot",
        expected_business_ref_id="approval_expense_api_2",
    )


def test_approval_route_allows_proactive_supplement_before_finance_approval() -> None:
    """申请人在部门负责人待审阶段主动补充材料后，应保持待审批并递增材料版本。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_proactive_supplement_1",
            "source_doc_id": "invoice_demo_proactive_supplement_1",
            "amount_minor": 52000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["status"] == "pending_department_head"
    assert submit_response.json()["ticket"]["ticket_version"] == 1

    supplement_response = client.post(
        "/api/approvals/approval_expense_proactive_supplement_1/supplement",
        headers=employee_headers,
        json={"supplement_items": ["补充预算用途说明", "补充付款背景"]},
    )
    assert supplement_response.status_code == 200
    supplement_payload = supplement_response.json()
    assert supplement_payload["ticket"]["status"] == "pending_department_head"
    assert supplement_payload["ticket"]["current_node"] == "department_review"
    assert supplement_payload["ticket"]["ticket_version"] == 2

    detail_response = client.get(
        "/api/approvals/approval_expense_proactive_supplement_1",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    assert detail_response.json()["ticket"]["ticket_version"] == 2
    assert detail_response.json()["workflow_context"]["ticket_version"] == 2


def test_approval_route_requires_ticket_version_and_rejects_stale_desktop_decision() -> None:
    """Desktop 审批动作必须携带 ticket_version，且版本过期时返回 409。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_ticket_version_guard_1",
            "source_doc_id": "invoice_demo_ticket_version_guard_1",
            "amount_minor": 68000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    missing_version_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "未携带版本号"},
    )
    assert missing_version_response.status_code == 422
    assert "ticket_version is required" in str(missing_version_response.json()["detail"])

    stale_version_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "使用过期版本号", "ticket_version": 2},
    )
    assert stale_version_response.status_code == 409
    assert (
        stale_version_response.json()["detail"]["reason_code"] == "approval_ticket_version_conflict"
    )
    assert stale_version_response.json()["detail"]["current_ticket_version"] == 1
    assert stale_version_response.json()["detail"]["submitted_ticket_version"] == 2


def test_approval_websocket_rejects_connection_when_backend_switch_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """后端开关关闭时，应在恢复 session 前拒绝审批实时事件连接。"""

    monkeypatch.setenv("KEEYA_APPROVAL_EVENTS_ENABLED", "false")
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as error:
        with client.websocket_connect(
            "/api/approvals/events?session_id=web:desktop:finance-session"
        ):
            pass
    assert error.value.code == 4403


def test_approval_websocket_pushes_material_updated_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """申请人补充材料后，审批事件 WebSocket 应推送 material_updated 事件。"""
    monkeypatch.setenv("KEEYA_APPROVAL_EVENTS_ENABLED", "true")
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_ws_material_event_1",
            "source_doc_id": "invoice_demo_ws_material_event_1",
            "amount_minor": 42000,
            "currency": "EUR",
            "verification_status": "PASS",
            "requires_department_review": False,
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    with client.websocket_connect(
        "/api/approvals/events?session_id=web:desktop:finance-session"
    ) as websocket:
        connected = websocket.receive_json()
        assert connected["event_type"] == "approval.events.connected"
        websocket.send_json({"type": "approval.subscribe", "ticket_id": ticket_id})
        subscribed = websocket.receive_json()
        assert subscribed["event_type"] == "approval.events.subscribed"
        assert subscribed["ticket_id"] == ticket_id

        supplement_response = client.post(
            f"/api/approvals/{ticket_id}/supplement",
            headers=employee_headers,
            json={"supplement_items": ["补充行程说明"]},
        )
        assert supplement_response.status_code == 200
        assert supplement_response.json()["ticket"]["ticket_version"] == 2

        material_event = websocket.receive_json()
        assert material_event["event_type"] == "approval.material_updated"
        assert material_event["ticket_id"] == ticket_id
        assert material_event["ticket_version"] == 2
        assert material_event["updated_by"] == "user_employee_1"
        assert "supplemented:" in material_event["change_summary"]


def test_approval_route_reject_action_emits_task_telemetry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_approval_route_reject_action_emits_task_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    caplog.set_level(logging.INFO)

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_reject_1",
            "source_doc_id": "invoice_demo_api_reject_1",
            "amount_minor": 50000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200

    caplog.clear()
    reject_response = client.post(
        "/api/approvals/approval_expense_api_reject_1/reject",
        headers=department_head_headers,
        json={"comment": "资料不完整，驳回", "ticket_version": 1},
    )
    assert reject_response.status_code == 200
    assert reject_response.json()["ticket"]["status"] == "closed"
    assert _approval_downstream_jobs("approval_expense_api_reject_1") == []
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="reject_request"),
        expected_role="department_head",
        expected_channel="desktop",
        expected_business_ref_id="approval_expense_api_reject_1",
    )


def test_approval_route_return_action_emits_task_telemetry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_approval_route_return_action_emits_task_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    caplog.set_level(logging.INFO)

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_return_1",
            "source_doc_id": "invoice_demo_api_return_1",
            "amount_minor": 50000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200

    caplog.clear()
    return_response = client.post(
        "/api/approvals/approval_expense_api_return_1/return",
        headers=department_head_headers,
        json={
            "comment": "请补充发票原件",
            "missing_fields": ["invoice_original"],
            "ticket_version": 1,
        },
    )
    assert return_response.status_code == 200
    assert return_response.json()["ticket"]["status"] == "pending_supplemental"
    assert _approval_downstream_jobs("approval_expense_api_return_1") == []
    _assert_approval_task_contract(
        _extract_approval_task_events(caplog, tool_name="return_for_supplement"),
        expected_role="department_head",
        expected_channel="desktop",
        expected_business_ref_id="approval_expense_api_return_1",
    )


def test_approval_route_finance_can_return_to_department_review() -> None:
    """财务可退回到已通过的部门负责人节点，且不清空审计动作日志。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_return_department_1",
            "source_doc_id": "invoice_return_department_1",
            "amount_minor": 50000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    assert submit_response.json()["ticket"]["current_node"] == "department_review"

    department_response = client.post(
        "/api/approvals/approval_expense_return_department_1/approve",
        headers=department_head_headers,
        json={"comment": "业务必要性确认", "ticket_version": 1},
    )
    assert department_response.status_code == 200
    assert department_response.json()["ticket"]["current_node"] == "finance_review"

    return_response = client.post(
        "/api/approvals/approval_expense_return_department_1/return",
        headers=finance_headers,
        json={
            "comment": "部门负责人需要重新确认用途",
            "return_target_node": "department_review",
            "ticket_version": 1,
        },
    )
    assert return_response.status_code == 200
    return_payload = return_response.json()
    assert return_payload["ticket"]["status"] == "pending_department_head"
    assert return_payload["ticket"]["current_node"] == "department_review"
    assert return_payload["state_transition"]["to_node"] == "department_review"

    detail_response = client.get(
        "/api/approvals/approval_expense_return_department_1",
        headers=finance_headers,
    )
    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["workflow_context"]["return_target_node"] == "department_review"
    assert [
        (item["node_code"], item["action"])
        for item in detail_payload["action_logs"]
        if item["action"] in {"approval.approve", "approval.return"}
    ] == [
        ("department_review", "approval.approve"),
        ("finance_review", "approval.return"),
    ]


def test_approval_route_applicant_can_resubmit_after_finance_return() -> None:
    """财务退回申请人后，申请人可修改金额和用途并重新提交回财务节点。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_return_applicant_resubmit_1",
            "source_doc_id": "invoice_return_applicant_resubmit_1",
            "amount_minor": 50000,
            "currency": "EUR",
            "purpose_description": "Original client visit",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200

    department_response = client.post(
        "/api/approvals/approval_expense_return_applicant_resubmit_1/approve",
        headers=department_head_headers,
        json={"comment": "业务必要性确认", "ticket_version": 1},
    )
    assert department_response.status_code == 200

    return_response = client.post(
        "/api/approvals/approval_expense_return_applicant_resubmit_1/return",
        headers=finance_headers,
        json={"comment": "请修正金额和用途", "ticket_version": 1},
    )
    assert return_response.status_code == 200
    assert return_response.json()["ticket"]["status"] == "pending_supplemental"

    detail_response = client.get(
        "/api/approvals/approval_expense_return_applicant_resubmit_1",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    assert "approval.close" in detail_response.json()["workflow_context"]["available_actions"]

    supplement_response = client.post(
        "/api/approvals/approval_expense_return_applicant_resubmit_1/supplement",
        headers=employee_headers,
        json={
            "amount_minor": 65000,
            "purpose_description": "Updated client visit and taxi receipt",
            "supplement_items": ["amount_minor", "purpose_description"],
            "ticket_version": 1,
        },
    )
    assert supplement_response.status_code == 200
    supplement_payload = supplement_response.json()
    assert supplement_payload["ticket"]["status"] == "pending_finance"
    assert supplement_payload["ticket"]["current_node"] == "finance_review"
    assert supplement_payload["ticket"]["amount_minor"] == 65000
    assert supplement_payload["ticket"]["ticket_version"] == 2

    refreshed_detail_response = client.get(
        "/api/approvals/approval_expense_return_applicant_resubmit_1",
        headers=finance_headers,
    )
    assert refreshed_detail_response.status_code == 200
    refreshed_detail = refreshed_detail_response.json()
    assert refreshed_detail["workflow_context"]["purpose_description"] == (
        "Updated client visit and taxi receipt"
    )
    assert [
        (item["node_code"], item["action"])
        for item in refreshed_detail["action_logs"]
        if item["action"] in {"approval.return", "expense.supplement"}
    ] == [
        ("finance_review", "approval.return"),
        ("applicant_supplement", "expense.supplement"),
    ]


def test_approval_route_applicant_can_close_after_finance_return() -> None:
    """财务退回申请人后，申请人可关闭并结束该审批流程。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_return_applicant_close_1",
            "source_doc_id": "invoice_return_applicant_close_1",
            "amount_minor": 50000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200

    department_response = client.post(
        "/api/approvals/approval_expense_return_applicant_close_1/approve",
        headers=department_head_headers,
        json={"comment": "业务必要性确认", "ticket_version": 1},
    )
    assert department_response.status_code == 200

    return_response = client.post(
        "/api/approvals/approval_expense_return_applicant_close_1/return",
        headers=finance_headers,
        json={"comment": "申请人决定不再报销", "ticket_version": 1},
    )
    assert return_response.status_code == 200

    close_response = client.post(
        "/api/approvals/approval_expense_return_applicant_close_1/close",
        headers=employee_headers,
        json={"comment": "不再重新提交"},
    )
    assert close_response.status_code == 200
    close_payload = close_response.json()
    assert close_payload["ticket"]["status"] == "closed"
    assert close_payload["ticket"]["current_node"] == "archived"
    assert close_payload["state_transition"]["from_node"] == "applicant_supplement"
    assert close_payload["action_log"]["node_code"] == "applicant_supplement"


def test_approval_route_rejects_owner_return_on_owner_node(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """老板节点调用 return 接口应被拒绝（409）。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}
    caplog.set_level(logging.INFO)

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_3",
            "source_doc_id": "invoice_demo_api_3",
            "amount_minor": 450000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    assert (
        client.post(
            f"/api/approvals/{ticket_id}/approve",
            headers=department_head_headers,
            json={"comment": "部门负责人通过", "ticket_version": 1},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/approvals/{ticket_id}/approve",
            headers=finance_headers,
            json={"comment": "财务通过", "ticket_version": 1},
        ).status_code
        == 200
    )

    caplog.clear()
    owner_return_response = client.post(
        f"/api/approvals/{ticket_id}/return",
        headers=owner_headers,
        json={
            "comment": "老板节点不允许退回补件",
            "missing_fields": ["contract_file"],
            "ticket_version": 1,
        },
    )
    assert owner_return_response.status_code == 409
    assert "department_head or finance node" in owner_return_response.json()["detail"]
    assert _extract_approval_task_events(caplog, tool_name="return_for_supplement") == []


def test_approval_route_blocks_employee_approval_action(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """员工角色调用 approve 接口应返回 403。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    caplog.set_level(logging.INFO)

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_4",
            "source_doc_id": "invoice_demo_api_4",
            "amount_minor": 60000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200

    approve_response = client.post(
        "/api/approvals/approval_expense_api_4/approve",
        headers=employee_headers,
        json={"comment": "员工尝试审批", "ticket_version": 1},
    )
    assert approve_response.status_code == 403
    assert _extract_approval_task_events(caplog, tool_name="approve_request") == []


def test_approval_route_returns_structured_role_denied_detail_for_wrong_node_actor() -> None:
    """角色持有动作但不匹配当前审批节点时，接口应返回结构化角色拒绝信息。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_role_denied_1",
            "source_doc_id": "invoice_demo_api_role_denied_1",
            "amount_minor": 98000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    # 先通过部门节点，让审批单进入 finance_review。
    first_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "部门负责人首次通过", "ticket_version": 1},
    )
    assert first_approve_response.status_code == 200
    assert first_approve_response.json()["ticket"]["current_node"] == "finance_review"

    # 再次由部门负责人操作同一节点，命中“当前节点需要 finance”的角色拒绝。
    second_approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "部门负责人尝试处理财务节点", "ticket_version": 1},
    )
    assert second_approve_response.status_code == 403
    detail = second_approve_response.json()["detail"]
    assert detail["reason_code"] == "approval_context_actor_mismatch"
    assert detail["message"] == "approval context does not allow this actor"
    assert detail["current_role"] == "department_head"
    assert detail["required_role"] == "finance"
    assert detail["required_roles"] == ["finance"]


def test_approval_route_rejects_status_node_mismatch_before_decision() -> None:
    """状态和节点错配时，接口应直接返回 409，而不是继续按角色审批。"""
    client = TestClient(app)
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    ticket_id = "approval_expense_api_status_node_mismatch_1"
    _seed_approval_list_ticket(
        ticket_id=ticket_id,
        status="pending_finance",
        current_node="department_review",
    )

    response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "错配单据不能继续审批", "ticket_version": 1},
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "approval_status_current_node_mismatch"
    assert detail["status"] == "pending_finance"
    assert detail["current_node"] == "department_review"
    assert detail["expected_current_node"] == "finance_review"


def test_approval_detail_rejects_owner_outside_current_node_and_writes_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_approval_detail_rejects_owner_outside_current_node_and_writes_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
    department_head_headers = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
    finance_headers = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
    owner_headers = {"X-Keeya-Session-Id": "web:desktop:owner-session"}

    submit_response = client.post(
        "/api/approvals/expense/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_expense_api_5",
            "source_doc_id": "invoice_demo_api_5",
            "amount_minor": 120000,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )
    assert submit_response.status_code == 200
    ticket_id = submit_response.json()["ticket"]["id"]

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=department_head_headers,
        json={"comment": "department head approved", "ticket_version": 1},
    )
    assert approve_response.status_code == 200

    approve_response = client.post(
        f"/api/approvals/{ticket_id}/approve",
        headers=finance_headers,
        json={"comment": "finance approved", "ticket_version": 1},
    )
    assert approve_response.status_code == 200

    with caplog.at_level(logging.INFO):
        response = client.get(
            f"/api/approvals/{ticket_id}",
            headers=owner_headers,
        )

    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["reason_code"] == "approval_context_actor_mismatch"
    assert detail["message"] == "approval context does not allow this actor"
    assert detail["current_role"] == "owner"
    assert detail["required_roles"] == []
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.approval_node_denied"
    )
    assert deny_event["object_type"] == "approval_ticket"
    assert deny_event["object_id"] == ticket_id
    assert deny_event["reason_code"] == "approval_context_actor_mismatch"
    with get_engine().begin() as connection:
        audit_row = (
            connection.execute(
                select(audit_logs)
                .where(audit_logs.c.action == "auth.approval_node_denied")
                .order_by(audit_logs.c.created_at.desc())
            )
            .mappings()
            .first()
        )

    assert audit_row is not None
    assert audit_row["actor_id"] == "user_owner_1"
    assert audit_row["object_type"] == "approval_ticket"
    assert audit_row["object_id"] == ticket_id


def test_approval_detail_missing_ticket_hits_unresolved_deny_without_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_approval_detail_missing_ticket_hits_unresolved_deny_without_audit
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    client = TestClient(app)

    with caplog.at_level(logging.INFO):
        response = client.get(
            "/api/approvals/missing-ticket",
            headers={"X-Keeya-Session-Id": "web:desktop:finance-session"},
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "authorization target could not be resolved"
    deny_event = next(
        record.args[0]
        for record in caplog.records
        if record.msg == "auth_policy_denied %s"
        and record.args[0]["event_type"] == "auth.object_target_unresolved"
    )
    assert deny_event["object_type"] == "approval_ticket"
    assert deny_event["object_id"] == "missing-ticket"
    assert deny_event["reason_code"] == "object_target_unresolved"

    with get_engine().begin() as connection:
        audit_row = (
            connection.execute(
                select(audit_logs)
                .where(audit_logs.c.action == "auth.object_target_unresolved")
                .order_by(audit_logs.c.created_at.desc())
            )
            .mappings()
            .first()
        )

    assert audit_row is None


def test_approval_submit_customer_collection_contract_serializes_and_roundtrips() -> None:
    """回款审批提交契约应能序列化/反序列化，并与 expense 版本并列存在。"""
    from keeya_contracts.shared import (
        ApprovalSubmitCustomerCollectionRequestContract,
        ApprovalSubmitExpenseRequestContract,
    )

    # expense 版本仍能正常验证
    expense = ApprovalSubmitExpenseRequestContract.model_validate({
        "ticket_id": "ticket_expense_test",
        "source_doc_id": "invoice_1",
        "amount_minor": 100_00,
        "currency": "EUR",
    })
    assert expense.ticket_id == "ticket_expense_test"

    # customer_collection 版本可验证且携带扩展字段
    collection = ApprovalSubmitCustomerCollectionRequestContract.model_validate({
        "ticket_id": "ticket_collection_test",
        "source_doc_id": "receipt_1",
        "amount_minor": 500_00,
        "currency": "EUR",
        "counterparty_name": "Client ABC",
        "receivable_ref": "AR-2026-001",
        "collection_bank_ref": "BNK-20260410-001",
        "matched_invoice_ids": ["inv_001", "inv_002"],
    })
    assert collection.ticket_id == "ticket_collection_test"
    assert collection.source_doc_id == "receipt_1"
    assert collection.counterparty_name == "Client ABC"
    assert collection.receivable_ref == "AR-2026-001"
    assert collection.collection_bank_ref == "BNK-20260410-001"
    assert collection.matched_invoice_ids == ["inv_001", "inv_002"]

    # 扩展字段默认为 None
    minimal_collection = ApprovalSubmitCustomerCollectionRequestContract.model_validate({
        "ticket_id": "ticket_minimal",
        "source_doc_id": "doc_id",
        "amount_minor": 1,
    })
    assert minimal_collection.receivable_ref is None
    assert minimal_collection.collection_bank_ref is None
    assert minimal_collection.matched_invoice_ids is None


def test_approval_collection_submit_route_returns_200() -> None:
    """POST /api/approvals/collection/submit 对合法 payload 应返回 200。

    中文注释：回款审批 ticket_type 固定为 customer_collection；
    验证 verification_status=PASS 时应直接进入 finance_review 节点。
    """
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/collection/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_collection_route_test_1",
            "source_doc_id": "receipt_collection_1",
            "amount_minor": 500_00,
            "currency": "EUR",
            "counterparty_name": "Client ABC",
            "collection_bank_ref": "BNK-20260428-001",
            "verification_status": "PASS",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ticket"]["ticket_type"] == "customer_collection"
    assert payload["ticket"]["status"] in {
        "pending_department_head",
        "pending_finance",
        "pending_supplemental",
        "draft",
        "closed",
        "approved",
    }
    assert payload["result_status"] == "ok"
    assert "ticket" in payload


def test_customer_collection_submit_records_receivable_precheck_risks() -> None:
    """回款审批提交后应留下应收匹配预审风险，供详情页和审批人追溯。"""
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/collection/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_collection_precheck_missing_1",
            "source_doc_id": "missing_collection_receipt_1",
            "amount_minor": 500_00,
            "currency": "EUR",
            "verification_status": "PASS",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    rule_hit = next(
        item
        for item in payload["rule_hits"]
        if item["rule_code"] == "collection_receivable_precheck"
    )
    risk_codes = rule_hit["snapshot_json"]["risk_codes"]
    assert rule_hit["hit_result"] == "hit"
    assert risk_codes == [
        "collection_customer_missing",
        "collection_receivable_reference_missing",
        "collection_evidence_missing",
        "collection_bank_reference_missing",
    ]

    # AI 编辑注释：详情页读取 workflow_context，而不是只看提交响应；
    # 这个断言守住“预审风险可追溯”的验收标准，同时不把风险自动等价成退回补件。
    detail_response = client.get(
        "/api/approvals/approval_collection_precheck_missing_1",
        headers=employee_headers,
    )
    assert detail_response.status_code == 200
    collection_precheck = detail_response.json()["workflow_context"]["collection_precheck"]
    assert collection_precheck["status"] == "warn"
    assert collection_precheck["risk_codes"] == risk_codes


def test_customer_collection_submit_uses_confirmed_evidence_for_receivable_precheck() -> None:
    """回款预审应读取 confirmed OCR evidence，而不是只看提交参数。"""
    _seed_ocr_evidence(
        source_file_id="file_collection_precheck_receipt_1",
        invoice_id="invoice_collection_precheck_other",
        original_filename="collection-receipt.pdf",
        confirmed_fields={
            "bank_reference": "BANK-2026-04-001",
            "currency": "EUR",
            "payment_date": "2026-04-28",
            "received_amount": "499.99",
            "sender_name": "Other Retail",
        },
    )
    client = TestClient(app)
    employee_headers = {"X-Keeya-Session-Id": "teams:chat:employee-session"}

    response = client.post(
        "/api/approvals/collection/submit",
        headers=employee_headers,
        json={
            "ticket_id": "approval_collection_precheck_mismatch_1",
            "source_doc_id": "file_collection_precheck_receipt_1",
            "amount_minor": 500_00,
            "currency": "EUR",
            "counterparty_name": "Acme Retail",
            "receivable_ref": "AR-2026-04",
            "collection_bank_ref": "BANK-2026-04-001",
            "matched_invoice_ids": ["invoice_expected"],
            "verification_status": "PASS",
        },
    )

    assert response.status_code == 200
    rule_hit = next(
        item
        for item in response.json()["rule_hits"]
        if item["rule_code"] == "collection_receivable_precheck"
    )
    snapshot = rule_hit["snapshot_json"]
    assert snapshot["risk_codes"] == [
        "collection_customer_mismatch",
        "collection_receivable_reference_mismatch",
        "collection_amount_difference",
    ]
    assert snapshot["matched_fields"]["evidence_customer_name"] == "Other Retail"
    assert snapshot["matched_fields"]["evidence_bank_reference"] == "BANK-2026-04-001"
    assert snapshot["matched_fields"]["amount_difference_minor"] == 1
