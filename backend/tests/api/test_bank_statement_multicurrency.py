from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select

from keeya_api.application.bank_statement import (
    BankStatementParseRequestContract,
    submit_bank_statement_parse,
)
from keeya_api.application.verifier.sync_gate import SyncVerifierGateDecision
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.bank_statement_task.tables import bank_statement_parse_records
from keeya_api.infra.database import get_engine, reset_engine_cache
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
from keeya_skills.result import SkillResult
from migrations.schema import (
    bank_accounts,
    companies,
    metadata,
    source_files,
    transactions,
    users,
)


class FakeRateProvider:
    def eur_rate_for(self, *, currency: str, transaction_date: object) -> Decimal | None:
        if currency.upper() == "SGD":
            return Decimal("0.70")
        return None


class FailingRateProvider:
    def eur_rate_for(self, *, currency: str, transaction_date: object) -> Decimal | None:
        raise RuntimeError("provider unavailable")


@pytest.fixture(autouse=True)
def _bank_statement_verifier_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    # 多币种套件只断言归一化与原始币种留痕；verifier 阻断在专门回归中覆盖。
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


def _bootstrap_db(tmp_path: Path) -> str:
    database_url = f"sqlite:///{tmp_path / 'bank_statement_multicurrency.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company_demo",
                display_name="BNP Main Account",
            )
        )
        connection.execute(
            source_files.insert().values(
                id="file_multicurrency_1",
                company_id="company_demo",
                storage_key="uploads/file_multicurrency_1.csv",
                mime_type="text/csv",
                file_size=128,
                checksum="checksum-file-multicurrency-1",
                source_channel="desktop",
                uploader_id="user_finance_1",
            )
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


def _request(*, source_file_id: str = "file_multicurrency_1") -> BankStatementParseRequestContract:
    return BankStatementParseRequestContract(
        source_file_id=source_file_id,
        bank_account_id="bank_demo_1",
        source_channel=SourceChannel.DESKTOP,
        actor_id="user_finance_1",
        role="finance",
        channel=Channel.DESKTOP,
        file_text=(
            "Date,Description,Amount,Currency\n"
            "2026-03-10,Singapore client,150.00,SGD\n"
        ),
        file_name="bank_statement.csv",
        mime_type="text/csv",
        locale="fr-FR",
        company_id="company_demo",
    )


def _skill_result(
    *,
    raw_rows: list[dict[str, object]],
    normalized_rows: list[dict[str, object]],
    checker: Mapping[str, object] | None = None,
) -> SkillResult:
    return SkillResult(
        skill="ingestion",
        action="parse_bank_statement",
        status="succeeded",
        payload={
            "message": "parsed bank statement rows",
            "source_file": {
                "source_file_id": "file_multicurrency_1",
                "resolver": "context.metadata.source_file",
                "detected_format": "csv",
                "file_name": "bank_statement.csv",
                "mime_type": "text/csv",
            },
            "raw_rows": raw_rows,
            "normalized_rows": normalized_rows,
            "checker": checker
            or {
                "verification_status": "PASS",
                "reason_codes": [],
                "required_action_type": None,
                "failure_type": None,
                "summary": "original checker summary",
            },
        },
    )


def _submit_and_process(skill_result: SkillResult) -> None:
    with patch("keeya_api.application.bank_statement.dispatch_tool_call") as api_dispatch_mock:
        response = submit_bank_statement_parse(_request(), auth_context=_auth_context())

    api_dispatch_mock.assert_not_called()
    from keeya_worker.runtime import bank_statement as bank_statement_runtime

    with patch.object(bank_statement_runtime, "dispatch_tool_call", return_value=skill_result):
        assert bank_statement_runtime.process_queued_bank_statement_job(response.job_id) is True


def _single_transaction() -> dict[str, object]:
    engine = get_engine()
    with engine.begin() as connection:
        return dict(connection.execute(select(transactions)).mappings().one())


def _parse_record() -> dict[str, object]:
    engine = get_engine()
    with engine.begin() as connection:
        return dict(connection.execute(select(bank_statement_parse_records)).mappings().one())


def _object_list(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    return [dict(cast(Mapping[str, object], item)) for item in value]


def test_processing_persists_non_eur_as_eur_and_keeps_original_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_processing_persists_non_eur_as_eur_and_keeps_original_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_db(tmp_path))
    reset_engine_cache()
    monkeypatch.setattr(
        "keeya_skills.ingestion.currency_normalizer.ExternalRateProvider",
        lambda: FakeRateProvider(),
    )

    _submit_and_process(
        _skill_result(
            raw_rows=[
                {
                    "row_index": 0,
                    "raw_value": {
                        "Date": "2026-03-10",
                        "Description": "Singapore client",
                        "Amount": "150.00",
                        "Currency": "SGD",
                    },
                }
            ],
            normalized_rows=[
                {
                    "row_index": 0,
                    "normalized_value": {
                        "transaction_date": "2026-03-10",
                        "description": "Singapore client",
                        "amount": "150.00",
                        "currency": "EUR",
                    },
                }
            ],
        )
    )

    transaction = _single_transaction()
    assert transaction["amount_minor"] == 10500
    assert transaction["currency"] == "EUR"
    assert transaction["original_currency"] == "SGD"
    assert transaction["original_amount_minor"] == 15000

    record = _parse_record()
    candidate_rows = _object_list(record["normalized_rows_json"])
    assert candidate_rows[0]["amount_minor"] == 10500
    assert candidate_rows[0]["currency"] == "EUR"
    assert candidate_rows[0]["original_currency"] == "SGD"
    assert candidate_rows[0]["original_amount_minor"] == 15000
    checker_json = dict(cast(Mapping[str, object], record["checker_json"]))
    assert checker_json["summary"] == "original checker summary"
    assert checker_json["verification_status"] == "PASS"


def test_processing_keeps_fallback_notes_in_persisted_candidate_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_processing_keeps_fallback_notes_in_persisted_candidate_rows
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_db(tmp_path))
    reset_engine_cache()
    monkeypatch.setattr(
        "keeya_skills.ingestion.currency_normalizer.ExternalRateProvider",
        lambda: FailingRateProvider(),
    )

    _submit_and_process(
        _skill_result(
            raw_rows=[
                {
                    "row_index": 0,
                    "raw_value": {
                        "Date": "2026-03-10",
                        "Description": "US marketplace",
                        "Amount": "100.00",
                        "Currency": "USD",
                    },
                }
            ],
            normalized_rows=[
                {
                    "row_index": 0,
                    "normalized_value": {
                        "transaction_date": "2026-03-10",
                        "description": "US marketplace",
                        "amount": "100.00",
                        "currency": "USD",
                    },
                }
            ],
        )
    )

    record = _parse_record()
    candidate_rows = _object_list(record["normalized_rows_json"])
    assert "rate_source=fallback" in candidate_rows[0]["parsing_notes"]
    assert candidate_rows[0]["currency"] == "EUR"


def test_processing_removes_payment_gateway_fee_from_raw_rows_before_persisting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_processing_removes_payment_gateway_fee_from_raw_rows_before_persisting
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    monkeypatch.setenv("KEEYA_DATABASE_URL", _bootstrap_db(tmp_path))
    reset_engine_cache()

    _submit_and_process(
        _skill_result(
            raw_rows=[
                {
                    "row_index": 0,
                    "raw_value": {
                        "Created": "2026-03-10",
                        "Description": "Stripe payout",
                        "Amount": "-100.00",
                        "Fee": "-3.00",
                        "Currency": "EUR",
                    },
                }
            ],
            normalized_rows=[
                {
                    "row_index": 0,
                    "normalized_value": {
                        "transaction_date": "2026-03-10",
                        "description": "Stripe payout",
                        "amount": "-100.00",
                        "currency": "EUR",
                        "transaction_type": "stripe",
                    },
                }
            ],
        )
    )

    transaction = _single_transaction()
    assert transaction["amount_minor"] == -9700
    assert transaction["currency"] == "EUR"
    assert transaction["original_currency"] is None
    assert transaction["original_amount_minor"] is None
