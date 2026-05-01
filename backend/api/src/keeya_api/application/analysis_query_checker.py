"""Checker helpers for controlled analysis query task results."""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from keeya_api.infra.analysis_query_task_store import AnalysisQueryCheckerResult
from keeya_domain import VerificationStatus


def evaluate_analysis_query_checker_response(response: object) -> AnalysisQueryCheckerResult:
    # 中文注释：Checker 判断“执行链路产物是否可信”，不重新执行 SQL。
    # 租户和 LIMIT 由 guardrail flags 表达；查询结果仍不是正式财务业务结论。
    if _readonly_violated(response):
        return _analysis_query_checker_fail("readonly_violation")
    guardrail_flags = set(getattr(response, "guardrail_flags", ()))
    if "company_scope_enforced" not in guardrail_flags:
        return _analysis_query_checker_fail("company_scope_missing")
    return AnalysisQueryCheckerResult(
        status=VerificationStatus.PASS,
        reason_code=None,
        reason_codes=(),
        summary="analysis_query_checker PASS",
        details={
            "reason_codes": [],
            "guardrail_flags": list(getattr(response, "guardrail_flags", ())),
            "execution_status": getattr(response, "execution_status", None),
        },
    )


def _analysis_query_checker_fail(reason_code: str) -> AnalysisQueryCheckerResult:
    return AnalysisQueryCheckerResult(
        status=VerificationStatus.FAIL,
        reason_code=reason_code,
        reason_codes=(reason_code,),
        summary=f"analysis_query_checker FAIL: {reason_code}",
        details={"reason_codes": [reason_code]},
    )


def _readonly_violated(response: object) -> bool:
    if getattr(response, "error_category", None) in {
        "write_operation_rejected",
        "non_select_rejected",
    }:
        return True
    sql_candidate = getattr(response, "sql_generated", None) or getattr(
        response,
        "sql_executed",
        None,
    )
    if sql_candidate is None:
        return False
    try:
        statements = sqlglot.parse(str(sql_candidate), read="postgres")
    except ParseError:
        return False
    return any(
        statement is None or not isinstance(statement, exp.Select) for statement in statements
    )
