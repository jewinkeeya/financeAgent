from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select

from keeya_api.application.bank_statement import (
    BankStatementParseRequestContract,
    BankStatementTaskAcceptedResponseContract,
    get_bank_statement_task,
    submit_bank_statement_parse,
)
from keeya_api.application.ocr_runtime import (
    InvalidBankStatementRuntimeContextError,
    build_bank_statement_runtime_context,
)
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.bank_statement_task_store import (
    bank_statement_parse_records,
    count_bank_statement_candidate_records,
)
from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
    RequiredActionType,
    SourceChannel,
    VerificationStatus,
)
from keeya_skills.context import SkillContext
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
    users,
    work_items,
)

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"


@pytest.fixture(autouse=True)
def _bank_statement_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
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


def _verifier_block_decision() -> SyncVerifierGateDecision:
    return SyncVerifierGateDecision(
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
    )


def _read_fixture(name: str) -> str:
    direct_path = FIXTURE_ROOT / name
    if direct_path.exists():
        return direct_path.read_text(encoding="utf-8")
    return (FIXTURE_ROOT / "bank_statement" / name).read_text(encoding="utf-8")


def _object_mapping(value: object) -> dict[str, object]:
    return dict(cast(Mapping[str, object], value))


def _build_context_with_metadata() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={
            "source_file": {
                "source_file_id": "file_metadata_statement",
                "file_text": _read_fixture("bank_statement_pass.csv"),
                "file_name": "metadata_statement.csv",
                "mime_type": "text/csv",
            }
        },
    )


def _bootstrap_runtime_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_runtime.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            users.insert(),
            [
                {"id": "user_finance_1", "email": "finance@example.com"},
                {"id": "user_owner_1", "email": "owner@example.com"},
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
            source_files.insert().values(
                id="file_prompt_1",
                company_id="company_demo",
                storage_key="uploads/file_prompt_1.csv",
                mime_type="text/csv",
                file_size=1024,
                checksum="checksum-file-prompt-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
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


def _submit_bank_statement_and_process(
    *,
    request: BankStatementParseRequestContract,
    skill_result: SkillResult,
) -> BankStatementTaskAcceptedResponseContract:
    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        response = submit_bank_statement_parse(request, auth_context=_build_auth_context())

    api_dispatch_mock.assert_not_called()
    assert response.task_state.value == "queued"
    assert response.verification_status.value == "pending"

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call", return_value=skill_result):
        assert bank_statement_runtime.process_queued_bank_statement_job(response.job_id) is True

    # 这里显式返回受理响应 contract，是为了让后续断言准确守护
    # “提交阶段先进入 queued，再由 worker 推进终态”的任务契约，
    # 而不是把真实响应对象退化成无法复查属性边界的 `object`。
    return response


def _pass_skill_result() -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_bank_statement",
        status="succeeded",
        payload={
            "message": "parsed 2 transaction rows with no checker warnings",
            "source_file": {
                "source_file_id": "file_prompt_1",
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
    )


def _warn_skill_result() -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_bank_statement",
        status="succeeded",
        payload={
            "message": "parsed 2 transaction rows with review warnings: BALANCE_CONTINUITY_WARN",
            "source_file": {
                "source_file_id": "file_prompt_1",
                "resolver": "context.metadata.source_file",
                "detected_format": "csv",
                "file_name": "bank_statement_warn.csv",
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
                    "description": "Orange invoice FAC-2026-002",
                    "amount": -88.00,
                    "currency": "EUR",
                    "counterparty": "Orange Business",
                    "reference": "FAC-2026-002",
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
                    "description": "Orange invoice FAC-2026-002",
                    "amount": -88.00,
                    "currency": "EUR",
                    "counterparty": "Orange Business",
                    "reference": "FAC-2026-002",
                    "original_currency_amount": "EUR -88.00",
                },
            ],
            "checker": {
                "status": "WARN",
                "reason_codes": ["BALANCE_CONTINUITY_WARN"],
                "required_action_type": "confirm_fields",
                "failure_type": "review_required",
                "summary": (
                    "parsed 2 transaction rows with review warnings: "
                    "BALANCE_CONTINUITY_WARN"
                ),
            },
        },
    )


def _transaction_rows(*, company_id: str) -> list[dict[str, object]]:
    engine = get_engine()
    with engine.begin() as connection:
        return [
            dict(row)
            for row in connection.execute(
                select(transactions).where(transactions.c.company_id == company_id)
            ).mappings()
        ]


def test_dispatch_tool_call_accepts_file_id_alias_for_bank_statement() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_accepts_file_id_alias_for_bank_statement
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        context,
        {
            "file_id": "file_alias_statement",
            "file_text": (
                "Date,Description,Montant\n"
                "2026-03-10,Abonnement logiciel,-99.00\n"
                "2026-03-11,Remboursement client,180.00\n"
            ),
            # 中文注释：PRD08 不再允许 TSV/text/plain 包装进入主链；
            # 该 alias 用例只验证 `file_id` 兼容字段，所以使用正式 CSV 白名单。
            "file_name": "alias_statement.csv",
        },
    )

    assert result.status == "succeeded"
    payload = dict(result.payload)
    assert _object_mapping(payload["source_file"])["source_file_id"] == "file_alias_statement"
    assert _object_mapping(payload["checker"])["verification_status"] == "PASS"


