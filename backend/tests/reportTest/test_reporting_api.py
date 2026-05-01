from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update

from keeya_api.app import create_app
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.infra.export_store import resolve_storage_path
from keeya_domain import VerificationStatus
from migrations.schema import (
    audit_logs,
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    journal_entries,
    journal_lines,
    ledger_account_balances,
    metadata,
    pcg_categories,
    report_artifacts,
    report_files,
    report_snapshots,
    report_versions,
    sessions,
    transactions,
    user_company_access,
    users,
)
from tests.reportTest.test_export_prepare_runtime import (
    _configure_export_store_dir,
    _configure_flat_storage_key,
    _reset_flat_storage_key_cache,
)


def _extract_reporting_events(
    caplog: pytest.LogCaptureFixture,
) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for record in caplog.records:
        if record.msg != "reporting_telemetry %s" or not record.args:
            continue
        if isinstance(record.args, tuple):
            event = record.args[0]
        else:
            event = record.args
        if isinstance(event, dict):
            events.append(event)
    return events


def _auth_headers(
    *,
    role: str = "finance",
    actor_id: str = "user_finance_1",
    company_id: str = "company_demo",
    session_id: str | None = None,
) -> dict[str, str]:
    del role, company_id
    resolved_session_id = session_id
    if resolved_session_id is None:
        resolved_session_id = {
            "user_finance_1": "web:desktop:finance-session",
            "user_employee_1": "web:desktop:employee-session",
            "reviewer@example.com": "share:report:reviewer-session",
        }[actor_id]
    return {
        "X-Keeya-Session-Id": resolved_session_id,
        "X-Keeya-Request-Source": "page_action",
    }


