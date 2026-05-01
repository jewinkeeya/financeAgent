"""审批 approved 后进入 PRD09 与 posting 的集成测试夹具。

中文说明：
本文件只为新增 integration 套件准备最小 SQLite 运行时数据。测试会通过现有
API/application service 推进审批状态、调用 PRD09 intake helper，并通过
`/api/posting/prepare` 与 `/api/posting/run` 写正式分录；这里 seed 的仅是公司、
用户、OCR confirmed evidence、交易/分类/清账 allocation 和 posting 模板等前置真相。
风险边界是：不得在夹具中直接插入 `journal_entries` / `journal_lines`，否则会把
posting path 的业务可信验证绕过去。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import create_engine, select, update

from keeya_api.app import app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records, upsert_ocr_invoice_record
from keeya_api.infra.prd09_intake_store import (
    Prd09IntakeResult,
    create_approved_approval_prd09_intake,
)
from keeya_domain import SourceChannel, VerificationStatus
from migrations.schema import (
    approval_action_logs,
    approval_tickets,
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    invoices,
    job_check_results,
    jobs,
    journal_entries,
    journal_lines,
    metadata,
    pcg_categories,
    posting_rule_templates,
    reconciliation_allocations,
    sessions,
    source_files,
    transactions,
    user_company_access,
    users,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures"
COMPANY_ID = "company_demo"
OTHER_COMPANY_ID = "company_other"
EMPLOYEE_HEADERS = {"X-Keeya-Session-Id": "teams:chat:employee-session"}
DEPARTMENT_HEADERS = {"X-Keeya-Session-Id": "web:desktop:department-head-session"}
FINANCE_HEADERS = {"X-Keeya-Session-Id": "web:desktop:finance-session"}
OTHER_FINANCE_HEADERS = {"X-Keeya-Session-Id": "web:desktop:other-finance-session"}


@dataclass(frozen=True)
class ApprovalPostingIntegrationContext:
    """封装测试操作入口，避免两个矩阵文件重复拼 HTTP 与 SQL 细节。"""

    client: TestClient

    def seed_confirmed_invoice(
        self,
        *,
        source_file_id: str,
        invoice_id: str,
        company_id: str = COMPANY_ID,
    ) -> None:
        seed_confirmed_invoice(
            source_file_id=source_file_id,
            invoice_id=invoice_id,
            company_id=company_id,
        )

    def seed_uploaded_invoice_source_file(
        self,
        *,
        source_file_id: str,
        company_id: str = COMPANY_ID,
    ) -> None:
        seed_uploaded_invoice_source_file(source_file_id=source_file_id, company_id=company_id)

    def run_fake_invoice_ocr(self, source_file_id: str) -> str:
        return run_fake_invoice_ocr(source_file_id=source_file_id)

    def create_draft(
        self,
        *,
        source_file_id: str,
        approval_request_instance_id: str | None = None,
    ) -> str:
        payload: dict[str, object] = {
            "source_file_id": source_file_id,
            "approval_intent": "expense",
            "purpose_description": "Approved voucher E2E reimbursement",
        }
        if approval_request_instance_id is not None:
            payload["approval_request_instance_id"] = approval_request_instance_id
        response = self.client.post(
            "/api/approvals/drafts/from-ocr",
            headers=EMPLOYEE_HEADERS,
            json=payload,
        )
        assert response.status_code == 200
        return str(response.json()["ticket"]["id"])

    def submit_draft(self, ticket_id: str, *, ticket_version: int = 1) -> dict[str, Any]:
        response = self.client.post(
            f"/api/approvals/drafts/{ticket_id}/submit",
            headers=EMPLOYEE_HEADERS,
            json={"ticket_version": ticket_version},
        )
        assert response.status_code == 200
        return _json_mapping(response.json())

    def approve_expense_to_final(self, ticket_id: str) -> dict[str, Any]:
        # 中文注释：报销草稿的正式状态推进必须走现有审批 API；
        # 先由部门负责人进入 finance_review，再由财务通过到 approved。
        department_response = self.client.post(
            f"/api/approvals/{ticket_id}/approve",
            headers=DEPARTMENT_HEADERS,
            json={"comment": "department approved e2e voucher", "ticket_version": 1},
        )
        assert department_response.status_code == 200
        assert department_response.json()["ticket"]["status"] == "pending_finance"

        finance_response = self.client.post(
            f"/api/approvals/{ticket_id}/approve",
            headers=FINANCE_HEADERS,
            json={"comment": "finance approved e2e voucher", "ticket_version": 1},
        )
        assert finance_response.status_code == 200
        assert finance_response.json()["ticket"]["status"] == "approved"
        return _json_mapping(finance_response.json())

    def reject_at_department(self, ticket_id: str) -> dict[str, Any]:
        response = self.client.post(
            f"/api/approvals/{ticket_id}/reject",
            headers=DEPARTMENT_HEADERS,
            json={"comment": "rejected by integration test", "ticket_version": 1},
        )
        assert response.status_code == 200
        assert response.json()["ticket"]["status"] == "rejected"
        return _json_mapping(response.json())

    def create_prd09_intake(
        self,
        ticket_id: str,
        *,
        company_id: str = COMPANY_ID,
    ) -> Prd09IntakeResult:
        return create_prd09_intake(ticket_id=ticket_id, company_id=company_id)

    def seed_posting_truth(self, ticket_id: str) -> None:
        seed_posting_truth(ticket_id=ticket_id)

    def prepare_posting(
        self,
        ticket_id: str,
        *,
        headers: dict[str, str] | None = None,
        company_id: str = COMPANY_ID,
    ) -> Response:
        return self.client.post(
            "/api/posting/prepare",
            headers=headers or FINANCE_HEADERS,
            json={"company_id": company_id, "approval_ticket_id": ticket_id},
        )

    def run_posting(
        self,
        ticket_id: str,
        *,
        headers: dict[str, str] | None = None,
        company_id: str = COMPANY_ID,
    ) -> Response:
        return self.client.post(
            "/api/posting/run",
            headers=headers or FINANCE_HEADERS,
            json={"company_id": company_id, "approval_ticket_id": ticket_id},
        )


@pytest.fixture()
def approval_posting_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[ApprovalPostingIntegrationContext]:
    """为每个 integration 用例提供独立 SQLite DB 与鉴权上下文。"""

    database_url = _seed_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_INVOICE_OCR_PROVIDER", "fake_success")
    monkeypatch.setattr(
        "keeya_api.application.approval.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    monkeypatch.setattr(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    reset_engine_cache()
    yield ApprovalPostingIntegrationContext(client=TestClient(app))
    reset_engine_cache()


def _seed_runtime_db(tmp_path: Path) -> str:
    """初始化测试数据库，只包含本矩阵需要的最小主数据和 posting 模板。"""

    database_url = f"sqlite:///{tmp_path / 'approval_prd09_posting_e2e.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    ocr_invoice_records.metadata.create_all(engine, checkfirst=True)
    posting_fixture = _read_posting_fixture()

    with engine.begin() as connection:
        connection.execute(
            companies.insert(),
            [
                {"id": COMPANY_ID, "name": "Demo Company"},
                {"id": OTHER_COMPANY_ID, "name": "Other Company"},
            ],
        )
        connection.execute(
            users.insert(),
            [
                {"id": "user_employee_1", "email": "employee@example.com"},
                {"id": "user_department_head_1", "email": "manager@example.com"},
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_other_finance_1", "email": "other-finance@example.com"},
            ],
        )
        connection.execute(
            user_company_access.insert(),
            [
                {
                    "id": "access_employee",
                    "company_id": COMPANY_ID,
                    "user_id": "user_employee_1",
                    "role": "employee",
                },
                {
                    "id": "access_department",
                    "company_id": COMPANY_ID,
                    "user_id": "user_department_head_1",
                    "role": "department_head",
                },
                {
                    "id": "access_finance",
                    "company_id": COMPANY_ID,
                    "user_id": "user_finance_1",
                    "role": "finance",
                },
                {
                    "id": "access_other_finance",
                    "company_id": OTHER_COMPANY_ID,
                    "user_id": "user_other_finance_1",
                    "role": "finance",
                },
            ],
        )
        connection.execute(
            sessions.insert(),
            [
                {
                    "id": "teams:chat:employee-session",
                    "company_id": COMPANY_ID,
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "team_bot",
                },
                {
                    "id": "web:desktop:department-head-session",
                    "company_id": COMPANY_ID,
                    "actor_id": "user_department_head_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:finance-session",
                    "company_id": COMPANY_ID,
                    "actor_id": "user_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "web:desktop:other-finance-session",
                    "company_id": OTHER_COMPANY_ID,
                    "actor_id": "user_other_finance_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
            ],
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id=COMPANY_ID,
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime="base",
                industry_type="generic",
                functional_currency="EUR",
                fiscal_year_start="2026-01-01",
                is_active=True,
            )
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id=COMPANY_ID,
                display_name="BNP Main",
            )
        )
        connection.execute(
            pcg_categories.insert(),
            [
                _pcg("401", 4, "Fournisseurs", "Suppliers"),
                _pcg("512", 5, "Banque", "Bank"),
                _pcg("626", 6, "Frais postaux et telecommunications", "Telecom and Internet"),
            ],
        )
        connection.execute(
            posting_rule_templates.insert(),
            [
                {
                    **template,
                    "company_id": COMPANY_ID,
                    "active_version": 1,
                    "is_active": True,
                }
                for template in posting_fixture["posting_templates"]
            ],
        )

    engine.dispose()
    return database_url


def seed_confirmed_invoice(
    *,
    source_file_id: str,
    invoice_id: str,
    company_id: str = COMPANY_ID,
) -> None:
    """写入 OCR PASS + confirmed evidence，作为审批草稿前置真相。"""

    fixture = _read_approval_fixture()
    now = datetime.now(UTC)
    invoice_date = datetime.fromisoformat(str(fixture["invoice_date"]))
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id=company_id,
                storage_key=f"uploads/{company_id}/{source_file_id}.pdf",
                original_filename=f"{source_file_id}.pdf",
                mime_type="application/pdf",
                file_size=2048,
                checksum=f"checksum-{company_id}-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_employee_1" if company_id == COMPANY_ID else None,
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            source_files.insert().values(
                id=f"bank_source_{_suffix(source_file_id)}",
                company_id=company_id,
                storage_key=f"uploads/{company_id}/bank_source_{_suffix(source_file_id)}.csv",
                original_filename="bank-statement-e2e.csv",
                mime_type="text/csv",
                file_size=1024,
                checksum=f"checksum-bank-{company_id}-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_finance_1" if company_id == COMPANY_ID else None,
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            invoices.insert().values(
                id=invoice_id,
                company_id=company_id,
                source_file_id=source_file_id,
                verification_status=str(fixture["verification_status"]),
                confirmation_status=str(fixture["confirmation_status"]),
                supplier_name=str(fixture["supplier_name"]),
                invoice_number=str(fixture["invoice_number"]),
                invoice_date=invoice_date,
                invoice_amount_minor=12050,
                currency=str(fixture["currency"]),
                suggested_pcg_code=str(fixture["suggested_pcg_code"]),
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
                "supplier_name": fixture["supplier_name"],
                "invoice_number": fixture["invoice_number"],
                "invoice_date": "2026-04-16",
                "amount_ttc": fixture["amount_ttc"],
                "currency": fixture["currency"],
                "document_type": fixture["document_type"],
            },
            override_by="user_finance_1",
            override_reason="integration fixture confirmed invoice",
            override_at=now,
            now=now,
        )


def seed_uploaded_invoice_source_file(
    *,
    source_file_id: str,
    company_id: str = COMPANY_ID,
) -> None:
    """只写上传文件前置真相，让 happy path 后续通过 fake OCR worker 产出证据。"""

    now = datetime.now(UTC)
    with get_engine().begin() as connection:
        connection.execute(
            source_files.insert().values(
                id=source_file_id,
                company_id=company_id,
                storage_key=f"uploads/{company_id}/{source_file_id}.png",
                original_filename=f"{source_file_id}.png",
                mime_type="image/png",
                file_size=2048,
                checksum=f"checksum-{company_id}-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_employee_1" if company_id == COMPANY_ID else None,
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            source_files.insert().values(
                id=f"bank_source_{_suffix(source_file_id)}",
                company_id=company_id,
                storage_key=f"uploads/{company_id}/bank_source_{_suffix(source_file_id)}.csv",
                original_filename="bank-statement-e2e.csv",
                mime_type="text/csv",
                file_size=1024,
                checksum=f"checksum-bank-{company_id}-{source_file_id}",
                source_channel="desktop",
                uploader_id="user_finance_1" if company_id == COMPANY_ID else None,
                created_at=now,
                updated_at=now,
            )
        )


def run_fake_invoice_ocr(*, source_file_id: str) -> str:
    """通过既有 OCR submission + worker 路径生成 PASS evidence，不直接 seed invoice。"""

    # 中文注释：happy path 必须覆盖 source_file -> ocr_task -> checker PASS。
    # 这里只切到 fake_success provider 与本地 SQLite，仍复用生产 worker runtime
    # 写 `jobs`、`job_check_results`、`invoices` 和 `ocr_invoice_records`，避免把
    # OCR 阶段简化成人工插入 confirmed evidence。
    from keeya_api.infra.ocr_task_store import create_ocr_submission
    from keeya_worker.runtime.ocr import process_queued_ocr_job

    submission = create_ocr_submission(
        company_id=COMPANY_ID,
        source_file_id=source_file_id,
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )
    assert process_queued_ocr_job(submission.job_id) is True
    return submission.job_id


def create_prd09_intake(*, ticket_id: str, company_id: str = COMPANY_ID) -> Prd09IntakeResult:
    """通过现有 PRD09 helper 创建 approved approval intake。"""

    with get_engine().begin() as connection:
        return create_approved_approval_prd09_intake(
            connection,
            company_id=company_id,
            ticket_id=ticket_id,
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
        )


def seed_posting_truth(*, ticket_id: str) -> None:
    """为已 approved 审批单补齐 posting 前置真相，禁止写最终 journal。"""

    fixture = _read_posting_fixture()
    now = datetime.now(UTC)
    suffix = _suffix(ticket_id)
    transaction_id = f"txn_e2e_{suffix}"
    classification_id = f"classification_e2e_{suffix}"
    allocation_id = f"allocation_e2e_{suffix}"
    allocation_group_id = f"allocation_group_e2e_{suffix}"
    transaction = _json_mapping(fixture["transaction"])
    classification = _json_mapping(fixture["classification"])
    allocation = _json_mapping(fixture["allocation"])

    with get_engine().begin() as connection:
        ticket_row = (
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == COMPANY_ID,
                    approval_tickets.c.id == ticket_id,
                )
            )
            .mappings()
            .one()
        )
        amount_minor = abs(int(ticket_row["amount_minor"]))
        connection.execute(
            transactions.insert().values(
                id=transaction_id,
                company_id=COMPANY_ID,
                bank_account_id="bank_demo_1",
                source_file_id=f"bank_source_{_suffix(str(ticket_row['source_doc_id']))}",
                booked_at=datetime.fromisoformat(str(transaction["booked_at"])),
                amount_minor=-amount_minor,
                currency=str(transaction["currency"]),
                counterparty_name=str(transaction["counterparty_name"]),
                description=str(transaction["description"]),
                bank_reference=str(transaction["bank_reference"]),
                reconciliation_status=str(transaction["reconciliation_status"]),
                original_currency=str(transaction["currency"]),
                original_amount_minor=-amount_minor,
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            classifications.insert().values(
                id=classification_id,
                company_id=COMPANY_ID,
                transaction_id=transaction_id,
                invoice_id=None,
                pcg_code=str(classification["pcg_code"]),
                pcg_name_fr=str(classification["pcg_name_fr"]),
                pcg_name_en=str(classification["pcg_name_en"]),
                classification_status=str(classification["classification_status"]),
                reconciliation_status=str(classification["reconciliation_status"]),
                confidence=float(classification["confidence"]),
                source=str(classification["source"]),
                reasoning=str(classification["reasoning"]),
                matched_rule_id=None,
                industry_type="generic",
                created_by="user_finance_1",
                version_no=1,
                status=str(classification["classification_status"]),
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            reconciliation_allocations.insert().values(
                id=allocation_id,
                allocation_group_id=allocation_group_id,
                company_id=COMPANY_ID,
                source_object_type="approval_ticket",
                source_object_id=ticket_id,
                bank_transaction_id=transaction_id,
                allocated_amount_minor=amount_minor,
                currency=str(allocation["currency"]),
                allocation_direction=str(allocation["allocation_direction"]),
                match_mode=str(allocation["match_mode"]),
                match_evidence_json=allocation["match_evidence_json"],
                confidence=float(allocation["confidence"]),
                confirmed_by="user_finance_1",
                confirmed_at=now,
                status=str(allocation["status"]),
                created_at=now,
                updated_at=now,
            )
        )
        connection.execute(
            update(approval_tickets)
            .where(approval_tickets.c.company_id == COMPANY_ID, approval_tickets.c.id == ticket_id)
            .values(
                matched_transaction_id=transaction_id,
                reconciliation_status="Matched",
                external_reference=str(transaction["bank_reference"]),
                updated_at=now,
            )
        )


def downstream_jobs(ticket_id: str) -> list[dict[str, object]]:
    """读取 approval-scoped PRD09 下游任务，用于断言 intake 幂等。"""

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


def journal_counts() -> tuple[int, int]:
    """返回正式 journal 头/行数量，证明测试没有提前 seed 最终分录。"""

    with get_engine().begin() as connection:
        entry_count = len(connection.execute(select(journal_entries.c.id)).mappings().all())
        line_count = len(connection.execute(select(journal_lines.c.id)).mappings().all())
    return entry_count, line_count


def approval_action_count(ticket_id: str) -> int:
    """读取审批动作日志数量，守护 rejected 路径仍保留审计留痕。"""

    with get_engine().begin() as connection:
        return len(
            connection.execute(
                select(approval_action_logs.c.id).where(
                    approval_action_logs.c.ticket_id == ticket_id
                )
            )
            .mappings()
            .all()
        )


def ocr_task_evidence(job_id: str) -> dict[str, object]:
    """读取 OCR job 与 checker 结果，供 happy path 断言 OCR 阶段真实跑过。"""

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == job_id)).mappings().one()
        )
        check_rows = (
            connection.execute(
                select(job_check_results).where(job_check_results.c.job_id == job_id)
            )
            .mappings()
            .all()
        )
    return {
        "task_state": str(job_row["task_state"]),
        "verification_status": str(job_row["verification_status"]),
        "check_statuses": [str(row["status"]) for row in check_rows],
    }


def _read_approval_fixture() -> dict[str, Any]:
    path = FIXTURE_ROOT / "approvals" / "e2e" / "confirmed_invoice_pass.json"
    return _json_mapping(json.loads(path.read_text(encoding="utf-8")))


def _read_posting_fixture() -> dict[str, Any]:
    path = FIXTURE_ROOT / "posting" / "approved_voucher_e2e" / "vendor_payment_prerequisites.json"
    return _json_mapping(json.loads(path.read_text(encoding="utf-8")))


def _pcg(code: str, pcg_class: int, label_fr: str, label_en: str) -> dict[str, object]:
    return {
        "pcg_code": code,
        "pcg_class": pcg_class,
        "label_fr": label_fr,
        "label_en": label_en,
        "display_name_sme": label_en,
        "display_name_fr": label_fr,
        "display_name_en": label_en,
        "needs_invoice": False,
        "industry_scope": ["generic"],
    }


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


def _suffix(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _json_mapping(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {str(key): item_value for key, item_value in value.items()}
    return {str(key): item_value for key, item_value in json.loads(str(value)).items()}