def test_dispatch_tool_call_accepts_source_file_from_context_metadata() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_accepts_source_file_from_context_metadata
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call("parse_bank_statement", _build_context_with_metadata(), {})

    assert result.status == "succeeded"
    payload = dict(result.payload)
    source_file = _object_mapping(payload["source_file"])
    assert source_file["source_file_id"] == "file_metadata_statement"
    assert source_file["resolver"] == "context.metadata.source_file"
    assert _object_mapping(payload["checker"])["verification_status"] == "PASS"


def test_dispatch_tool_call_returns_warn_for_bank_statement_warn_csv() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_returns_warn_for_bank_statement_warn_csv
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "file_warn_statement",
            "file_text": _read_fixture("bank_statement_warn.csv"),
            "file_name": "bank_statement_warn.csv",
        },
    )

    checker = _object_mapping(result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "WARN"
    assert checker["required_action_type"] is None
    assert checker["reason_codes"] == [
        "DATE_COMPLETENESS_WARN",
        "AMOUNT_COMPLETENESS_WARN",
    ]


def test_submit_bank_statement_parse_emits_debug_logs_for_create_and_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_submit_bank_statement_parse_emits_debug_logs_for_create_and_reuse
    确认银行流水提交阶段在 DEBUG 级别下会输出“受理、checksum 复用/新建”的关键日志，
    便于排查为什么没有重新起 worker 或为什么复用了旧任务。
    """

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    caplog.set_level(logging.DEBUG, logger="keeya_api")

    request = BankStatementParseRequestContract(
        source_file_id="file_prompt_1",
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=_read_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )

    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        first_response = submit_bank_statement_parse(request, auth_context=_build_auth_context())
        second_response = submit_bank_statement_parse(request, auth_context=_build_auth_context())

    api_dispatch_mock.assert_not_called()
    assert first_response.job_id == second_response.job_id
    assert "bank_statement_submit_received" in caplog.text
    assert "bank_statement_submission_source_loaded" in caplog.text
    assert "bank_statement_submission_created" in caplog.text
    assert "bank_statement_submission_reused" in caplog.text
    assert "bank_statement_submit_completed" in caplog.text
    assert "file_prompt_1" in caplog.text
    assert first_response.job_id in caplog.text


def test_dispatch_tool_call_returns_pass_for_ofx_bank_statement() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_returns_pass_for_ofx_bank_statement
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "file_ofx_statement",
            "file_text": _read_fixture("sample_qonto.ofx"),
            "file_name": "sample_qonto.ofx",
            "mime_type": "application/ofx",
        },
    )

    checker = _object_mapping(result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []


def test_dispatch_tool_call_returns_pass_for_electronic_pdf_text_bank_statement() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_returns_pass_for_electronic_pdf_text_bank_statement
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "file_pdf_electronic",
            "file_text": _read_fixture("bank_statement/sample_electronic.pdf.txt"),
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    payload = dict(result.payload)
    checker = _object_mapping(payload["checker"])
    context = _object_mapping(payload["context"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert context["source_format"] == "pdf"
    assert context["transaction_count"] == 2
    assert context["closing_balance"] == 1438.06


def test_dispatch_tool_call_returns_fail_for_scanned_pdf_like_input() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_returns_fail_for_scanned_pdf_like_input
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "file_stmt_fail",
            "file_text": _read_fixture("bank_statement_scanned_pdf.txt"),
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    checker = _object_mapping(result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["SCANNED_PDF_UNRECOGNIZED"]


def test_dispatch_tool_call_returns_fail_for_unsupported_format() -> None:
    """
    测试说明：
    测试场景标识：
    test_dispatch_tool_call_returns_fail_for_unsupported_format
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        SkillContext(
            company_id="company-demo",
            role="finance",
            channel="desktop",
            locale="fr-FR",
        ),
        {
            "source_file_id": "file_stmt_unsupported",
            "file_text": "This is not a bank statement export.",
            "file_name": "statement.xlsx",
            "mime_type": "application/vnd.ms-excel",
        },
    )

    checker = _object_mapping(result.payload["checker"])
    assert result.status == "succeeded"
    assert checker["verification_status"] == "FAIL"
    # 中文注释：PRD08 当前已把 `.xls/.xlsx` 纳入银行流水入口。
    # 因此带 Excel 后缀但缺少真实 workbook bytes 的调用，不再按格式不支持
    # 收口，而是按确定性 Excel parser 无法读取工作簿收口。
    assert checker["reason_codes"] == ["EXCEL_PARSE_FAIL"]


