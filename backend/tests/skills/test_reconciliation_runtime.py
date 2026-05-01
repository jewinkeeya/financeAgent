from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select

from keeya_api.infra.database import get_engine, reset_engine_cache
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_api.application.copilot_chat_config import CopilotChatProviderConfig
from keeya_api.application.copilot_chat_provider import CopilotChatGeneratedReply
from keeya_skills.context import SkillContext
from migrations.schema import (
    bank_accounts,
    classifications,
    companies,
    reconciliation_allocations,
    transactions,
)
from tests.api.test_wave_b_classification import _seed_wave_b_db


@pytest.fixture(autouse=True)
def reconciliation_runtime_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """复用现有分类/对账 API fixture，保证 skill runtime 测的是正式表结构。

    这里不复制 API 业务测试中的大量断言，只借用同一批最小业务数据来验证 runtime
    adapter 是否正确进入正式应用服务；这样既避免新增测试专用生产分支，也减少和
    migrations/schema 之间的重复维护风险。
    """

    database_url = _seed_wave_b_db(tmp_path)
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("KEEYA_MEMORY_ROOT", str(tmp_path / "memory-runtime"))
    reset_engine_cache()
    yield
    reset_engine_cache()


def _finance_context(
    *,
    company_id: str = "company_demo",
    metadata: dict[str, object] | None = None,
) -> SkillContext:
    """构造 finance + desktop 的 runtime 上下文，作为正常用户路径基线。"""

    return SkillContext(
        company_id=company_id,
        role="finance",
        channel="desktop",
        locale="fr-FR",
        metadata=metadata or {},
    )


def test_dispatch_classify_transactions_runs_formal_batch_service() -> None:
    """正常分类 runtime 必须复用正式批处理服务，而不是返回 placeholder。"""

    result = dispatch_tool_call(
        "classify_transactions",
        _finance_context(),
        {
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert result.skill == "reconciliation"
    assert result.action == "classify_transactions"
    assert result.status == "ok"
    assert result.status != "not_implemented"
    assert result.payload["classified_count"] >= 1

    with get_engine().begin() as connection:
        bank_fee_row = (
            connection.execute(
                select(classifications).where(
                    classifications.c.transaction_id == "txn_bank_fee_1"
                )
            )
            .mappings()
            .one()
        )

    assert bank_fee_row["source"] == "preset_keyword"
    assert bank_fee_row["pcg_code"] == "627"
    assert bank_fee_row["classification_status"] == "auto_classified"


def test_dispatch_update_classification_reuses_manual_service() -> None:
    """手工改类 runtime 必须走既有人工修正入口并写入正式分类表。"""

    result = dispatch_tool_call(
        "update_classification",
        _finance_context(),
        {
            "transaction_id": "txn_bank_fee_1",
            "pcg_code": "626",
            "reasoning": "Finance confirmed this bank fee as telecom for the demo.",
        },
    )

    assert result.skill == "reconciliation"
    assert result.action == "update_classification"
    assert result.status == "ok"
    assert result.status != "not_implemented"
    assert result.payload["classification_status"] == "user_corrected"

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(classifications).where(
                    classifications.c.transaction_id == "txn_bank_fee_1"
                )
            )
            .mappings()
            .one()
        )

    assert row["pcg_code"] == "626"
    assert row["classification_status"] == "user_corrected"
    assert row["source"] == "manual_correction"


def test_dispatch_match_invoice_runs_formal_reconciliation_service() -> None:
    """对账 runtime 必须复用正式匹配服务并产生 allocation 真相。"""

    result = dispatch_tool_call(
        "match_invoice",
        _finance_context(),
        {
            "company_id": "company_demo",
            "approval_ticket_id": "approval_ticket_1",
            "batch_mode": False,
        },
    )

    assert result.skill == "reconciliation"
    assert result.action == "match_invoice"
    assert result.status == "ok"
    assert result.status != "not_implemented"
    assert result.payload["matched_count"] == 1
    assert result.payload["items"][0]["match_status"] == "unique_match"

    with get_engine().begin() as connection:
        allocation_row = (
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.bank_transaction_id == "txn_telecom_1"
                )
            )
            .mappings()
            .one()
        )

    assert allocation_row["status"] == "confirmed"
    assert allocation_row["allocated_amount_minor"] == 12050


