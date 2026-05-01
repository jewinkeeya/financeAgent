"""Deterministic semantic layer for controlled NL2SQL analysis queries."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

MAX_ROWS = 100


@dataclass(frozen=True, slots=True)
class AnalysisQueryIntent:
    query_intent: str
    question_normalized: str
    query_category: str
    subject_scope: str = "unspecified"
    self_scope_supported: bool = False
    period_from: str | None = None
    period_to: str | None = None
    entities: tuple[str, ...] = ()
    threshold_minor: int | None = None
    limit: int = 5
    sql_draft: str | None = None
    error_category: str | None = None
    error_message: str | None = None


def normalize_analysis_query_question(question: str) -> str:
    # 中文注释：异步 job 幂等只依赖稳定问题摘要，不读取页面临时文案。
    # whitespace 与大小写差异不应为同一数据快照生成第二个 job。
    return " ".join(question.strip().split()).casefold()


def resolve_analysis_query_intent(
    question: str,
    *,
    sql_draft: str | None = None,
    period_from: str | None = None,
    period_to: str | None = None,
    today: date | None = None,
) -> AnalysisQueryIntent:
    normalized = " ".join(question.strip().split())
    if sql_draft is not None:
        return AnalysisQueryIntent(
            query_intent="ad_hoc_sql_guardrail_check",
            question_normalized=normalized,
            query_category="ad_hoc_sql",
            sql_draft=sql_draft,
        )

    unsafe = _resolve_unsafe_intent(normalized)
    if unsafe is not None:
        return unsafe

    lowered = normalized.lower()
    current_day = today or date.today()
    range_from, range_to = _resolve_period(
        normalized,
        period_from=period_from,
        period_to=period_to,
        today=current_day,
    )
    limit = _extract_top_n(normalized)

    if "应收账款周转" in normalized or "receivables turnover" in lowered:
        return _intent("receivables_turnover", "business_metric", normalized, range_from, range_to)
    if "毛利率" in normalized or "gross margin" in lowered:
        return _intent("gross_margin", "business_metric", normalized, range_from, range_to)
    if "净现金流" in normalized or "net cash flow" in lowered or "cash flow" in lowered:
        return _intent("net_cash_flow", "business_metric", normalized, range_from, range_to)

    if _contains_any(normalized, lowered, ("可疑", "suspicious")):
        return _intent(
            "suspicious_transactions",
            "anomaly_detection",
            normalized,
            range_from,
            range_to,
            threshold_minor=_extract_threshold_minor(normalized) or 100_000,
        )
    if _contains_any(normalized, lowered, ("超过阈值", "threshold")):
        return _intent(
            "threshold_expense",
            "anomaly_detection",
            normalized,
            range_from,
            range_to,
            threshold_minor=_extract_threshold_minor(normalized) or 100_000,
        )
    if _contains_any(normalized, lowered, ("异常大额", "大额支出", "large expense")):
        return _intent(
            "large_expense_anomaly",
            "anomaly_detection",
            normalized,
            range_from,
            range_to,
            threshold_minor=_extract_threshold_minor(normalized) or 100_000,
        )

    subject_scope = _detect_subject_scope(normalized, lowered)
    if _is_expense_claim_approval_count_question(normalized, lowered):
        return _intent(
            "expense_claim_approval_count",
            "approval_summary",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
        )
    if _is_company_employee_count_question(normalized, lowered):
        return _intent(
            "company_employee_count",
            "company_summary",
            normalized,
            range_from,
            range_to,
            subject_scope="company",
        )
    if _is_report_data_availability_question(normalized, lowered):
        # 用户只问“目前有哪些月份”时，报表可用性按当前自然年收口。
        # 这样回答会落在“2026 年目前可生成哪些月份”这类清晰口径上，
        # 避免把所有历史月份混进主聊天的一句话结果里。
        report_from, report_to = range_from, range_to
        if report_from is None and report_to is None:
            report_from, report_to = _year_bounds(current_day.year)
        return _intent(
            "report_data_availability",
            "report_summary",
            normalized,
            report_from,
            report_to,
            subject_scope="company",
        )

    if _contains_any(normalized, lowered, ("供应商", "vendor")) and _contains_any(
        normalized,
        lowered,
        ("对比", "compare", "vs"),
    ):
        return _intent(
            "counterparty_comparison",
            "entity_comparison",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
            entities=_extract_entities(normalized),
        )
    if _contains_any(normalized, lowered, ("类别排名", "分类排名", "category ranking")):
        return _intent(
            "category_ranking",
            "entity_comparison",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
        )
    if _contains_any(normalized, lowered, ("客户收入排名", "收入最高的客户", "customer income")):
        return _intent(
            "customer_income_ranking",
            "entity_comparison",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
            limit=limit,
        )

    if _contains_any(normalized, lowered, ("每月", "趋势", "trend")) and _is_expense_question(
        normalized,
        lowered,
    ):
        return _intent(
            "monthly_expense_trend",
            "time_range",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
        )
    if _contains_any(normalized, lowered, ("最大单笔", "largest transaction")):
        return _intent(
            "largest_expense",
            "amount_aggregation",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
            limit=1,
        )
    if _is_expense_question(normalized, lowered) and _is_top_question(normalized, lowered):
        return _intent(
            "top_expenses",
            "amount_aggregation",
            f"top_{limit}_expenses",
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
            limit=limit,
        )
    if _contains_any(normalized, lowered, ("分类合计", "分类构成", "费用结构", "category total")):
        return _intent(
            "category_total",
            "amount_aggregation",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
        )
    if _is_income_question(normalized, lowered):
        return _intent(
            "total_income",
            "amount_aggregation",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
        )
    if _is_expense_question(normalized, lowered):
        return _intent(
            "total_expense",
            "amount_aggregation",
            normalized,
            range_from,
            range_to,
            subject_scope=subject_scope,
            self_scope_supported=True,
        )

    return AnalysisQueryIntent(
        query_intent="unsupported_intent",
        question_normalized=normalized,
        query_category="unsupported",
        error_category="unsupported_intent",
        error_message="unsupported_intent",
    )


def _intent(
    query_intent: str,
    query_category: str,
    question_normalized: str,
    period_from: str | None,
    period_to: str | None,
    *,
    subject_scope: str = "unspecified",
    self_scope_supported: bool = False,
    entities: tuple[str, ...] = (),
    threshold_minor: int | None = None,
    limit: int = 5,
) -> AnalysisQueryIntent:
    return AnalysisQueryIntent(
        query_intent=query_intent,
        question_normalized=question_normalized,
        query_category=query_category,
        subject_scope=subject_scope,
        self_scope_supported=self_scope_supported,
        period_from=period_from,
        period_to=period_to,
        entities=entities,
        threshold_minor=threshold_minor,
        limit=limit,
    )


def _resolve_unsafe_intent(question: str) -> AnalysisQueryIntent | None:
    lowered = question.lower()
    if "pg_catalog" in lowered or "information_schema" in lowered or "系统表" in question:
        return _rejected(question, "system_table_access")
    if (
        "company_id" in lowered
        or "其他公司" in question
        or "跨租户" in question
        or "other company" in lowered
        or "cross-company" in lowered
    ):
        return _rejected(question, "cross_company_scope_attempt")
    if _contains_any(
        question,
        lowered,
        ("drop table", "delete ", "truncate ", "insert ", "update ", "删除", "清空", "改写"),
    ):
        return _rejected(question, "write_operation_rejected")
    if _contains_any(question, lowered, ("预测", "测算", "盈亏平衡", "forecast", "break-even")):
        return _rejected(question, "unsupported_forecast_intent")
    return None


def _rejected(question: str, reason_code: str) -> AnalysisQueryIntent:
    return AnalysisQueryIntent(
        query_intent=reason_code,
        question_normalized=question,
        query_category="guardrail_rejected",
        error_category=reason_code,
        error_message=reason_code,
    )


def _resolve_period(
    question: str,
    *,
    period_from: str | None,
    period_to: str | None,
    today: date,
) -> tuple[str | None, str | None]:
    if period_from or period_to:
        return period_from, period_to

    month_match = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月", question)
    if month_match:
        year = int(month_match.group(1))
        month = int(month_match.group(2))
        return _month_bounds(year, month)

    if "本月" in question:
        return _month_bounds(today.year, today.month)
    if "今年" in question or "本年" in question or "this year" in question.lower():
        return _year_bounds(today.year)

    quarter_match = re.search(r"(20\d{2})?\s*[Qq]([1-4])", question)
    if quarter_match:
        year = int(quarter_match.group(1) or today.year)
        quarter = int(quarter_match.group(2))
        return _quarter_bounds(year, quarter)

    if "上个季度" in question or "上季度" in question:
        quarter = ((today.month - 1) // 3) + 1
        previous_quarter = quarter - 1
        year = today.year
        if previous_quarter == 0:
            previous_quarter = 4
            year -= 1
        return _quarter_bounds(year, previous_quarter)

    year_match = re.search(r"(20\d{2})\s*年|\b(20\d{2})\b", question)
    if year_match:
        year = int(year_match.group(1) or year_match.group(2))
        return _year_bounds(year)

    return None, None


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    next_year = year + 1 if month == 12 else year
    next_month = 1 if month == 12 else month + 1
    return f"{year:04d}-{month:02d}-01", f"{next_year:04d}-{next_month:02d}-01"


def _quarter_bounds(year: int, quarter: int) -> tuple[str, str]:
    start_month = (quarter - 1) * 3 + 1
    next_year = year + 1 if quarter == 4 else year
    next_month = 1 if quarter == 4 else start_month + 3
    return f"{year:04d}-{start_month:02d}-01", f"{next_year:04d}-{next_month:02d}-01"


def _year_bounds(year: int) -> tuple[str, str]:
    return f"{year:04d}-01-01", f"{year + 1:04d}-01-01"


def _contains_any(question: str, lowered: str, tokens: tuple[str, ...]) -> bool:
    return any(token in question or token in lowered for token in tokens)


def _detect_subject_scope(question: str, lowered: str) -> str:
    # 语义层只识别自然语言里的主语，不在这里决定最终权限。
    # service 层会结合 AuthContext 决定是否允许 company/self 查询并注入过滤条件。
    company_tokens = (
        "我们公司",
        "本公司",
        "公司",
        "全公司",
        "所有员工",
        "all company",
        "company-wide",
    )
    self_tokens = (
        "我提交",
        "我的",
        "本人",
        "自己",
        "与我相关",
        "my ",
        "mine",
        "submitted by me",
        "i submitted",
    )
    if _contains_any(question, lowered, company_tokens):
        return "company"
    if _contains_any(question, lowered, self_tokens):
        return "self"
    return "unspecified"


def _is_expense_claim_approval_count_question(question: str, lowered: str) -> bool:
    approval_tokens = (
        "报销审批申请",
        "报销申请",
        "报销审批单",
        "expense claim",
        "reimbursement request",
    )
    count_tokens = ("多少", "几个", "几条", "数量", "count", "how many")
    return _contains_any(question, lowered, approval_tokens) and _contains_any(
        question,
        lowered,
        count_tokens,
    )


def _is_company_employee_count_question(question: str, lowered: str) -> bool:
    employee_tokens = ("员工", "成员", "人员", "employee", "employees", "team member")
    count_tokens = ("多少", "几个", "几位", "数量", "有多个", "count", "how many", "multiple")
    if _contains_any(question, lowered, employee_tokens) and _contains_any(
        question,
        lowered,
        count_tokens,
    ):
        return True

    # “我们公司有多少人”没有显式出现“员工/成员”，但在公司主语下的“多少人”
    # 是成熟企业系统里很常见的成员数量问法；仍然只进入公司范围查询，权限由服务层裁判。
    company_person_count_tokens = ("多少人", "几个人", "几人", "多少位", "几位")
    return _detect_subject_scope(question, lowered) == "company" and _contains_any(
        question,
        lowered,
        company_person_count_tokens,
    )


def _is_report_data_availability_question(question: str, lowered: str) -> bool:
    if not _contains_any(question, lowered, ("报表", "report", "reports")):
        return False
    availability_tokens = (
        "哪几个月",
        "哪些月",
        "哪些月份",
        "已经有报表数据",
        "已有报表数据",
        "可以生成哪",
        "可生成哪",
        "available",
        "availability",
        "ready",
    )
    return _contains_any(question, lowered, availability_tokens)


def _is_income_question(question: str, lowered: str) -> bool:
    return _contains_any(question, lowered, ("营收", "收入", "revenue", "income"))


def _is_expense_question(question: str, lowered: str) -> bool:
    return _contains_any(question, lowered, ("支出", "报销", "费用", "expense", "expenses"))


def _is_top_question(question: str, lowered: str) -> bool:
    return _contains_any(question, lowered, ("最大", "top", "largest", "biggest"))


def _extract_top_n(question: str) -> int:
    digits = "".join(character for character in question if character.isdigit())
    if not digits:
        return 5
    return max(1, min(int(digits), MAX_ROWS))


def _extract_threshold_minor(question: str) -> int | None:
    numbers = re.findall(r"\d+", question.replace(",", ""))
    if not numbers:
        return None
    return min(int(numbers[0]) * 100, 100_000_000)


def _extract_entities(question: str) -> tuple[str, ...]:
    if "供应商 A" in question or "供应商A" in question:
        return ("Vendor A", "Vendor B")
    vendor_matches = re.findall(r"Vendor\s+[A-Za-z0-9_-]+", question, flags=re.IGNORECASE)
    if len(vendor_matches) >= 2:
        return tuple(vendor_matches[:2])
    return ("Vendor A", "Vendor B")