def test_build_bank_statement_runtime_context_accepts_finance_desktop() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_bank_statement_runtime_context_accepts_finance_desktop
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    runtime_context = build_bank_statement_runtime_context(
        actor_id="user_finance_1",
        role="finance",
        channel="desktop",
        source_channel="desktop",
        locale="fr-FR",
        company_id="company_demo",
    )

    assert runtime_context.role == "finance"
    assert runtime_context.channel.value == "desktop"
    assert runtime_context.source_channel.value == "desktop"
    assert runtime_context.task_state.value == "pending"
    assert runtime_context.verification_status.value == "pending"
    assert runtime_context.desktop_surface is not None
    assert runtime_context.desktop_surface.value == "ocr_review"
    assert runtime_context.requires_user_action_type is None


def test_build_bank_statement_runtime_context_accepts_finance_team_bot() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_bank_statement_runtime_context_accepts_finance_team_bot
    确认 Teams 端只影响承接动作和展示入口；银行流水权限仍按角色判定，
    finance 在 team_bot 入口也应恢复 finance runtime，而不是被降级为 employee。
    """
    runtime_context = build_bank_statement_runtime_context(
        actor_id="user_finance_1",
        role="finance",
        channel="team_bot",
        source_channel="team_bot",
        locale="fr-FR",
        company_id="company_demo",
    )

    assert runtime_context.role == "finance"
    assert runtime_context.channel.value == "team_bot"
    assert runtime_context.source_channel.value == "team_bot"
    assert runtime_context.task_state.value == "pending"
    assert runtime_context.verification_status.value == "pending"
    assert runtime_context.desktop_surface is None
    assert runtime_context.team_bot_mode is not None
    assert runtime_context.team_bot_mode.value == "upload_entry"
    assert runtime_context.allowed_actions == [
        "task.view_self",
        "ocr.confirm",
        "ocr.correct",
    ]
    assert runtime_context.requires_user_action_type is None


@pytest.mark.parametrize(
    ("role", "channel", "source_channel", "expected_message"),
    [
        (
            "employee",
            "desktop",
            "desktop",
            "bank statement intake only allows finance or owner role",
        ),
        (
            "employee",
            "team_bot",
            "team_bot",
            "bank statement intake only allows finance or owner role",
        ),
        (
            "department_head",
            "team_bot",
            "team_bot",
            "bank statement intake only allows finance or owner role",
        ),
        (
            "finance",
            "share",
            "share",
            "bank statement intake does not support this channel",
        ),
    ],
)
def test_build_bank_statement_runtime_context_rejects_invalid_combos(
    role: str,
    channel: str,
    source_channel: str,
    expected_message: str,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_build_bank_statement_runtime_context_rejects_invalid_combos
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(InvalidBankStatementRuntimeContextError, match=expected_message):
        build_bank_statement_runtime_context(
            actor_id="user_x",
            role=role,
            channel=channel,
            source_channel=source_channel,
        )


def test_submit_bank_statement_parse_persists_transactions_and_emits_persisted_telemetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_submit_bank_statement_parse_persists_transactions_and_emits_persisted_telemetry
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()

    request = BankStatementParseRequestContract(
        source_file_id="file_prompt_1",
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=_read_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )

    response = _submit_bank_statement_and_process(
        request=request,
        skill_result=_pass_skill_result(),
    )

    assert response.task_state.value == "queued"
    assert response.verification_status.value == "pending"
    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=response.job_id)
    assert summary.task_state.value == "succeeded"
    assert summary.verification_status.value == "PASS"
    assert count_bank_statement_candidate_records(
        company_id="company_demo",
        source_file_id="file_prompt_1",
    ) == 1
    reset_engine_cache()


def test_bank_statement_verifier_unavailable_creates_tokenless_open_detail_blocker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifier/provider 不可用时进入 readonly Pending，不得误导为补文件。"""

    database_url = _bootstrap_runtime_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    monkeypatch.setattr(
        "keeya_api.infra.bank_statement_task.processing.evaluate_sync_verifier_gate",
        lambda **_kwargs: _verifier_block_decision(),
    )

    request = BankStatementParseRequestContract(
        source_file_id="file_prompt_1",
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=_read_fixture("bank_statement_pass.csv"),
        file_name="bank_statement.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )

    response = _submit_bank_statement_and_process(
        request=request,
        skill_result=_pass_skill_result(),
    )
    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=response.job_id)

    assert summary.task_state.value == "requires_user_action"
    assert summary.verification_status.value == "WARN"
    assert summary.required_action_type is None
    assert summary.action_token is None
    engine = create_engine(database_url)
    with engine.begin() as connection:
        job_row = connection.execute(
            select(jobs).where(jobs.c.id == response.job_id)
        ).mappings().one()
        item_rows = {
            row["item_key"]: row
            for row in connection.execute(
                select(job_items).where(job_items.c.job_id == response.job_id)
            ).mappings()
        }
        assert item_rows["run_checker"]["task_state"] == "requires_user_action"
        assert item_rows["run_checker"]["blocked_action_type"] is None
        assert item_rows["run_checker"]["action_token"] is None
        assert item_rows["run_checker"]["action_expires_at"] is None
        assert item_rows["publish_notification"]["task_state"] == "succeeded"
        assert item_rows["publish_notification"]["lease_owner"] is None
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == response.job_id)
        ).mappings().one()
        assert work_item_row["required_action_type"] is None
        assert work_item_row["object_id"] == "file_prompt_1"
        notification_rows = (
            connection.execute(
                select(notifications)
                .where(
                    notifications.c.job_id == response.job_id,
                    notifications.c.event_type == "requires_user_action",
                )
                .order_by(notifications.c.message_version.asc())
            )
            .mappings()
            .all()
        )
        assert any(row["next_action"] == "open_task_detail" for row in notification_rows)
        assert all(row["next_action"] != "upload_missing_file" for row in notification_rows)
        check_row = (
            connection.execute(
                select(job_check_results)
                .where(
                    job_check_results.c.job_id == response.job_id,
                    job_check_results.c.checker_name == "verifier_agent:bank_statement_gate",
                )
                .order_by(job_check_results.c.checked_at.desc())
            )
            .mappings()
            .first()
        )
        assert check_row is not None
        details = check_row["details_json"]
        assert details["blocker_surface"] == "verifier"
        assert details["recommended_action"] == "contact_admin"
        assert details["business_result_generated"] is False
        assert details["provider_error_code"] == "verifier_provider_timeout"
        assert details["required_action_type"] is None
        assert details["next_action"] == "open_task_detail"
        failure_reason = json.loads(str(job_row["failure_reason"]))
        assert failure_reason["blocker_surface"] == "verifier"
        assert failure_reason["business_result_generated"] is False
        assert failure_reason["provider_error_code"] == "verifier_provider_timeout"
        record_row = connection.execute(
            select(bank_statement_parse_records).where(
                bank_statement_parse_records.c.source_file_id == "file_prompt_1"
            )
        ).mappings().one()
        formal_result = dict(record_row["checker_json"])["formal_result"]
        assert formal_result["status"] == "blocked_by_verifier"
        assert formal_result["business_result_generated"] is False
        assert formal_result["transaction_ids"] == []
        assert (
            connection.execute(
                select(transactions.c.id).where(
                    transactions.c.source_file_id == "file_prompt_1"
                )
            ).first()
            is None
        )
    reset_engine_cache()