def _seed_reporting_runtime_db(
    tmp_path: Path,
    *,
    enterprise_type: str | None = "petite",
    report_regime: str = "base",
    include_ledger: bool = True,
    include_journal: bool = True,
) -> str:
    database_url = f"sqlite:///{tmp_path / 'reporting_runtime.db'}"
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
                    "id": "access_finance_1",
                    "company_id": "company_demo",
                    "user_id": "user_finance_1",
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
                    "id": "web:desktop:employee-session",
                    "company_id": "company_demo",
                    "actor_id": "user_employee_1",
                    "actor_type": "user",
                    "channel": "desktop",
                },
                {
                    "id": "share:report:reviewer-session",
                    "company_id": "company_demo",
                    "actor_id": "reviewer@example.com",
                    "actor_type": "reviewer",
                    "channel": "share",
                    "share_scope": {
                        "share_link_id": "share-link-1",
                        "scope_code": "report_detail",
                        "permissions": ["task.view_self"],
                        "resource_ids": [],
                    },
                },
            ],
        )
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company_demo",
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime=report_regime,
                industry_type="generic",
                functional_currency="EUR",
                fiscal_year_start="2026-01-01",
                is_active=True,
            )
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
                enterprise_type=enterprise_type,
            )
        )
        connection.execute(
            pcg_categories.insert(),
            [
                {
                    "pcg_code": "706",
                    "pcg_class": 7,
                    "label_fr": "Prestations de services",
                    "display_name_sme": "Service revenue",
                    "display_name_fr": "Prestations de services",
                    "chart_version": "2026.01",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "needs_invoice": False,
                },
                {
                    "pcg_code": "606",
                    "pcg_class": 6,
                    "label_fr": "Achats non stockes",
                    "display_name_sme": "Operating expenses",
                    "display_name_fr": "Achats non stockes",
                    "chart_version": "2026.01",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "needs_invoice": False,
                },
                {
                    "pcg_code": "512",
                    "pcg_class": 5,
                    "label_fr": "Banque",
                    "display_name_sme": "Bank",
                    "display_name_fr": "Banque",
                    "chart_version": "2026.01",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "needs_invoice": False,
                },
                {
                    "pcg_code": "401",
                    "pcg_class": 4,
                    "label_fr": "Fournisseurs",
                    "display_name_sme": "Suppliers",
                    "display_name_fr": "Fournisseurs",
                    "chart_version": "2026.01",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "needs_invoice": False,
                },
                {
                    "pcg_code": "101",
                    "pcg_class": 1,
                    "label_fr": "Capital",
                    "display_name_sme": "Capital",
                    "display_name_fr": "Capital",
                    "chart_version": "2026.01",
                    "industry_scope": ["generic"],
                    "allow_manual_classification": True,
                    "needs_invoice": False,
                },
            ],
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_revenue_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 1, 15, tzinfo=UTC),
                    "amount_minor": 150_000,
                    "currency": "EUR",
                    "counterparty_name": "Client Alpha",
                    "description": "Consulting invoice paid",
                    "bank_reference": "REV-001",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": 150_000,
                },
                {
                    "id": "txn_expense_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2026, 1, 18, tzinfo=UTC),
                    "amount_minor": -45_000,
                    "currency": "EUR",
                    "counterparty_name": "Orange Business",
                    "description": "Vendor invoice paid",
                    "bank_reference": "EXP-001",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -45_000,
                },
            ],
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification_revenue_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_revenue_1",
                    "invoice_id": None,
                    "pcg_code": "706",
                    "pcg_name_fr": "Prestations de services",
                    "pcg_name_en": "Service revenue",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic revenue rule",
                    "matched_rule_id": "rule_revenue",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification_expense_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_expense_1",
                    "invoice_id": None,
                    "pcg_code": "606",
                    "pcg_name_fr": "Achats non stockes",
                    "pcg_name_en": "Operating expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic expense rule",
                    "matched_rule_id": "rule_expense",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
            ],
        )

        if include_journal:
            connection.execute(
                journal_entries.insert(),
                [
                    {
                        "id": "je_revenue_1",
                        "company_id": "company_demo",
                        "source_event_id": "evt_revenue_1",
                        "entry_no": "JE-2026-001",
                        "entry_date": datetime(2026, 1, 15, tzinfo=UTC),
                        "entry_type": "recognition",
                        "status": "posted",
                        "currency": "EUR",
                        "description": "Revenue recognition",
                        "total_debit_minor": 150_000,
                        "total_credit_minor": 150_000,
                        "is_balanced": True,
                        "posted_at": datetime(2026, 1, 15, tzinfo=UTC),
                    },
                    {
                        "id": "je_expense_1",
                        "company_id": "company_demo",
                        "source_event_id": "evt_expense_1",
                        "entry_no": "JE-2026-002",
                        "entry_date": datetime(2026, 1, 18, tzinfo=UTC),
                        "entry_type": "recognition",
                        "status": "posted",
                        "currency": "EUR",
                        "description": "Expense recognition",
                        "total_debit_minor": 45_000,
                        "total_credit_minor": 45_000,
                        "is_balanced": True,
                        "posted_at": datetime(2026, 1, 18, tzinfo=UTC),
                    },
                ],
            )
            connection.execute(
                journal_lines.insert(),
                [
                    {
                        "id": "jl_revenue_bank",
                        "entry_id": "je_revenue_1",
                        "line_no": 1,
                        "pcg_code": "512",
                        "debit_amount_minor": 150_000,
                        "credit_amount_minor": 0,
                        "description": "Cash in",
                    },
                    {
                        "id": "jl_revenue_sales",
                        "entry_id": "je_revenue_1",
                        "line_no": 2,
                        "pcg_code": "706",
                        "debit_amount_minor": 0,
                        "credit_amount_minor": 150_000,
                        "description": "Revenue",
                    },
                    {
                        "id": "jl_expense_cost",
                        "entry_id": "je_expense_1",
                        "line_no": 1,
                        "pcg_code": "606",
                        "debit_amount_minor": 45_000,
                        "credit_amount_minor": 0,
                        "description": "Expense",
                    },
                    {
                        "id": "jl_expense_bank",
                        "entry_id": "je_expense_1",
                        "line_no": 2,
                        "pcg_code": "512",
                        "debit_amount_minor": 0,
                        "credit_amount_minor": 45_000,
                        "description": "Cash out",
                    },
                ],
            )

        if include_ledger:
            connection.execute(
                ledger_account_balances.insert(),
                [
                    {
                        "id": "ledger_706_2026-01",
                        "company_id": "company_demo",
                        "fiscal_year": 2026,
                        "period_key": "2026-01",
                        "pcg_code": "706",
                        "opening_debit_minor": 0,
                        "opening_credit_minor": 0,
                        "period_debit_minor": 0,
                        "period_credit_minor": 150_000,
                        "closing_debit_minor": 0,
                        "closing_credit_minor": 150_000,
                    },
                    {
                        "id": "ledger_606_2026-01",
                        "company_id": "company_demo",
                        "fiscal_year": 2026,
                        "period_key": "2026-01",
                        "pcg_code": "606",
                        "opening_debit_minor": 0,
                        "opening_credit_minor": 0,
                        "period_debit_minor": 45_000,
                        "period_credit_minor": 0,
                        "closing_debit_minor": 45_000,
                        "closing_credit_minor": 0,
                    },
                    {
                        "id": "ledger_512_2026-01",
                        "company_id": "company_demo",
                        "fiscal_year": 2026,
                        "period_key": "2026-01",
                        "pcg_code": "512",
                        "opening_debit_minor": 0,
                        "opening_credit_minor": 0,
                        "period_debit_minor": 150_000,
                        "period_credit_minor": 45_000,
                        "closing_debit_minor": 105_000,
                        "closing_credit_minor": 0,
                    },
                ],
            )

    return database_url


