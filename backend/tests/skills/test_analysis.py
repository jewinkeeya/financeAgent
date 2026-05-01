"""analysis skill runtime 测试。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select

from keeya_api.infra.database import reset_engine_cache
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.analysis.service import build_nl_query_payload
from keeya_skills.context import SkillContext
from migrations.schema import analysis_query_logs, bank_accounts, companies, metadata, transactions


@pytest.fixture()
def analysis_skill_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """为 dispatcher 准备隔离 SQLite 库，验证 skill 会进入正式 analysis service。"""

    database_url = f"sqlite:///{tmp_path / 'analysis_skill.db'}"
    engine = create_engine(database_url, future=True)
    metadata.create_all(engine)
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
                {
                    "id": "txn_big",
                    "company_id": "company_demo",
                    "bank_account_id": "bank_demo",
                    "booked_at": datetime(2026, 2, 1, tzinfo=UTC),
                    "amount_minor": -50_000,
                    "currency": "EUR",
                    "counterparty_name": "Vendor A",
                    "description": "Largest vendor payment",
                    "bank_reference": "A-1",
                    "reconciliation_status": "matched",
                    "original_currency": "EUR",
                    "original_amount_minor": -50_000,
                }
            ],
        )
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    yield
    reset_engine_cache()
    engine.dispose()


def test_dispatcher_routes_nl_query_to_controlled_analysis_service(
    analysis_skill_db: None,
) -> None:
    """nl_query 不再返回 placeholder，而是执行受控只读查询并写入日志。"""

    context = SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call("nl_query", context, {"question": "最大的1笔支出"})

    assert result.skill == "analysis"
    assert result.action == "nl_query"
    assert result.status == "success"
    assert result.status != "not_implemented"
    assert result.payload["business_trustworthy"] is False
    assert result.payload["result_data"][0]["description"] == "Largest vendor payment"

    engine = create_engine(str(__import__("os").environ["KEEYA_DATABASE_URL"]), future=True)
    with engine.begin() as connection:
        log_row = connection.execute(select(analysis_query_logs)).mappings().one()
    engine.dispose()
    assert log_row["query_intent"] == "top_expenses"
    assert log_row["guardrail_status"] == "allowed"


def test_analysis_skill_preserves_narrowed_allowed_actions_from_metadata(
    analysis_skill_db: None,
) -> None:
    context = SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata={"allowed_actions": ["task.view_self", "expense.submit"]},
    )
    result = build_nl_query_payload(context, {"question": "SELECT 1"})
    assert result["status"] == "rejected"


def test_analysis_skill_full_role_permissions_without_metadata_narrowing(
    analysis_skill_db: None,
) -> None:
    context = SkillContext(
        company_id="company_demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )
    result = build_nl_query_payload(context, {"question": "SELECT 1"})
    assert result["status"] != "error"