def test_submit_bank_statement_parse_returns_requires_user_action_for_warn_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_submit_bank_statement_parse_returns_requires_user_action_for_warn_result
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_runtime_db(tmp_path))
    reset_engine_cache()

    request = BankStatementParseRequestContract(
        source_file_id="file_prompt_1",
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=_read_fixture("bank_statement_warn.csv"),
        file_name="bank_statement_warn.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )

    response = _submit_bank_statement_and_process(
        request=request,
        skill_result=_warn_skill_result(),
    )

    assert response.task_state.value == "queued"
    assert response.verification_status.value == "pending"
    assert response.required_action_type is None
    assert response.action_token is None
    assert response.object_version is None
    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=response.job_id)
    assert summary.task_state.value == "requires_user_action"
    assert summary.verification_status.value == "WARN"
    assert count_bank_statement_candidate_records(
        company_id="company_demo",
        source_file_id="file_prompt_1",
    ) == 1
    assert _transaction_rows(company_id="company_demo") == []
    reset_engine_cache()


def test_submit_bank_statement_parse_creates_upload_missing_file_when_snapshot_lacks_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
        test_submit_bank_statement_parse_creates_upload_missing_file_when_snapshot_lacks_content
        确认真实 source snapshot 缺失内容时仍走补文件动作，不被 Verifier
        tokenless 阻断语义误改。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_runtime_db(tmp_path))
    reset_engine_cache()

    request = BankStatementParseRequestContract(
        source_file_id="file_prompt_1",
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text="",
        file_name="empty.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )

    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        response = submit_bank_statement_parse(request, auth_context=_build_auth_context())

    api_dispatch_mock.assert_not_called()
    assert response.task_state.value == "queued"
    assert response.verification_status.value == "pending"

    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call") as runtime_dispatch_mock:
        assert bank_statement_runtime.process_queued_bank_statement_job(response.job_id) is True

    runtime_dispatch_mock.assert_not_called()

    engine = get_engine()
    with engine.begin() as connection:
        job_id = str(
            connection.execute(
                jobs.select().with_only_columns(jobs.c.id).where(
                    jobs.c.company_id == "company_demo",
                    jobs.c.business_ref_id == "file_prompt_1",
                    jobs.c.job_type == "bank_statement_parse",
                )
            ).scalar_one()
        )
        item_rows = {
            row["item_key"]: row
            for row in connection.execute(
                select(job_items).where(job_items.c.job_id == job_id)
            ).mappings()
        }
        work_item_row = connection.execute(
            select(work_items).where(work_items.c.job_id == job_id)
        ).mappings().one()
        notification_row = (
            connection.execute(
                select(notifications)
                .where(
                    notifications.c.job_id == job_id,
                    notifications.c.event_type == "requires_user_action",
                )
                .order_by(notifications.c.message_version.desc())
            )
            .mappings()
            .first()
        )
        check_row = (
            connection.execute(
                select(job_check_results)
                .where(
                    job_check_results.c.job_id == job_id,
                    job_check_results.c.reason_code == "STORAGE_OBJECT_MISSING",
                )
                .order_by(job_check_results.c.checked_at.desc())
            )
            .mappings()
            .first()
        )

    summary = get_bank_statement_task(auth_context=_build_auth_context(), job_id=job_id)
    assert summary.task_state.value == "requires_user_action"
    assert summary.verification_status.value == "FAIL"
    assert summary.required_action_type is RequiredActionType.UPLOAD_MISSING_FILE
    assert summary.action_token is not None
    assert item_rows["run_checker"]["task_state"] == "requires_user_action"
    assert item_rows["run_checker"]["blocked_action_type"] == "upload_missing_file"
    assert item_rows["run_checker"]["action_token"] is not None
    assert work_item_row["required_action_type"] == "upload_missing_file"
    assert notification_row is not None
    assert notification_row["next_action"] == "upload_missing_file"
    assert check_row is not None
    assert check_row["details_json"]["blocker_surface"] == "storage"
    assert check_row["details_json"]["recommended_action"] == "retry_after_fix"
    assert count_bank_statement_candidate_records(
        company_id="company_demo",
        source_file_id="file_prompt_1",
    ) == 0
    assert _transaction_rows(company_id="company_demo") == []
    reset_engine_cache()