def _seed_previous_period_classification_rows() -> None:
    """补一组前期交易+分类样本，供 compare_previous 对比测试使用。"""

    with get_engine().begin() as connection:
        connection.execute(
            transactions.insert(),
            [
                {
                    "id": "txn_prev_revenue_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2025, 1, 12, tzinfo=UTC),
                    "amount_minor": 80_000,
                    "currency": "EUR",
                    "counterparty_name": "Client Legacy",
                    "description": "Historical revenue",
                    "bank_reference": "REV-2025-001",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": 80_000,
                },
                {
                    "id": "txn_prev_expense_1",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo_1",
                    "booked_at": datetime(2025, 1, 20, tzinfo=UTC),
                    "amount_minor": -20_000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor Legacy",
                    "description": "Historical expense",
                    "bank_reference": "EXP-2025-001",
                    "reconciliation_status": "Matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -20_000,
                },
            ],
        )
        connection.execute(
            classifications.insert(),
            [
                {
                    "id": "classification_prev_revenue_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_prev_revenue_1",
                    "invoice_id": None,
                    "pcg_code": "706",
                    "pcg_name_fr": "Prestations de services",
                    "pcg_name_en": "Service revenue",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic legacy revenue rule",
                    "matched_rule_id": "rule_prev_revenue",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
                {
                    "id": "classification_prev_expense_1",
                    "company_id": "company_demo",
                    "transaction_id": "txn_prev_expense_1",
                    "invoice_id": None,
                    "pcg_code": "606",
                    "pcg_name_fr": "Achats non stockes",
                    "pcg_name_en": "Operating expenses",
                    "classification_status": "auto_classified",
                    "reconciliation_status": "Matched",
                    "confidence": 0.99,
                    "source": "preset_keyword",
                    "reasoning": "deterministic legacy expense rule",
                    "matched_rule_id": "rule_prev_expense",
                    "industry_type": "generic",
                    "created_by": "user_finance_1",
                    "version_no": 1,
                    "status": "auto_classified",
                },
            ],
        )


@pytest.fixture(autouse=True)
def _runtime_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    reset_engine_cache()
    # 统一复用报表导出测试的“平铺 storage_key”策略，避免在 `reportFiles`
    # 目录生成 `reports/...` 子目录。
    _reset_flat_storage_key_cache()
    _configure_flat_storage_key(monkeypatch)
    monkeypatch.setenv("KEYYA_EXPORT_STORE_DIR", str(tmp_path / "reporting_exports"))
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_pass_decision(),
    )
    yield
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

