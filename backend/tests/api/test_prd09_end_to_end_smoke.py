from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, select

from keeya_api.application.bank_statement import (
    BankStatementParseRequestContract,
    get_bank_statement_task,
    submit_bank_statement_parse,
)
from keeya_api.application.classification import get_transaction_detail_view
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.classification_task_store import (
    CLASSIFICATION_JOB_TYPE,
    RECONCILIATION_JOB_TYPE,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.ocr_invoice_record_store import ocr_invoice_records
from keeya_api.infra.ocr_task_store import create_ocr_submission
from keeya_api.infra.prd09_intake_store import (
    create_approved_approval_prd09_intake,
    create_confirmed_bank_statement_prd09_intake,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    SourceChannel,
    VerificationStatus,
)
from migrations.schema import (
    approval_tickets,
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    approval_transaction_matches,
    job_check_results,
    job_items,
    jobs,
    metadata,
    pcg_categories,
    preset_keyword_rules,
    reconciliation_allocations,
    source_files,
    transactions,
    users,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"


def _read_bank_fixture(name: str) -> str:
    path = FIXTURE_ROOT / "bank_statement" / name
    if not path.exists():
        path = FIXTURE_ROOT / name
    return path.read_text(encoding="utf-8")


def _bootstrap_smoke_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'prd09_end_to_end_smoke.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    ocr_invoice_records.metadata.create_all(engine, checkfirst=True)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [{"id": "user_finance_1", "email": "finance@example.com"}],
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                industry_type="generic",
            )
        )
        connection.execute(
            pcg_categories.insert(),
            [
                {
                    "pcg_code": "627",
                    "pcg_class": 6,
                    "label_fr": "Services bancaires",
                    "label_en": "Bank services",
                    "display_name_sme": "Bank fees",
                    "display_name_fr": "Frais bancaires",
                    "display_name_en": "Bank fees",
                    "needs_invoice": False,
                    "industry_scope": ["generic"],
                },
                {
                    "pcg_code": "706",
                    "pcg_class": 7,
                    "label_fr": "Prestations de services",
                    "label_en": "Service revenue",
                    "display_name_sme": "Service revenue",
                    "display_name_fr": "Prestations",
                    "display_name_en": "Service revenue",
                    "needs_invoice": False,
                    "industry_scope": ["generic"],
                },
                {
                    "pcg_code": "6257",
                    "pcg_class": 6,
                    "label_fr": "Réceptions",
                    "label_en": "Meals and entertainment",
                    "display_name_sme": "Meals",
                    "display_name_fr": "Restaurant",
                    "display_name_en": "Meals",
                    "needs_invoice": True,
                    "industry_scope": ["generic"],
                },
            ],
        )
        connection.execute(
            preset_keyword_rules.insert(),
            [
                {
                    "rule_id": "smoke_bank_fee",
                    "rule_name": "Bank fee smoke",
                    "keywords": ["bancaire", "cotisation"],
                    "default_pcg_code": "627",
                    "confidence": 0.95,
                    "priority": 100,
                },
                {
                    "rule_id": "smoke_client_transfer",
                    "rule_name": "Client transfer smoke",
                    "keywords": ["client", "virement"],
                    "default_pcg_code": "706",
                    "confidence": 0.95,
                    "priority": 90,
                },
                {
                    "rule_id": "smoke_restaurant",
                    "rule_name": "Restaurant smoke",
                    "keywords": ["restaurant"],
                    "default_pcg_code": "6257",
                    "confidence": 0.95,
                    "priority": 80,
                },
            ],
        )
        connection.execute(
            source_files.insert(),
            [
                {
                    "id": "file_bank_csv_smoke",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_bank_csv_smoke.csv",
                    "mime_type": "text/csv",
                    "file_size": 1024,
                    "checksum": "checksum-bank-csv-smoke",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
                {
                    "id": "file_invoice_png_smoke",
                    "company_id": "company_demo",
                    "storage_key": "uploads/file_invoice_png_smoke.png",
                    "mime_type": "image/png",
                    "file_size": 2048,
                    "checksum": "checksum-invoice-png-smoke",
                    "source_channel": "desktop",
                    "uploader_id": "user_finance_1",
                },
            ],
        )
    engine.dispose()
    return database_url


def _auth_context() -> AuthContext:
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


def _submit_bank_job() -> str:
    request = BankStatementParseRequestContract(
        source_file_id="file_bank_csv_smoke",
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=_read_bank_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )
    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        response = submit_bank_statement_parse(request, auth_context=_auth_context())
    api_dispatch_mock.assert_not_called()
    return response.job_id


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


def _force_verifier_gate_pass(monkeypatch) -> None:
    # 中文注释：本 smoke 验证 PRD09 下游真实消费；同步 verifier provider
    # 的降级/阻断分支由专门 verifier 套件覆盖，避免本任务在无外部 verifier
    # 凭据环境下误判为分类/对账链路断裂。
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    monkeypatch.setattr(
        "keeya_api.infra.ocr_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )


def _downstream_jobs(source_file_id: str) -> list[dict[str, object]]:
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


def _approval_downstream_jobs(ticket_id: str) -> list[dict[str, object]]:
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(jobs)
                .where(
                    jobs.c.business_ref_type == "reconciliation_approval_ticket",
                    jobs.c.business_ref_id == ticket_id,
                    jobs.c.job_type.in_([CLASSIFICATION_JOB_TYPE, RECONCILIATION_JOB_TYPE]),
                )
                .order_by(jobs.c.job_type.asc(), jobs.c.created_at.asc())
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _check_rows(job_id: str) -> list[dict[str, object]]:
    with get_engine().begin() as connection:
        rows = (
            connection.execute(
                select(job_check_results)
                .where(job_check_results.c.job_id == job_id)
                .order_by(job_check_results.c.checked_at.asc(), job_check_results.c.id.asc())
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


def _prd09_job_count_evidence(
    *,
    category: str,
    eligible_sample_count: int,
    downstream_jobs: list[dict[str, object]],
) -> dict[str, dict[str, int]]:
    """
    测试说明：
    测试场景标识：
    _prd09_job_count_evidence
    将 smoke 中单条业务路径真实落库的 downstream job 数转换成 release gate 三类证据片段。
    若失败通常说明银行流水或 approved 审批路径与 PRD09 intake/job 创建之间出现静默断链。
    """
    evidence = {
        "bank_statement": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
        "voucher_without_approved_approval": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
        "voucher_with_approved_approval": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
    }
    evidence[category] = {
        "eligible_sample_count": eligible_sample_count,
        "produced_downstream_job_count": len(downstream_jobs),
    }
    return evidence


def _terminal_distribution_evidence(
    downstream_jobs: list[dict[str, object]],
) -> dict[str, dict[str, int]]:
    """
    测试说明：
    测试场景标识：
    _terminal_distribution_evidence
    将真实 downstream job 状态转换成 release gate 使用的 terminal distribution。
    若失败通常说明 smoke 只证明了 job 创建，没有证明 worker 真实消费并进入终态。
    """
    distribution = {
        "classification": {"succeeded": 0, "failed_recoverable": 0, "failed_terminal": 0},
        "reconciliation": {"succeeded": 0, "failed_recoverable": 0, "failed_terminal": 0},
    }
    for job in downstream_jobs:
        module = (
            "classification" if job["job_type"] == CLASSIFICATION_JOB_TYPE else "reconciliation"
        )
        task_state = str(job["task_state"])
        verification_status = str(job["verification_status"])
        if task_state == "succeeded":
            distribution[module]["succeeded"] += 1
        elif verification_status == "FAIL":
            distribution[module]["failed_terminal"] += 1
        else:
            distribution[module]["failed_recoverable"] += 1
    return distribution


def _seed_invoice_reconciliation_match(invoice_id: str) -> None:
    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert().values(
                id="txn_invoice_match_smoke",
                company_id="company_demo",
                bank_account_id="bank_demo_1",
                source_file_id="file_bank_csv_smoke",
                booked_at=datetime(2026, 3, 19, tzinfo=UTC),
                amount_minor=-12000,
                currency="EUR",
                counterparty_name="阿里云计算有限公司",
                description="VIREMENT ALIYUN FAKE-INV-2026-0001",
                bank_reference="FAKE-INV-2026-0001",
            )
        )
        connection.execute(
            approval_tickets.insert().values(
                id="approval_invoice_match_smoke",
                company_id="company_demo",
                ticket_type="external_service_purchase",
                source_doc_id=invoice_id,
                status="approved",
                current_node=None,
                applicant_id="user_finance_1",
                amount_minor=12000,
                currency="EUR",
                source_channel="desktop",
                counterparty_name="阿里云计算有限公司",
                expected_date=datetime(2026, 3, 19, tzinfo=UTC),
                external_reference="FAKE-INV-2026-0001",
                evidence_source_file_ids=["file_invoice_png_smoke"],
            )
        )


def test_bank_statement_csv_worker_to_prd09_intake_and_downstream_workers_consume(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """银行 CSV smoke 必须真实跑 bank worker、PRD09 intake 与下游 worker。"""

    database_url = _bootstrap_smoke_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _force_verifier_gate_pass(monkeypatch)
    reset_engine_cache()

    job_id = _submit_bank_job()

    from keeya_worker.runtime.bank_statement import process_queued_bank_statement_job

    assert process_queued_bank_statement_job(job_id) is True

    summary = get_bank_statement_task(auth_context=_auth_context(), job_id=job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    with get_engine().begin() as connection:
        transaction_count = connection.execute(
            select(transactions.c.id).where(transactions.c.source_file_id == "file_bank_csv_smoke")
        ).all()
        job_item_states = (
            connection.execute(select(job_items.c.task_state).where(job_items.c.job_id == job_id))
            .scalars()
            .all()
        )
    assert len(transaction_count) == 3
    assert set(job_item_states) == {"succeeded"}

    downstream = _downstream_jobs("file_bank_csv_smoke")
    assert [row["job_type"] for row in downstream] == [
        CLASSIFICATION_JOB_TYPE,
        RECONCILIATION_JOB_TYPE,
    ]
    assert _prd09_job_count_evidence(
        category="bank_statement",
        eligible_sample_count=2,
        downstream_jobs=downstream,
    ) == {
        "bank_statement": {
            "eligible_sample_count": 2,
            "produced_downstream_job_count": 2,
        },
        "voucher_without_approved_approval": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
        "voucher_with_approved_approval": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
    }

    with get_engine().begin() as connection:
        reentered = create_confirmed_bank_statement_prd09_intake(
            connection,
            company_id="company_demo",
            source_file_id="file_bank_csv_smoke",
            job_id=job_id,
        )
    assert reentered.accepted is True
    assert set(reentered.downstream_job_ids) == {str(row["id"]) for row in downstream}
    assert len(_downstream_jobs("file_bank_csv_smoke")) == 2

    from keeya_worker.runtime.classification import process_queued_classification_job

    results = [process_queued_classification_job(str(row["id"])) for row in downstream]

    assert {result["task_state"] for result in results if result is not None} == {"succeeded"}
    assert {row["task_state"] for row in _downstream_jobs("file_bank_csv_smoke")} == {"succeeded"}
    consumed_downstream = _downstream_jobs("file_bank_csv_smoke")
    assert all(_check_rows(str(row["id"])) for row in consumed_downstream)
    assert _terminal_distribution_evidence(consumed_downstream) == {
        "classification": {"succeeded": 1, "failed_recoverable": 0, "failed_terminal": 0},
        "reconciliation": {"succeeded": 1, "failed_recoverable": 0, "failed_terminal": 0},
    }
    with get_engine().begin() as connection:
        classified_rows = connection.execute(select(classifications)).mappings().all()
    assert len(classified_rows) == 3
    detail = get_transaction_detail_view(
        auth_context=_auth_context(),
        transaction_id=str(classified_rows[0]["transaction_id"]),
    )
    assert detail["transaction"]["pcg_code"] is not None


def test_invoice_png_pass_worker_promotes_confirmed_record_then_approved_prd09_consumes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """发票 PNG smoke 必须先形成 confirmed evidence，approved 后再由 PRD09 worker 消费。"""

    database_url = _bootstrap_smoke_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("KEEYA_INVOICE_OCR_PROVIDER", "fake_success")
    _force_verifier_gate_pass(monkeypatch)
    reset_engine_cache()

    submission = create_ocr_submission(
        company_id="company_demo",
        source_file_id="file_invoice_png_smoke",
        source_channel=SourceChannel.DESKTOP,
        initiator_id="user_finance_1",
    )

    from keeya_worker.runtime.ocr import process_queued_ocr_job

    assert process_queued_ocr_job(submission.job_id) is True

    with get_engine().begin() as connection:
        job_row = (
            connection.execute(select(jobs).where(jobs.c.id == submission.job_id)).mappings().one()
        )
        record_row = (
            connection.execute(
                select(ocr_invoice_records).where(
                    ocr_invoice_records.c.source_file_id == "file_invoice_png_smoke"
                )
            )
            .mappings()
            .one()
        )
        confirmed_payload = record_row["confirmed_fields_json"]
        confirmed_fields = (
            dict(confirmed_payload)
            if isinstance(confirmed_payload, Mapping)
            else json.loads(str(confirmed_payload))
        )
        invoice_id = str(record_row["invoice_id"])
        ocr_check_rows = (
            connection.execute(
                select(job_check_results).where(job_check_results.c.job_id == submission.job_id)
            )
            .mappings()
            .all()
        )
    assert job_row["task_state"] == "succeeded"
    assert job_row["verification_status"] == "PASS"
    assert record_row["override_by"] == "system:ocr_runtime"
    assert record_row["override_reason"] == "auto_confirm_after_checker_pass"
    assert confirmed_fields["supplier_name"] == "阿里云计算有限公司"
    assert confirmed_fields["invoice_number"] == "FAKE-INV-2026-0001"
    assert confirmed_fields["currency"] == "EUR"
    assert len(ocr_check_rows) == 1
    assert ocr_check_rows[0]["status"] == "PASS"
    assert _downstream_jobs("file_invoice_png_smoke") == []

    _seed_invoice_reconciliation_match(invoice_id)

    with get_engine().begin() as connection:
        intake = create_approved_approval_prd09_intake(
            connection,
            company_id="company_demo",
            ticket_id="approval_invoice_match_smoke",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
        )
    assert intake.accepted is True

    downstream = _approval_downstream_jobs("approval_invoice_match_smoke")
    assert [row["job_type"] for row in downstream] == [RECONCILIATION_JOB_TYPE]
    assert _prd09_job_count_evidence(
        category="voucher_with_approved_approval",
        eligible_sample_count=1,
        downstream_jobs=downstream,
    ) == {
        "bank_statement": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
        "voucher_without_approved_approval": {
            "eligible_sample_count": 0,
            "produced_downstream_job_count": 0,
        },
        "voucher_with_approved_approval": {
            "eligible_sample_count": 1,
            "produced_downstream_job_count": 1,
        },
    }
    with get_engine().begin() as connection:
        reentered = create_approved_approval_prd09_intake(
            connection,
            company_id="company_demo",
            ticket_id="approval_invoice_match_smoke",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
        )
    assert reentered.accepted is True
    assert set(reentered.downstream_job_ids) == {str(row["id"]) for row in downstream}
    assert len(_approval_downstream_jobs("approval_invoice_match_smoke")) == 1

    from keeya_worker.runtime.classification import process_queued_classification_job

    result = process_queued_classification_job(str(downstream[0]["id"]))

    assert result is not None
    assert result["job_type"] == RECONCILIATION_JOB_TYPE
    assert result["verification_status"] == "PASS"
    consumed_downstream = _approval_downstream_jobs("approval_invoice_match_smoke")
    assert consumed_downstream[0]["task_state"] == "succeeded"
    assert all(_check_rows(str(row["id"])) for row in consumed_downstream)
    assert _terminal_distribution_evidence(consumed_downstream) == {
        "classification": {"succeeded": 0, "failed_recoverable": 0, "failed_terminal": 0},
        "reconciliation": {"succeeded": 1, "failed_recoverable": 0, "failed_terminal": 0},
    }
    with get_engine().begin() as connection:
        reentered_after_terminal = create_approved_approval_prd09_intake(
            connection,
            company_id="company_demo",
            ticket_id="approval_invoice_match_smoke",
            initiator_id="user_finance_1",
            source_channel=SourceChannel.DESKTOP,
        )
        matches = connection.execute(select(approval_transaction_matches)).mappings().all()
        allocations = connection.execute(select(reconciliation_allocations)).mappings().all()
    assert reentered_after_terminal.accepted is True
    assert set(reentered_after_terminal.downstream_job_ids) == {
        str(row["id"]) for row in consumed_downstream
    }
    assert len(_approval_downstream_jobs("approval_invoice_match_smoke")) == 1
    assert matches and matches[0]["transaction_id"] == "txn_invoice_match_smoke"
    assert allocations and allocations[0]["status"] == "confirmed"
