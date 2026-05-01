from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, create_engine, select
from sqlalchemy.engine import Engine

from keeya_api.application.analysis_query import AnalysisQueryRequest, AnalysisQueryService
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.infra.analysis_query_store import AnalysisQueryStore
from keeya_api.infra.database import reset_engine_cache
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from migrations.schema import bank_accounts, companies, metadata, transactions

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


def test_analysis_query_records_intent_classification_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """intent telemetry 必须紧跟 `_resolve_intent` 的现有结果。

    测试只校验已解析出的 label 和 benchmark gold_label 匹配结果，不允许生产代码
    因埋点需求新增 intent 分支、接入模型或改写 NL2SQL guardrail。
    """

    engine = _seed_analysis_db(tmp_path, monkeypatch, create_telemetry=True)
    response = AnalysisQueryService(store=AnalysisQueryStore(engine)).execute(
        AnalysisQueryRequest(question="最大的2笔支出", gold_label="top_expenses"),
        auth_context=_auth_context(),
    )

    assert response.status == "success"
    rows = _telemetry_rows(engine)
    assert len(rows) == 1
    row = rows[0]
    event_metadata = row["metadata"]
    assert row["company_id"] == "company_demo"
    assert row["event_type"] == "intent_classification_event"
    assert event_metadata["event_type"] == "intent_classification_event"
    assert event_metadata["raw_query"] == "最大的2笔支出"
    assert event_metadata["intent_label"] == "top_expenses"
    assert event_metadata["confidence"] == 1.0
    assert event_metadata["gold_label"] == "top_expenses"
    assert event_metadata["gold_match"] is True
    assert event_metadata["module"] == "analysis"
    assert event_metadata["role"] == "finance"
    assert event_metadata["channel"] == "desktop"
    engine.dispose()


def test_intent_telemetry_failure_does_not_block_analysis_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """intent 埋点是观测能力，不能降低受控查询的可用性。

    外部 telemetry 表缺失时 public helper 应记录 warning 并返回；同步查询仍按
    既有审计日志规则返回成功，避免把监控降级混成业务失败。
    """

    engine = _seed_analysis_db(tmp_path, monkeypatch, create_telemetry=False)
    caplog.set_level("WARNING")

    response = AnalysisQueryService(store=AnalysisQueryStore(engine)).execute(
        AnalysisQueryRequest(question="最大的1笔支出"),
        auth_context=_auth_context(),
    )

    assert response.status == "success"
    assert response.query_intent == "top_expenses"
    assert "failed to record intent classification telemetry" in caplog.text
    engine.dispose()


def _seed_analysis_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    create_telemetry: bool,
) -> Engine:
    database_url = f"sqlite:///{tmp_path / 'analysis_intent.db'}"
    engine = create_engine(database_url, future=True)
    metadata.create_all(engine)
    if create_telemetry:
        telemetry.create(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo",
                company_id="company_demo",
                display_name="Demo BNP",
            )
        )
        connection.execute(
            transactions.insert(),
            [
                _transaction("txn_demo_rent", "Office rent", -120_000),
                _transaction("txn_demo_payroll", "January payroll", -80_000),
            ],
        )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return engine


def _transaction(transaction_id: str, description: str, amount_minor: int) -> dict[str, object]:
    return {
        "id": transaction_id,
        "company_id": "company_demo",
        "bank_account_id": "bank_demo",
        "booked_at": datetime(2026, 1, 8, tzinfo=UTC),
        "amount_minor": amount_minor,
        "currency": "EUR",
        "counterparty_name": description,
        "description": description,
        "bank_reference": transaction_id,
        "reconciliation_status": "matched",
        "original_currency": "EUR",
        "original_amount_minor": amount_minor,
    }


def _auth_context() -> AuthContext:
    channel = Channel.DESKTOP
    return AuthContext(
        user_id="user_finance",
        actor_id="user_finance",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["analysis.query"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.PARTIAL_MASK,
        channel=channel,
        session_id=parse_session_identifier("test:analysis:intent", channel),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _telemetry_rows(engine: Engine) -> list[dict[str, object]]:
    with engine.begin() as connection:
        return [
            dict(row)
            for row in connection.execute(select(telemetry).order_by(telemetry.c.occurred_at))
            .mappings()
            .all()
        ]