# 这里定义的是: 多个测试方法可以共用的测试参数
@pytest.mark.parametrize(
    (
        # 报表类型参数：
        # `all`（三表）、`bilan`（资产负债表）、`pnl`（利润表）、`cash_flow`（现金流表）
        "report_type",
        "period_from",
        "period_to",
        # 导出格式参数：`pdf` 或 `xlsx`。
        "export_format",
        "finalize",
        "expected_status",
        # 断言每次生成返回的报表产物数量，避免切换单表场景时断言误判。
        "expected_artifacts_count",
    ),
    [
        pytest.param(
            "all",  # 想只测单表可改为 `bilan` / `pnl` / `cash_flow`
            "2026-01-01",
            "2026-01-31",
            "pdf",  # 想改文件格式可改为 `xlsx`
            True,
            "generated",
            3,
            id="all-finalize-pdf",
        ),
        pytest.param(
            "bilan",  # 资产负债表
            "2026-01-01",
            "2026-01-31",
            "xlsx",  # Excel 导出
            True,
            "generated",
            1,
            id="bilan-finalize-xlsx",
        ),
        pytest.param(
            "pnl",  # 利润表
            "2026-01-10",
            "2026-01-31",
            "pdf",  # PDF 导出
            False,
            "preview_generated",
            1,
            id="pnl-preview-pdf",
        ),
        pytest.param(
            "cash_flow",  # 现金流表
            "2026-01-10",
            "2026-01-31",
            "xlsx",  # Excel 导出
            False,
            "preview_generated",
            1,
            id="cash-flow-preview-xlsx",
        ),
    ],
)
def test_generate_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    report_type: str,
    period_from: str,
    period_to: str,
    export_format: str,
    finalize: bool,
    expected_status: str,
    expected_artifacts_count: int,
) -> None:
    """测试内容/功能：按报表类型/期间/导出格式/预览或定稿参数校验报表生成与导出行为。

    覆盖接口：
    - POST `/api/reports/generate`
    - POST `/api/reports/{artifact_id}/export/prepare`
    - GET `/api/reports/{artifact_id}/export/files/{export_id}`
    - GET `/api/reports`
    - `process_queued_export_prepare_job`

    关键断言：
    - 定稿模式（finalize=True）会落正式 artifact，可执行 export_prepare 并下载实体文件；
    - 预览模式（finalize=False）不落正式 artifact，调用 export_prepare 返回 404；
    - 参数中的 `report_type`、`period_from`、`period_to`、`export_format`
      在响应和后续导出链路中保持一致。
    """
    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    # 统一测试导出目录：无论预览还是定稿，都落到 `backend/tests/reportFiles`，
    # 便于本地人工核对文件，不再依赖 pytest 临时目录。
    _configure_export_store_dir(monkeypatch)
    client = TestClient(create_app())

    # 请求体作为“单一真相源”，后续断言统一从该 payload 取参数，
    # 避免有人只改 json 但忘了同步更新参数化变量导致断言偏差。
    request_payload = {
        # 想固定只生成某一类报表，可直接写死为：`bilan` / `pnl` / `cash_flow` / `all`
        "report_type": report_type,
        # 参数化测试的核心就是验证“请求导出格式如何影响响应与下载链路”，
        # 这里必须使用入参 `export_format`，不能写死为某个常量；
        # 否则像 `bilan-finalize-xlsx`/`cash-flow-preview-xlsx` 这类场景会被错误地降级成 PDF。
        "export_format": export_format,
        "period_from": period_from,
        "period_to": period_to,
        "requested_template": "auto",
        "report_family": "operating",
        "strict_mode": False,
        "finalize": finalize,
    }
    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json=request_payload,
    )
    requested_report_type = str(request_payload["report_type"])
    requested_export_format = str(request_payload["export_format"])
    requested_period_from = str(request_payload["period_from"])
    requested_period_to = str(request_payload["period_to"])
    requested_finalize = bool(request_payload["finalize"])

    assert generate_response.status_code == 200
    payload = generate_response.json()
    assert payload["status"] == expected_status
    # artifacts 表示“本次报表生成返回的产物列表”，每个元素是一份报表产物元数据。
    artifacts = payload["artifacts"]
    assert len(artifacts) == expected_artifacts_count

    if requested_report_type == "all":
        assert {artifact["report_type"] for artifact in artifacts} == {
            "pnl",
            "bilan",
            "cash_flow",
        }
    else:
        assert artifacts[0]["report_type"] == requested_report_type

    for artifact in artifacts:
        assert artifact["period_from"] == requested_period_from
        assert artifact["period_to"] == requested_period_to

    list_response = client.get("/api/reports", headers=_auth_headers())
    assert list_response.status_code == 200

    if not requested_finalize:
        # 预览路径只返回会话内结果，不允许进入正式导出准备链路。
        assert list_response.json()["total"] == 0
        for artifact in artifacts:
            assert artifact["is_finalized"] is False
            assert artifact["version_no"] == 0
            selected_export = next(
                export_file
                for export_file in artifact["exports"]
                if export_file["export_format"] == requested_export_format
            )
            assert selected_export["download_url"] is not None
            assert selected_export["storage_key"] is not None
            assert selected_export["checksum"]
            assert selected_export["size_bytes"] > 0
            preview_file_path = resolve_storage_path(str(selected_export["storage_key"]))
            assert preview_file_path.exists()
            print(
                f"[测试方法: test_generate_report]:\n"
                f"\"预览报表导出文件路径\": {preview_file_path}"
            )
            preview_download_response = client.get(
                str(selected_export["download_url"]),
                headers=_auth_headers(),
            )
            assert preview_download_response.status_code == 200
            if requested_export_format == "pdf":
                assert preview_download_response.headers["content-type"] == "application/pdf"
                assert preview_download_response.content.startswith(b"%PDF-")
            else:
                assert preview_download_response.headers["content-type"] == (
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                )
                assert preview_download_response.content.startswith(b"PK")

        preview_artifact_id = str(artifacts[0]["id"])
        preview_prepare_response = client.post(
            f"/api/reports/{preview_artifact_id}/export/prepare",
            headers=_auth_headers(),
            # 导出格式改这里：`pdf` 或 `xlsx`。
            json={"export_format": requested_export_format},
        )
        assert preview_prepare_response.status_code == 404
        assert preview_prepare_response.json()["detail"] == "report_artifact_not_found"
        return

    assert list_response.json()["total"] == expected_artifacts_count
    for artifact in artifacts:
        assert artifact["is_finalized"] is True
        assert artifact["version_no"] >= 1

    target_report_type = "pnl" if requested_report_type == "all" else requested_report_type
    target_artifact = next(
        artifact for artifact in artifacts if artifact["report_type"] == target_report_type
    )
    target_export_placeholder = next(
        export_file
        for export_file in target_artifact["exports"]
        if export_file["export_format"] == requested_export_format
    )
    # 定稿 artifact 初始导出元数据只表示“可准备该格式”，不能把 metadata 接口暴露成下载地址。
    # 真实下载 URL 必须等 export_prepare 产出 export_files 后再返回。
    assert target_export_placeholder["download_url"] is None
    artifact_id = str(target_artifact["id"])
    prepare_response = client.post(
        f"/api/reports/{artifact_id}/export/prepare",
        headers=_auth_headers(),
        # 导出格式改这里：`pdf` 或 `xlsx`。
        json={"export_format": requested_export_format},
    )

    assert prepare_response.status_code == 200
    assert prepare_response.json()["task_state"] == "queued"
    job_id = str(prepare_response.json()["job_id"])
    worker_result = process_queued_export_prepare_job(job_id)
    assert worker_result is not None
    assert worker_result["task_state"] == "succeeded"

    ready_response = client.post(
        f"/api/reports/{artifact_id}/export/prepare",
        headers=_auth_headers(),
        # 导出格式改这里：`pdf` 或 `xlsx`。
        json={"export_format": requested_export_format},
    )
    assert ready_response.status_code == 200
    export_file = ready_response.json()["export_file"]
    assert export_file["export_format"] == requested_export_format
    assert export_file["download_url"].endswith(f"/export/files/{export_file['export_id']}")
    assert export_file["checksum"]
    assert export_file["size_bytes"] > 0

    download_response = client.get(export_file["download_url"], headers=_auth_headers())
    assert download_response.status_code == 200
    if requested_export_format == "pdf":
        assert download_response.headers["content-type"] == "application/pdf"
        assert download_response.content.startswith(b"%PDF-")
        return

    assert download_response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert download_response.content.startswith(b"PK")

