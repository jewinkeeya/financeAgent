"""技能注册表测试。

这个文件验证两件事：
1. 注册表暴露了预期技能与函数。
2. dispatcher 能正确路由到目标技能。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from keeya_api.infra.database import reset_engine_cache
from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.registry import list_functions, list_skills
from migrations.schema import (
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    metadata,
    pcg_categories,
    transactions,
)


def test_skill_registry_exposes_expected_skills() -> None:
    """注册表应包含 approvals，并能查询到其关键函数。"""
    # 这里固定校验技能列表顺序，目的是守护“注册表装配顺序稳定”这个契约：
    # 若有人在 registry 层改了聚合顺序，测试会第一时间提醒，避免上层依赖发生隐式漂移。
    assert list_skills() == (
        "ingestion",
        "reconciliation",
        "reports",
        "analysis",
        "approvals",
    )
    # 关键函数存在性校验：防止重构时误删入口，导致运行时 UnknownFunctionError。
    assert "parse_bank_statement" in list_functions("ingestion")
    assert "generate_report" in list_functions("reports")
    assert "submit_expense" in list_functions("approvals")
    assert "submit_external_service_purchase" in list_functions("approvals")


def _seed_report_skill_db(tmp_path: Path) -> str:
    """构造 reports 技能最小可运行数据集，并返回数据库连接串。

    说明：
    1. 这组数据只覆盖本文件路由测试所需字段，不追求业务全量样本。
    2. 使用临时 SQLite 文件是为了让测试进程间隔离，避免互相污染。
    """
    # 使用独立临时库，确保每次测试都从“空库 + 固定种子数据”启动，结果可复现。
    database_url = f"sqlite:///{tmp_path / 'reports_skill.db'}"
    engine = create_engine(database_url)
    # 显式建表，保证 dispatcher 触发 reports 技能时不依赖外部迁移状态。
    metadata.create_all(engine)

    with engine.begin() as connection:
        # 公司主数据：后续所有交易/分类都挂在同一 company_id 下，避免跨公司数据噪声。
        connection.execute(companies.insert().values(id="company-demo", name="Demo Company"))
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id="company-demo",
                # 固定法区会计口径，用于匹配 reports 技能对 FR 场景的模板分支。
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime="abrege",
                industry_type="generic",
                functional_currency="EUR",
                fiscal_year_start="2026-01-01",
                is_active=True,
            )
        )
        connection.execute(
            bank_accounts.insert().values(
                id="bank_demo_1",
                company_id="company-demo",
                display_name="BNP Main Account",
                # 故意留空 enterprise_type，用于触发报告里的 fallback 警告分支。
                enterprise_type=None,
            )
        )
        connection.execute(
            pcg_categories.insert(),
            [
                {
                    # 706=服务收入，和下方正金额交易配对，守护收入映射链路。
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
                    # 606=运营费用，和下方负金额交易配对，守护费用映射链路。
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
            ],
        )
        connection.execute(
            transactions.insert(),
            [
                {
                    # 正金额代表收入流入，配合 706 分类验证报表收入侧聚合。
                    "id": "txn_revenue_1",
                    "company_id": "company-demo",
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
                    # 负金额代表费用流出，配合 606 分类验证报表费用侧聚合。
                    "id": "txn_expense_1",
                    "company_id": "company-demo",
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
                    # 这两条 classification 直接把交易映射到确定的科目，避免引入分类器随机性。
                    "id": "classification_revenue_1",
                    "company_id": "company-demo",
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
                    "company_id": "company-demo",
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

    # 返回连接串给调用方写入环境变量，让 dispatcher 走到这份隔离数据。
    return database_url


@pytest.fixture(autouse=True)
def _reset_runtime_engine() -> None:
    """每条用例前后都清理数据库 engine 缓存，避免跨用例复用连接。"""
    # 前置清理：防止上一条用例残留缓存导致错误库地址被复用。
    reset_engine_cache()
    yield
    # 后置清理：即使当前用例失败，也确保后续用例从干净状态开始。
    reset_engine_cache()


def test_dispatcher_routes_to_report_skill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """调用 generate_report 时，dispatcher 应路由到 reports 技能。"""
    # dispatcher 会从环境变量读取数据库连接，因此先注入临时库地址。
    monkeypatch.setenv("KEEYA_DATABASE_URL", _seed_report_skill_db(tmp_path))
    context = SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )

    result = dispatch_tool_call(
        "generate_report",
        context,
        {"period": "2026-Q1", "report_type": "bilan"},
    )

    # 先校验“路由到了哪个技能/动作”，再校验 payload 细节，定位失败原因更直接。
    assert result.skill == "reports"
    assert result.action == "generate_report"
    assert result.status == "ok"
    # reports 技能约定返回 artifacts 列表，这里取首个产物验证关键字段。
    artifact = result.payload["artifacts"][0]
    # warnings 只关心 code 是否包含预期项，避免被文案微调影响测试稳定性。
    warning_codes = [warning["code"] for warning in result.payload["warnings"]]
    assert artifact["company_id"] == "company-demo"
    assert artifact["template_used"] == "abrege"
    # enterprise_type=None 时应触发 fallback 警告，守护配置缺失场景的可观测性。
    assert "missing_enterprise_type_fallback_used" in warning_codes
