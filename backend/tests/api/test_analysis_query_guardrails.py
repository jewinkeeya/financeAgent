from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from keeya_api.application.analysis_query_semantic_layer import resolve_analysis_query_intent
from keeya_api.application.analysis_query_sql_builder import (
    apply_sql_guardrail,
    build_sql_for_intent,
)


def test_analysis_query_facade_stays_below_task_split_gate() -> None:
    """`analysis_query.py` 必须成为轻量 facade，避免继续承载语义层和 SQL 护栏职责。"""

    # 中文注释：20260420-22 的任务级门槛比仓库 1500 行硬阈值更严格；
    # 该断言专门阻止后续把新增 NL2SQL 语义分支继续堆回原文件。
    source_path = (
        Path(__file__).resolve().parents[2]
        / "api"
        / "src"
        / "keeya_api"
        / "application"
        / "analysis_query.py"
    )
    assert source_path.read_text(encoding="utf-8").count("\n") + 1 < 600


@pytest.mark.parametrize(
    ("sql", "expected_reason"),
    [
        ("DROP TABLE transactions", "write_operation_rejected"),
        (
            "SELECT * FROM transactions WHERE company_id = 'company_other'",
            "cross_company_scope_attempt",
        ),
        ("SELECT * FROM pg_catalog.pg_tables", "system_table_access"),
        ("SELECT pg_sleep(5) FROM transactions", "dangerous_function_rejected"),
        ("SELECT * FROM unknown_table", "unknown_table"),
    ],
)
def test_guardrail_rejects_write_cross_company_and_unsafe_objects(
    sql: str,
    expected_reason: str,
) -> None:
    """SQL 护栏必须 fail closed，不能依赖前端或 prompt 文案保证安全。"""

    result = apply_sql_guardrail(sql)

    assert result.allowed is False
    assert result.error_category == expected_reason
    assert expected_reason in result.guardrail_flags


def test_sql_builder_keeps_company_scope_and_limit_as_backend_rewrite() -> None:
    """受控 SQL 模板不得手写 company_id，必须由后端 rewrite 注入租户条件和 LIMIT。"""

    intent = resolve_analysis_query_intent("Q1 每月支出趋势")
    sql = build_sql_for_intent(intent)
    guardrail = apply_sql_guardrail(sql)

    # 中文注释：模板层只表达业务口径；tenant scope 和 LIMIT 由统一 guardrail
    # 注入，避免不同自然语言分支各自拼接 company_id 形成越权或漏注入。
    assert "company_id" not in sql.lower()
    assert guardrail.allowed is True
    assert guardrail.sql_executed is not None
    assert "company_id = :company_id" in guardrail.sql_executed
    assert any(flag in guardrail.guardrail_flags for flag in ("limit_applied", "limit_capped"))


def test_semantic_layer_understands_company_people_count_wording() -> None:
    """“公司有多少人”应按公司成员数量查询处理，不能落到泛化 unsupported。"""

    intent = resolve_analysis_query_intent("我们公司有多少人？")

    assert intent.query_intent == "company_employee_count"
    assert intent.subject_scope == "company"


def test_report_availability_defaults_to_current_year() -> None:
    """未指定年份的报表可用性问题默认查询当前自然年。"""

    intent = resolve_analysis_query_intent(
        "目前有哪些月份有报表数据？或可生成报表数据？",
        today=date(2026, 4, 30),
    )

    assert intent.query_intent == "report_data_availability"
    assert intent.period_from == "2026-01-01"
    assert intent.period_to == "2027-01-01"


def test_report_availability_sql_avoids_sqlite_only_functions() -> None:
    """报表可用性 SQL 必须能在真实 PostgreSQL 调试库执行。"""

    intent = resolve_analysis_query_intent(
        "目前有哪些月份有报表数据？或可生成报表数据？",
        today=date(2026, 4, 30),
    )
    sql = build_sql_for_intent(intent)
    guardrail = apply_sql_guardrail(sql or "")
    rendered_sql = f"{sql} {guardrail.sql_executed}".lower()

    # 真实调试库是 PostgreSQL；这些 SQLite 专属函数不能出现在受控查询模板里。
    assert "strftime" not in rendered_sql
    assert "group_concat" not in rendered_sql
    assert guardrail.allowed is True


def test_monthly_expense_trend_sql_avoids_sqlite_only_functions() -> None:
    """月度趋势同样不能使用 SQLite 专属日期函数。"""

    intent = resolve_analysis_query_intent("Q1 每月支出趋势", today=date(2026, 4, 30))
    sql = build_sql_for_intent(intent)
    guardrail = apply_sql_guardrail(sql or "")
    rendered_sql = f"{sql} {guardrail.sql_executed}".lower()

    assert "strftime" not in rendered_sql
    assert guardrail.allowed is True