def test_generate_report_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Demo 新口径默认走预览模式，必须确保“不落正式库、不进入历史列表”。
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _configure_export_store_dir(monkeypatch)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            # 这个测试要验证“默认导出格式回退到 pdf”，因此刻意不传 `export_format`。
            # 若传入 xlsx，当前实现会按请求值生成预览导出，断言就不再代表默认行为。
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "preview_generated"
    assert len(payload["artifacts"]) == 1
    for artifact in payload["artifacts"]:
        assert artifact["is_finalized"] is False
        assert artifact["version_no"] == 0
        # 默认不传 `export_format` 时应回退到 `pdf`，且只生成一个预览文件。
        assert len(artifact["exports"]) == 1
        export_file = artifact["exports"][0]
        assert export_file["export_format"] == "pdf"
        assert export_file["download_url"] is not None
        assert export_file["storage_key"] is not None
        assert export_file["checksum"]
        assert export_file["size_bytes"] > 0
        assert resolve_storage_path(str(export_file["storage_key"])).exists()
        download_response = client.get(
            str(export_file["download_url"]),
            headers=_auth_headers(),
        )
        assert download_response.status_code == 200
        assert download_response.headers["content-type"] == "application/pdf"
        assert download_response.content.startswith(b"%PDF-")

    list_response = client.get("/api/reports", headers=_auth_headers())
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 0
    for artifact in payload["artifacts"]:
        detail_response = client.get(f"/api/reports/{artifact['id']}", headers=_auth_headers())
        assert detail_response.status_code == 404

def test_generate_report_uses_ledger_source_and_persists_artifact_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_uses_ledger_source_and_persists_artifact_snapshot
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "all",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            # 定稿模式下才会写入 report_artifacts，才能被后续 list/detail/export 读取。
            "finalize": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "generated"
    artifacts = payload["artifacts"]
    assert len(artifacts) == 3
    artifacts_by_type = {artifact["report_type"]: artifact for artifact in artifacts}
    assert set(artifacts_by_type.keys()) == {"pnl", "bilan", "cash_flow"}
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert artifacts_by_type["pnl"]["source_mode"] == "ledger_account_balances"
    assert artifacts_by_type["pnl"]["template_used"] == "abrege"
    assert artifacts_by_type["bilan"]["template_used"] == "abrege"
    assert artifacts_by_type["cash_flow"]["template_used"] == "direct"
    assert "enterprise_profile_conflict" in warning_codes
    for report_type in ("pnl", "bilan", "cash_flow"):
        artifact = artifacts_by_type[report_type]
        assert artifact["is_finalized"] is True
        assert len(artifact["exports"]) == 1
        assert artifact["exports"][0]["file_name"].endswith(".pdf")
        assert list(artifact["snapshot_json"]["reports"].keys()) == [report_type]
    artifact_id = artifacts_by_type["pnl"]["id"]
    original_pnl = artifacts_by_type["pnl"]["snapshot_json"]["reports"]["pnl"]["net_income_minor"]

    with get_engine().begin() as connection:
        # 这组断言锁定 PRD 12.9 的追溯链路：每个 artifact 都要有版本记录，
        # 且每个版本至少要绑定 json + 请求导出格式对应文件入口。
        version_rows = (
            connection.execute(
                select(report_versions).where(
                    report_versions.c.artifact_id.in_(
                        [artifact["id"] for artifact in artifacts]
                    )
                )
            )
            .mappings()
            .all()
        )
        assert len(version_rows) == 3
        version_ids = [str(row["id"]) for row in version_rows]
        snapshot_ids = {str(row["snapshot_id"]) for row in version_rows}
        assert len(snapshot_ids) == 1
        snapshot_id = next(iter(snapshot_ids))
        snapshot_row = (
            connection.execute(
                select(report_snapshots).where(report_snapshots.c.snapshot_id == snapshot_id)
            )
            .mappings()
            .one()
        )
        assert int(snapshot_row["tx_count"]) > 0

        for version_id in version_ids:
            file_types = {
                str(row["file_type"])
                for row in connection.execute(
                    select(report_files).where(report_files.c.version_id == version_id)
                )
                .mappings()
                .all()
            }
            assert file_types == {"pdf", "json"}

    list_response = client.get("/api/reports", headers=_auth_headers())
    assert list_response.status_code == 200
    list_payload = list_response.json()
    assert list_payload["total"] == 3
    assert {
        item["artifact"]["id"] for item in list_payload["items"]
    } == {artifact["id"] for artifact in artifacts}

    # Reports 列表的分类和分页必须由后端查询完成，前端只传按钮选中的分类。
    cash_flow_list_response = client.get(
        "/api/reports",
        headers=_auth_headers(),
        params={"report_type": "cash_flow", "page": 1, "page_size": 15},
    )
    assert cash_flow_list_response.status_code == 200
    cash_flow_list_payload = cash_flow_list_response.json()
    assert cash_flow_list_payload["total"] == 1
    assert [
        item["artifact"]["report_type"] for item in cash_flow_list_payload["items"]
    ] == ["cash_flow"]

    first_page_response = client.get(
        "/api/reports",
        headers=_auth_headers(),
        params={"page": 1, "page_size": 1},
    )
    assert first_page_response.status_code == 200
    first_page_payload = first_page_response.json()
    assert first_page_payload["total"] == 3
    assert len(first_page_payload["items"]) == 1

    invalid_filter_response = client.get(
        "/api/reports",
        headers=_auth_headers(),
        params={"report_type": "unsupported"},
    )
    assert invalid_filter_response.status_code == 422

    with get_engine().begin() as connection:
        connection.execute(
            update(ledger_account_balances)
            .where(ledger_account_balances.c.id == "ledger_706_2026-01")
            .values(closing_credit_minor=300_000, period_credit_minor=300_000)
        )

    detail_response = client.get(f"/api/reports/{artifact_id}", headers=_auth_headers())
    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert (
        detail_payload["artifact"]["snapshot_json"]["reports"]["pnl"]["net_income_minor"]
        == original_pnl
    )

    export_response = client.get(
        f"/api/reports/{artifact_id}/export",
        headers=_auth_headers(),
    )
    assert export_response.status_code == 200
    export_payload = export_response.json()
    assert export_payload["artifact_id"] == artifact_id
    assert len(export_payload["exports"]) == 1
    assert export_payload["exports"][0]["mime_type"] == "application/pdf"

    trace_response = client.get(
        f"/api/reports/{artifact_id}/trace",
        headers=_auth_headers(),
    )
    assert trace_response.status_code == 200
    trace_payload = trace_response.json()
    assert trace_payload["artifact"]["id"] == artifact_id
    assert trace_payload["version"]["artifact_id"] == artifact_id
    assert trace_payload["snapshot"]["snapshot_id"] == trace_payload["version"]["snapshot_id"]
    assert {file["file_type"] for file in trace_payload["files"]} == {"json", "pdf"}
    # 定稿后尚未执行 export_prepare 时，pdf 的 hash/size 仍可能为空。
    assert trace_payload["trace_complete"] is False
    assert "file_materialization:pdf" in trace_payload["missing_parts"]


