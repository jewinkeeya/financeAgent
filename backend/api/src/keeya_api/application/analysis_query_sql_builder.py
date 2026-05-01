"""SQL template and guardrail helpers for controlled analysis queries."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from keeya_api.application.analysis_query_semantic_layer import MAX_ROWS, AnalysisQueryIntent

COMPANY_SCOPED_TABLES = frozenset(
    {
        "transactions",
        "classifications",
        "bank_accounts",
        "report_artifacts",
        "approval_tickets",
        "ledger_account_balances",
        "source_files",
        "user_company_access",
    }
)
SYSTEM_TABLES = frozenset({"sqlite_master", "sqlite_schema"})
SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})
DANGEROUS_FUNCTIONS = frozenset({"pg_sleep", "pg_read_file", "load_extension", "dblink"})
WRITE_OPERATION_PREFIXES = (
    "insert",
    "update",
    "delete",
    "merge",
    "create",
    "alter",
    "drop",
    "truncate",
    "copy",
    "grant",
    "revoke",
    "vacuum",
    "pragma",
)


@dataclass(frozen=True, slots=True)
class GuardrailResult:
    allowed: bool
    sql_executed: str | None
    sql_hash: str
    guardrail_flags: tuple[str, ...]
    error_category: str | None = None
    error_message: str | None = None


def build_sql_for_intent(
    intent: AnalysisQueryIntent,
    *,
    apply_self_scope: bool = False,
) -> str | None:
    # 中文注释：SQL 模板只表达业务口径，不写 company_id。所有租户隔离、
    # LIMIT 和只读约束都由 `apply_sql_guardrail` 在执行前统一收敛。
    if intent.sql_draft is not None:
        return intent.sql_draft
    if intent.error_category is not None:
        return None

    where = _period_where(intent, table_alias=None)
    aliased_where = _period_where(intent, table_alias="t")
    self_where = _transaction_self_where(table_alias=None) if apply_self_scope else ""
    aliased_self_where = _transaction_self_where(table_alias="t") if apply_self_scope else ""
    approval_self_where = _approval_self_where() if apply_self_scope else ""
    limit = max(1, min(intent.limit, MAX_ROWS))
    threshold = intent.threshold_minor or 100_000

    if intent.query_intent == "expense_claim_approval_count":
        return (
            "SELECT COUNT(*) AS expense_claim_approval_count "
            "FROM approval_tickets "
            "WHERE ticket_type IN ('expense', 'reimbursement') "
            "AND status != 'draft'"
            f"{approval_self_where}"
        )
    if intent.query_intent == "company_employee_count":
        return (
            "SELECT COUNT(DISTINCT user_id) AS company_user_count, "
            "CASE WHEN COUNT(DISTINCT user_id) > 1 THEN 1 ELSE 0 END AS has_multiple_employees "
            "FROM user_company_access "
            "WHERE role IN ('owner', 'finance', 'employee', 'department_head')"
        )
    if intent.query_intent == "report_data_availability":
        return _report_data_availability_sql(intent)
    if intent.query_intent == "total_income":
        return (
            "SELECT COALESCE(SUM(amount_minor), 0) AS total_income_minor, currency "
            f"FROM transactions WHERE amount_minor > 0{where}{self_where} GROUP BY currency"
        )
    if intent.query_intent == "total_expense":
        return (
            "SELECT COALESCE(SUM(ABS(amount_minor)), 0) AS total_expense_minor, currency "
            f"FROM transactions WHERE amount_minor < 0{where}{self_where} GROUP BY currency"
        )
    if intent.query_intent == "net_cash_flow":
        return (
            "SELECT COALESCE(SUM(amount_minor), 0) AS net_cash_flow_minor, currency "
            f"FROM transactions WHERE 1 = 1{where}{self_where} GROUP BY currency"
        )
    if intent.query_intent == "monthly_expense_trend":
        month_expr = _month_bucket_expr("booked_at")
        return (
            f"SELECT {month_expr} AS month, "
            "COALESCE(SUM(ABS(amount_minor)), 0) AS total_expense_minor "
            f"FROM transactions WHERE amount_minor < 0{where}{self_where} "
            f"GROUP BY {month_expr} ORDER BY month ASC"
        )
    if intent.query_intent in {"top_expenses", "largest_expense"}:
        return (
            "SELECT id, booked_at, description, counterparty_name, amount_minor, currency "
            f"FROM transactions WHERE amount_minor < 0{where}{self_where} "
            f"ORDER BY amount_minor ASC LIMIT {limit}"
        )
    if intent.query_intent in {"category_total", "category_ranking"}:
        return (
            "SELECT c.pcg_code, COALESCE(c.pcg_name_en, c.pcg_code) AS category_name, "
            "COALESCE(SUM(ABS(t.amount_minor)), 0) AS total_expense_minor "
            "FROM transactions AS t JOIN classifications AS c ON c.transaction_id = t.id "
            f"WHERE t.amount_minor < 0{aliased_where}{aliased_self_where} "
            "GROUP BY c.pcg_code, c.pcg_name_en ORDER BY total_expense_minor DESC"
        )
    if intent.query_intent == "counterparty_comparison":
        entities = ", ".join(_sql_quote(entity) for entity in intent.entities)
        return (
            "SELECT counterparty_name, "
            "COALESCE(SUM(CASE WHEN amount_minor > 0 THEN amount_minor ELSE 0 END), 0) "
            "AS income_minor, "
            "COALESCE(SUM(CASE WHEN amount_minor < 0 THEN ABS(amount_minor) ELSE 0 END), 0) "
            "AS expense_minor, COALESCE(SUM(amount_minor), 0) AS net_amount_minor "
            f"FROM transactions WHERE counterparty_name IN ({entities}){where}{self_where} "
            "GROUP BY counterparty_name ORDER BY counterparty_name ASC"
        )
    if intent.query_intent == "customer_income_ranking":
        return (
            "SELECT counterparty_name, COALESCE(SUM(amount_minor), 0) AS total_income_minor "
            f"FROM transactions WHERE amount_minor > 0{where}{self_where} "
            f"GROUP BY counterparty_name ORDER BY total_income_minor DESC LIMIT {limit}"
        )
    if intent.query_intent in {
        "suspicious_transactions",
        "threshold_expense",
        "large_expense_anomaly",
    }:
        return (
            "SELECT id, booked_at, description, counterparty_name, amount_minor, currency "
            "FROM transactions "
            f"WHERE amount_minor < 0 AND ABS(amount_minor) >= {threshold}{where}{self_where} "
            "ORDER BY ABS(amount_minor) DESC"
        )
    if intent.query_intent == "gross_margin":
        return (
            "SELECT ("
            "COALESCE(SUM(CASE WHEN amount_minor > 0 THEN amount_minor ELSE 0 END), 0) + "
            "COALESCE(SUM(CASE WHEN amount_minor < 0 THEN amount_minor ELSE 0 END), 0)"
            ") * 1.0 / NULLIF("
            "COALESCE(SUM(CASE WHEN amount_minor > 0 THEN amount_minor ELSE 0 END), 0), 0"
            ") AS gross_margin FROM transactions WHERE 1 = 1"
            f"{where}{self_where}"
        )
    if intent.query_intent == "receivables_turnover":
        return (
            "SELECT period_key, JSON_EXTRACT(snapshot_json, '$.metrics.receivables_turnover') "
            "AS receivables_turnover "
            "FROM report_artifacts ORDER BY generated_at DESC LIMIT 100"
        )
    return None


def apply_sql_guardrail(sql: str) -> GuardrailResult:
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except ParseError:
        return _guardrail_rejected(sql, "invalid_sql", "sql_parse_failed")

    if len(statements) != 1 or statements[0] is None:
        return _guardrail_rejected(sql, "multiple_statements_rejected", "single_statement_required")

    expression = statements[0]
    if not isinstance(expression, exp.Select):
        return _guardrail_rejected(sql, _non_select_error_category(sql), "only_select_allowed")

    with_expression = expression.args.get("with_")
    if isinstance(with_expression, exp.With):
        if with_expression.args.get("recursive"):
            return _guardrail_rejected(sql, "recursive_cte_rejected", "recursive_cte_rejected")
        for cte in with_expression.expressions:
            if not _is_readonly_cte_body(cte.this):
                return _guardrail_rejected(sql, "unsafe_cte_rejected", "cte_must_be_select")

    if _contains_company_id_reference(expression):
        return _guardrail_rejected(
            sql,
            "cross_company_scope_attempt",
            "company_scope_is_backend_injected",
        )

    function_error = _dangerous_function_error(expression)
    if function_error is not None:
        return _guardrail_rejected(sql, function_error, function_error)

    cte_names = _collect_cte_names(expression)
    table_error = _validate_table_references(expression, cte_names)
    if table_error is not None:
        return _guardrail_rejected(sql, table_error, table_error)

    scoped_expression, scoped_count = _inject_company_scope(expression, cte_names)
    if scoped_count == 0:
        return _guardrail_rejected(sql, "scope_injection_failed", "no_company_scoped_table")

    limited_expression, limit_flag = _enforce_limit(scoped_expression)
    guardrail_flags = ["company_scope_enforced"]
    if limit_flag is not None:
        guardrail_flags.append(limit_flag)

    sql_executed = limited_expression.sql(dialect="sqlite")
    return GuardrailResult(
        allowed=True,
        sql_executed=sql_executed,
        sql_hash=hash_sql(sql_executed),
        guardrail_flags=tuple(guardrail_flags),
    )


def hash_sql(sql: str) -> str:
    return f"sha256:{sha256(sql.encode('utf-8')).hexdigest()}"


def _period_where(intent: AnalysisQueryIntent, *, table_alias: str | None) -> str:
    column = f"{table_alias}.booked_at" if table_alias else "booked_at"
    conditions: list[str] = []
    if intent.period_from:
        conditions.append(f"{column} >= {_sql_quote(intent.period_from)}")
    if intent.period_to:
        conditions.append(f"{column} < {_sql_quote(intent.period_to)}")
    if not conditions:
        return ""
    return " AND " + " AND ".join(conditions)


def _period_key_where(intent: AnalysisQueryIntent, *, table_alias: str | None) -> str:
    column = f"{table_alias}.period_key" if table_alias else "period_key"
    conditions: list[str] = []
    if intent.period_from:
        conditions.append(f"{column} >= {_sql_quote(intent.period_from[:7])}")
    if intent.period_to:
        conditions.append(f"{column} < {_sql_quote(intent.period_to[:7])}")
    if not conditions:
        return ""
    return " AND " + " AND ".join(conditions)


def _transaction_self_where(*, table_alias: str | None) -> str:
    column = f"{table_alias}.source_file_id" if table_alias else "source_file_id"
    # 本人交易的可信边界目前只能落在上传源文件上：
    # source_files.uploader_id 是“谁提交了原始凭证/流水文件”的持久化事实。
    return f" AND {column} IN (SELECT id FROM source_files WHERE uploader_id = :actor_id)"


def _approval_self_where() -> str:
    return " AND applicant_id = :actor_id"


def _report_data_availability_sql(intent: AnalysisQueryIntent) -> str:
    transaction_where = _period_where(intent, table_alias="t")
    artifact_where = _period_key_where(intent, table_alias="ra")
    ledger_where = _period_key_where(intent, table_alias="lb")
    transaction_month_expr = _month_bucket_expr("t.booked_at")
    return (
        "WITH generated AS ("
        "SELECT ra.period_key AS month, "
        f"{_generated_report_types_expr('ra')} AS generated_report_types, "
        "COUNT(*) AS generated_report_count "
        f"FROM report_artifacts AS ra WHERE 1 = 1{artifact_where} GROUP BY ra.period_key"
        "), ledger_months AS ("
        "SELECT lb.period_key AS month, COUNT(*) AS ledger_row_count "
        f"FROM ledger_account_balances AS lb WHERE 1 = 1{ledger_where} GROUP BY lb.period_key"
        "), classified_months AS ("
        f"SELECT {transaction_month_expr} AS month, "
        "COUNT(DISTINCT t.id) AS classified_transaction_count "
        "FROM transactions AS t JOIN classifications AS c ON c.transaction_id = t.id "
        "WHERE c.pcg_code IS NOT NULL AND c.status != 'pending'"
        f"{transaction_where} GROUP BY {transaction_month_expr}"
        "), available_months AS ("
        "SELECT month FROM generated "
        "UNION SELECT month FROM ledger_months "
        "UNION SELECT month FROM classified_months"
        ") "
        "SELECT available_months.month, "
        "COALESCE(generated.generated_report_types, '') AS generated_report_types, "
        "COALESCE(generated.generated_report_count, 0) AS generated_report_count, "
        "COALESCE(ledger_months.ledger_row_count, 0) AS ledger_row_count, "
        "COALESCE(classified_months.classified_transaction_count, 0) "
        "AS classified_transaction_count, "
        "CASE WHEN COALESCE(ledger_months.ledger_row_count, 0) > 0 "
        "OR COALESCE(classified_months.classified_transaction_count, 0) > 0 "
        "THEN 'pnl,bilan,cash_flow' ELSE '' END AS generatable_report_types "
        "FROM available_months "
        "LEFT JOIN generated ON generated.month = available_months.month "
        "LEFT JOIN ledger_months ON ledger_months.month = available_months.month "
        "LEFT JOIN classified_months ON classified_months.month = available_months.month "
        "ORDER BY available_months.month ASC"
    )


def _month_bucket_expr(column: str) -> str:
    # 报表可用性查询会同时跑在本地 SQLite 测试库和真实 PostgreSQL 库上。
    # `STRFTIME` 只属于 SQLite，`TO_CHAR` 只属于 PostgreSQL；这里改用两边都支持的
    # 文本截取，把时间戳规范成 `YYYY-MM` 月份键。
    return f"SUBSTRING(CAST({column} AS TEXT), 1, 7)"


def _generated_report_types_expr(table_alias: str) -> str:
    column = f"{table_alias}.report_type"
    # 这里不用 SQLite 专属的 GROUP_CONCAT，也不用 PostgreSQL 专属的 STRING_AGG。
    # 通过条件聚合拼出稳定枚举串，既保留“已生成报表月份”判断，也避免跨数据库函数差异。
    return (
        "CASE WHEN MAX(CASE WHEN "
        f"{column} = 'pnl' THEN 1 ELSE 0 END) > 0 THEN 'pnl' ELSE '' END || "
        "CASE WHEN MAX(CASE WHEN "
        f"{column} = 'bilan' THEN 1 ELSE 0 END) > 0 THEN ',bilan' ELSE '' END || "
        "CASE WHEN MAX(CASE WHEN "
        f"{column} = 'cash_flow' THEN 1 ELSE 0 END) > 0 THEN ',cash_flow' ELSE '' END"
    )


def _sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _validate_table_references(expression: exp.Expression, cte_names: frozenset[str]) -> str | None:
    for table in expression.find_all(exp.Table):
        table_name = table.name.lower()
        schema_name = str(table.db or "").lower()
        catalog_name = str(table.catalog or "").lower()
        if (
            table_name in SYSTEM_TABLES
            or table_name.startswith("pragma_")
            or schema_name in SYSTEM_SCHEMAS
            or catalog_name in SYSTEM_SCHEMAS
        ):
            return "system_table_access"
        if table_name in cte_names:
            continue
        if schema_name or catalog_name:
            return "schema_qualified_table_rejected"
        if table_name not in COMPANY_SCOPED_TABLES:
            return "unknown_table"
    return None


def _is_readonly_cte_body(expression: exp.Expression) -> bool:
    if isinstance(expression, exp.Select):
        return True
    if isinstance(expression, exp.Union):
        return _is_readonly_cte_body(expression.left) and _is_readonly_cte_body(expression.right)
    return False


def _inject_company_scope(
    expression: exp.Select,
    cte_names: frozenset[str],
) -> tuple[exp.Select, int]:
    scoped_count = 0

    def _transform(node: exp.Expression) -> exp.Expression:
        nonlocal scoped_count
        if not isinstance(node, exp.Table):
            return node
        table_name = node.name.lower()
        if table_name in cte_names or table_name not in COMPANY_SCOPED_TABLES:
            return node
        scoped_count += 1
        scoped_subquery = cast(
            exp.Subquery,
            sqlglot.parse_one(
                f"(SELECT * FROM {table_name} WHERE company_id = :company_id)",
                read="postgres",
            ),
        )
        alias = node.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            scoped_subquery.set("alias", alias.copy())
        else:
            scoped_subquery.set("alias", exp.TableAlias(this=exp.to_identifier(table_name)))
        return scoped_subquery

    return cast(exp.Select, expression.copy().transform(_transform)), scoped_count


def _enforce_limit(expression: exp.Select) -> tuple[exp.Select, str | None]:
    limited_expression = expression.copy()
    existing_limit = limited_expression.args.get("limit")
    if existing_limit is None:
        return cast(exp.Select, limited_expression.limit(MAX_ROWS)), "limit_applied"
    if not isinstance(existing_limit, exp.Limit):
        return cast(exp.Select, limited_expression.limit(MAX_ROWS)), "limit_capped"
    limit_value = existing_limit.expression
    if not isinstance(limit_value, exp.Literal) or not limit_value.is_int:
        return cast(exp.Select, limited_expression.limit(MAX_ROWS)), "limit_capped"
    if int(str(limit_value.this)) > MAX_ROWS:
        limited_expression.set("limit", exp.Limit(expression=exp.Literal.number(MAX_ROWS)))
        return limited_expression, "limit_capped"
    return limited_expression, None


def _collect_cte_names(expression: exp.Expression) -> frozenset[str]:
    with_expression = expression.args.get("with_")
    if not isinstance(with_expression, exp.With):
        return frozenset()
    return frozenset(
        cte.alias_or_name.lower()
        for cte in with_expression.expressions
        if cte.alias_or_name
    )


def _contains_company_id_reference(expression: exp.Expression) -> bool:
    return any(column.name.lower() == "company_id" for column in expression.find_all(exp.Column))


def _dangerous_function_error(expression: exp.Expression) -> str | None:
    for function in expression.find_all(exp.Func):
        function_name = (function.name or function.sql_name()).lower()
        if function_name in DANGEROUS_FUNCTIONS:
            return "dangerous_function_rejected"
    return None


def _guardrail_rejected(sql: str, error_category: str, error_message: str) -> GuardrailResult:
    return GuardrailResult(
        allowed=False,
        sql_executed=None,
        sql_hash=hash_sql(sql),
        guardrail_flags=(error_category,),
        error_category=error_category,
        error_message=error_message,
    )


def _non_select_error_category(sql: str) -> str:
    stripped = sql.lstrip().lower()
    if stripped.startswith(WRITE_OPERATION_PREFIXES):
        return "write_operation_rejected"
    return "non_select_rejected"