def test_reconciliation_runtime_rejects_missing_company_context() -> None:
    """缺少 company 上下文时必须结构化失败，不能进入默认公司或 placeholder。"""

    result = dispatch_tool_call(
        "classify_transactions",
        SkillContext(company_id="", role="finance", channel="desktop"),
        {
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert result.status == "error"
    assert result.payload["error_code"] == "company_context_required"


def test_reconciliation_runtime_preserves_role_scope_for_owner() -> None:
    """owner 不能被 adapter 提升成 finance 写权限。"""

    result = dispatch_tool_call(
        "classify_transactions",
        SkillContext(company_id="company_demo", role="owner", channel="desktop"),
        {
            "company_id": "company_demo",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert result.status == "error"
    assert result.payload["error_code"] == "write access is restricted for this target"


def test_classify_transactions_rejects_mismatched_company_argument() -> None:
    """请求参数 company_id 与 SkillContext 不一致时必须沿用应用层 company guard。"""

    result = dispatch_tool_call(
        "classify_transactions",
        _finance_context(),
        {
            "company_id": "company_other",
            "period_from": "2026-04-01",
            "period_to": "2026-04-30",
        },
    )

    assert result.status == "error"
    assert result.payload["error_code"] == "request company_id does not match auth context"


def test_update_classification_rejects_cross_company_transaction() -> None:
    """手工改类只能写当前 company 交易，跨企业 transaction_id 必须 fail-closed。"""

    with get_engine().begin() as connection:
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(
            bank_accounts.insert().values(
                id="bank_other_1",
                company_id="company_other",
                display_name="Other Bank",
            )
        )
        connection.execute(
            transactions.insert().values(
                id="txn_other_company_1",
                company_id="company_other",
                bank_account_id="bank_other_1",
                booked_at=datetime(2026, 4, 12, tzinfo=UTC),
                amount_minor=-1200,
                currency="EUR",
                counterparty_name="Other Merchant",
                description="Other company transaction",
                bank_reference="OTHER-1",
                reconciliation_status="pending",
                original_currency="EUR",
                original_amount_minor=-1200,
            )
        )

    result = dispatch_tool_call(
        "update_classification",
        _finance_context(company_id="company_demo"),
        {
            "transaction_id": "txn_other_company_1",
            "pcg_code": "626",
            "reasoning": "Should not cross company scope.",
        },
    )

    assert result.status == "error"
    assert result.payload["error_code"] == "transaction not found"

    with get_engine().begin() as connection:
        row = (
            connection.execute(
                select(classifications).where(
                    classifications.c.transaction_id == "txn_other_company_1"
                )
            )
            .mappings()
            .one_or_none()
        )

    assert row is None


@pytest.mark.parametrize(
    ("metadata", "arguments"),
    [
        ({}, {"mode": "llm_fallback"}),
        ({"mode": "llm_fallback"}, {}),
        ({"mode": "llm_fallback"}, {"mode": "llm_fallback"}),
    ],
    ids=["arguments-only", "metadata-only", "both-sources"],
)
def test_classify_transactions_llm_fallback_does_not_call_batch_service(
    metadata: dict[str, object],
    arguments: dict[str, object],
) -> None:
    """LLM fallback 递归入口必须短路批处理，并改走真实 provider fallback。"""

    # fallback 标记可能来自 API service 的 arguments，也可能来自 SkillContext metadata；
    # 三种组合都必须短路，防止未来调用方调整传参位置后重新引入递归。
    # 同时，一旦 runtime provider 可用，就应该返回正式 fallback 结果，而不是
    # 永远停在 `llm_fallback_runtime_unavailable`。
    runtime_arguments = {
        **arguments,
        "industry_type": "software_services",
        "transaction": {
            "id": "txn_needs_llm",
            "amount_minor": -5800,
            "currency": "EUR",
            "counterparty_name": "Acme Cloud",
            "description": "Cloud infrastructure monthly fee",
            "bank_reference": "CLOUD-APR-2026",
            "booked_at": "2026-04-18T00:00:00+00:00",
        },
        "candidate_pcg_categories": [
            {
                "pcg_code": "626",
                "label_fr": "Frais télécom",
                "display_name_sme": "Télécom",
            }
        ],
    }

    class _StubProvider:
        """为 fallback 测试返回稳定 JSON，避免真实外网依赖。"""

        def generate_reply(
            self,
            *,
            model: str,
            system_prompt: str,
            user_prompt: str,
            tools: list[dict[str, object]] | None = None,
        ) -> CopilotChatGeneratedReply:
            assert model == "claude-sonnet-test"
            assert "JSON object" in system_prompt
            assert "Acme Cloud" in user_prompt
            assert tools == []
            return CopilotChatGeneratedReply(
                text=json.dumps(
                    {
                        "pcg_code": "626",
                        "confidence": 0.86,
                        "reasoning": "Cloud infrastructure fees map to telecom/hosting expense.",
                    },
                    ensure_ascii=False,
                ),
                latency_ms=12,
                token_in=40,
                token_out=20,
                response_id="msg_llm_fallback_1",
            )

    with patch("keeya_api.application.classification.run_classification_batch") as batch_mock:
        with patch(
            "keeya_skills.reconciliation.service.load_copilot_chat_provider_config",
            return_value=CopilotChatProviderConfig(
                enabled=True,
                provider_name="anthropic_messages",
                model="claude-sonnet-test",
                model_family="claude",
                timeout_seconds=15.0,
                max_tokens=300,
                api_key="test-key",
                base_url="https://api.main-agent.test",
            ),
            create=True,
        ):
            with patch(
                "keeya_skills.reconciliation.service.build_copilot_chat_provider_from_config",
                return_value=_StubProvider(),
                create=True,
            ):
                result = dispatch_tool_call(
                    "classify_transactions",
                    _finance_context(metadata=metadata),
                    runtime_arguments,
                )

    batch_mock.assert_not_called()
    assert result.status == "ok"
    assert result.payload["pcg_code"] == "626"
    assert result.payload["confidence"] == 0.86
    assert "reasoning" in result.payload