def test_report_artifact_archive_hides_list_detail_and_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reports 列表 Delete 应归档隐藏，并阻断普通详情/导出入口。"""

    from keeya_worker.runtime.export_prepare import process_queued_export_prepare_job

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _configure_export_store_dir(monkeypatch)
    client = TestClient(create_app())

    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )
    assert generate_response.status_code == 200
    artifact_id = str(generate_response.json()["artifacts"][0]["id"])

    prepare_response = client.post(
        f"/api/reports/{artifact_id}/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    assert prepare_response.status_code == 200
    job_id = str(prepare_response.json()["job_id"])
    worker_result = process_queued_export_prepare_job(job_id)
    assert worker_result is not None
    assert worker_result["task_state"] == "succeeded"

    ready_response = client.post(
        f"/api/reports/{artifact_id}/export/prepare",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    assert ready_response.status_code == 200
    download_url = str(ready_response.json()["export_file"]["download_url"])
    assert client.get(download_url, headers=_auth_headers()).status_code == 200

    delete_response = client.delete(
        f"/api/reports/{artifact_id}",
        headers=_auth_headers(),
    )
    assert delete_response.status_code == 200
    assert delete_response.json() == {
        "artifact_id": artifact_id,
        "status": "archived",
    }

    # 用户侧删除只隐藏普通 Reports 列表项，不物理删除财务快照和版本账本。
    list_response = client.get("/api/reports", headers=_auth_headers())
    assert list_response.status_code == 200
    assert list_response.json()["total"] == 0
    assert (
        client.get(f"/api/reports/{artifact_id}", headers=_auth_headers()).status_code
        == 404
    )
    assert (
        client.get(f"/api/reports/{artifact_id}/export", headers=_auth_headers()).status_code
        == 404
    )
    archived_download_response = client.get(download_url, headers=_auth_headers())
    assert archived_download_response.status_code == 410
    assert archived_download_response.json()["detail"] == "report_artifact_archived"

    with get_engine().begin() as connection:
        version_row = (
            connection.execute(
                select(report_versions).where(report_versions.c.artifact_id == artifact_id)
            )
            .mappings()
            .one()
        )
        artifact_row = (
            connection.execute(
                select(report_artifacts).where(report_artifacts.c.id == artifact_id)
            )
            .mappings()
            .one_or_none()
        )
        audit_row = (
            connection.execute(
                select(audit_logs).where(
                    audit_logs.c.action == "report.archive",
                    audit_logs.c.object_id == artifact_id,
                )
            )
            .mappings()
            .one()
        )
    assert artifact_row is not None
    assert version_row["status"] == "archived"
    assert audit_row["object_type"] == "report_artifact"


def test_report_export_prepare_now_returns_downloadable_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reports 页面同步补齐导出文件后，应立刻拿到可下载 PDF。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _configure_export_store_dir(monkeypatch)
    client = TestClient(create_app())

    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "export_format": "pdf",
            "finalize": True,
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "report_type": "pnl",
            "requested_template": "auto",
            "strict_mode": False,
        },
    )
    assert generate_response.status_code == 200
    artifact_id = str(generate_response.json()["artifacts"][0]["id"])

    prepare_now_response = client.post(
        f"/api/reports/{artifact_id}/export/prepare-now",
        headers=_auth_headers(),
        json={"export_format": "pdf"},
    )
    assert prepare_now_response.status_code == 200
    prepare_now_payload = prepare_now_response.json()
    assert prepare_now_payload["task_state"] == "succeeded"
    export_file = prepare_now_payload["export_file"]
    assert export_file["download_url"].endswith(f"/export/files/{export_file['export_id']}")
    assert export_file["checksum"]
    assert export_file["size_bytes"] > 0

    metadata_response = client.get(
        f"/api/reports/{artifact_id}/export",
        headers=_auth_headers(),
    )
    assert metadata_response.status_code == 200
    assert metadata_response.json()["exports"][0]["download_url"] == export_file["download_url"]

    download_response = client.get(export_file["download_url"], headers=_auth_headers())
    assert download_response.status_code == 200
    assert download_response.headers["content-type"] == "application/pdf"
    assert download_response.content.startswith(b"%PDF-")


def test_generate_report_finalize_preserves_verifier_block_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """report finalize 的 verifier block 必须保留 degraded/provider metadata。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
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

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "all",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "report_verifier_blocked"
    assert detail["degraded"] is True
    assert detail["provider_error_code"] == "verifier_provider_timeout"
    with get_engine().begin() as connection:
        assert connection.execute(select(report_versions)).mappings().all() == []


def test_generate_report_strict_finalize_blocks_warning_before_persist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """strict_mode 定稿遇到 checker WARN 必须 4xx，且不得写入正式版本。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="abrege",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": True,
            "finalize": True,
        },
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "strict_statutory_publish_gate_blocked"
    assert detail["verifier_verdict"] == "WARN"
    assert "statutory_controls_not_enabled" in detail["verifier_reason_codes"]
    with get_engine().begin() as connection:
        assert connection.execute(select(report_artifacts)).mappings().all() == []
        assert connection.execute(select(report_versions)).mappings().all() == []


def test_generate_report_statutory_finalize_blocks_warning_before_persist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """statutory 定稿遇到法定控制层 WARN 必须阻断，不得落库后再提示。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="moyenne",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "bilan",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "statutory",
            "strict_mode": False,
            "finalize": True,
        },
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "strict_statutory_publish_gate_blocked"
    assert detail["verifier_verdict"] == "WARN"
    assert "statutory_controls_not_enabled" in detail["verifier_reason_codes"]
    with get_engine().begin() as connection:
        assert connection.execute(select(report_artifacts)).mappings().all() == []
        assert connection.execute(select(report_versions)).mappings().all() == []


def test_generate_report_finalize_uses_report_finalize_sync_gate_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """定稿路径必须通过 sync_gate.evaluate(entry_point='report_finalize')。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    calls: list[dict[str, object]] = []

    def _capture_gate(**kwargs):
        calls.append(dict(kwargs))
        return _verifier_pass_decision()

    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate",
        _capture_gate,
    )
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )

    assert response.status_code == 200
    assert calls
    assert calls[0]["entry_point"] == "report_finalize"
    assert calls[0]["module_hint"] == "reporting"


def test_report_export_metadata_preserves_verifier_block_detail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """report export exposure gate 失败时不能把导出 metadata 暴露为业务成功。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    generate_response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
            "finalize": True,
        },
    )
    assert generate_response.status_code == 200
    artifact_id = generate_response.json()["artifacts"][0]["id"]
    monkeypatch.setattr(
        "keeya_api.application.reporting.verifier_sync_gate.evaluate_sync_verifier_gate",
        lambda **_kwargs: SyncVerifierGateDecision(
            allow_write=False,
            verification_status=VerificationStatus.FAIL,
            reason_codes=("report_export_verifier_failed",),
            degraded=False,
            provider_error_code=None,
            human_review_required=True,
            evidence={
                "verdict": "FAIL",
                "reason_codes": ["report_export_verifier_failed"],
                "provider_error_code": None,
                "degraded": False,
            },
        ),
    )

    response = client.get(
        f"/api/reports/{artifact_id}/export",
        headers=_auth_headers(),
    )

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["reason_code"] == "report_export_verifier_blocked"
    assert detail["verifier_verdict"] == "FAIL"


def test_generate_report_reversed_period_returns_validation_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """period_from > period_to 必须保持 422 contract，不能因拆分变成 NameError。"""

    database_url = _seed_reporting_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-02-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": False,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "period_range_invalid"


def test_generate_report_compare_previous_marks_unavailable_without_blocking_current_period(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """compare_previous 前期不可用时应返回 warning，而不是阻断当前期间报表。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": False,
            "compare_previous": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "preview_generated"
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert "compare_previous_unavailable" in warning_codes
    comparison = payload["artifacts"][0]["snapshot_json"]["comparison"]
    assert payload["artifacts"][0]["snapshot_json"]["compare_previous"] is True
    assert comparison["previous_available"] is False
    assert comparison["render_hint"] == "dash_when_missing"
    assert comparison["previous_period"] == {
        "period_from": "2025-01-01",
        "period_to": "2025-01-31",
    }


def test_generate_report_compare_previous_returns_previous_reports_when_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """compare_previous 命中前期样本时应返回前期报表数据。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    _seed_previous_period_classification_rows()
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": False,
            "compare_previous": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert "compare_previous_unavailable" not in warning_codes
    comparison = payload["artifacts"][0]["snapshot_json"]["comparison"]
    assert comparison["previous_available"] is True
    assert comparison["previous_period"] == {
        "period_from": "2025-01-01",
        "period_to": "2025-01-31",
    }
    previous_reports = comparison["previous_reports"]
    assert "pnl" in previous_reports
    assert previous_reports["pnl"]["net_income_minor"] == 60_000


def test_generate_report_falls_back_to_classification_source_only_for_operating(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_falls_back_to_classification_source_only_for_operating
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type=None,
        report_regime="abrege",
        include_ledger=False,
        include_journal=False,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    artifact = payload["artifacts"][0]
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert artifact["source_mode"] == "classifications_transactions"
    assert artifact["template_used"] == "abrege"
    assert "missing_enterprise_type_fallback_used" in warning_codes
    assert "operating_source_fallback_used" in warning_codes
    assert "现金基础" in payload["disclaimer"]


def test_generate_report_strict_mode_blocks_classification_only_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_strict_mode_blocks_classification_only_fallback
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="abrege",
        include_ledger=False,
        include_journal=False,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": True,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "strict_source_not_ready"


def test_generate_report_strict_mode_blocks_unexplained_bank_transactions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """strict/statutory 报表必须阻断仍未解释的银行流水。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="abrege",
        include_ledger=True,
        include_journal=True,
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        connection.execute(
            update(classifications)
            .where(classifications.c.id == "classification_expense_1")
            .values(pcg_code=None, status="pending")
        )
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": True,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "incomplete_classifications"


def test_generate_report_strict_mode_blocks_untraceable_clearing_balance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """strict/statutory 报表必须阻断缺少审批/allocation 追溯的清算科目余额。"""

    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="abrege",
        include_ledger=True,
        include_journal=True,
    )
    engine = create_engine(database_url)
    with engine.begin() as connection:
        # AI 编辑注释：这里不改变借贷平衡，只把费用行改成 401，且不补
        # ticket_id/allocation_group_id，模拟无法解释的应付余额。
        connection.execute(
            update(journal_lines)
            .where(journal_lines.c.id == "jl_expense_cost")
            .values(pcg_code="401")
        )
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": True,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "untraceable_clearing_balance"


def test_generate_report_strict_mode_requires_snapshot_even_when_ledger_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_strict_mode_requires_snapshot_even_when_ledger_exists
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="abrege",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": True,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert payload["status"] == "preview_generated"
    assert payload["artifacts"][0]["source_mode"] == "ledger_account_balances"
    assert "statutory_controls_not_enabled" in warning_codes


def test_generate_report_blocks_enterprise_profile_conflict_for_statutory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_blocks_enterprise_profile_conflict_for_statutory
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "bilan",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "statutory",
            "strict_mode": False,
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "enterprise_profile_conflict"


def test_generate_report_statutory_requires_snapshot_control_layer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_statutory_requires_snapshot_control_layer
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="moyenne",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "bilan",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "statutory",
            "strict_mode": False,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert payload["status"] == "preview_generated"
    assert payload["artifacts"][0]["source_mode"] == "ledger_account_balances"
    assert "statutory_controls_not_enabled" in warning_codes


def test_reporting_routes_deny_share_scoped_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_reporting_routes_deny_share_scoped_session
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.get(
        "/api/reports",
        headers=_auth_headers(actor_id="reviewer@example.com"),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "share scoped session cannot access this route"


def test_reporting_routes_deny_employee_without_report_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_reporting_routes_deny_employee_without_report_actions
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())

    response = client.get(
        "/api/reports",
        headers=_auth_headers(role="employee", actor_id="user_employee_1"),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "required action is not allowed"


def test_generate_report_failure_does_not_emit_business_result_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_generate_report_failure_does_not_emit_business_result_persisted
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="abrege",
        include_ledger=False,
        include_journal=False,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "pnl",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "report_family": "operating",
            "strict_mode": True,
        },
    )

    assert response.status_code == 422
    events = _extract_reporting_events(caplog)
    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "task.state_changed",
    ]
    assert all(event["event_type"] != "business.result_persisted" for event in events)
    assert events[-1]["next_task_state"] == "failed"
    assert events[-1]["error_code"] == "strict_source_not_ready"


def test_generate_report_preview_success_does_not_emit_business_result_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 预览成功不代表结果已落库，埋点里不能出现 business.result_persisted。
    database_url = _seed_reporting_runtime_db(
        tmp_path,
        enterprise_type="petite",
        report_regime="base",
        include_ledger=True,
        include_journal=True,
    )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    client = TestClient(create_app())
    caplog.set_level(logging.INFO)

    response = client.post(
        "/api/reports/generate",
        headers=_auth_headers(),
        json={
            "report_type": "all",
            "period_from": "2026-01-01",
            "period_to": "2026-01-31",
            "requested_template": "auto",
            "report_family": "operating",
            "strict_mode": False,
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "preview_generated"
    events = _extract_reporting_events(caplog)
    assert [event["event_type"] for event in events] == [
        "task.created",
        "task.state_changed",
        "verification.completed",
        "task.state_changed",
    ]
    assert all(event["event_type"] != "business.result_persisted" for event in events)
    assert events[-1]["next_task_state"] == "succeeded"
