from __future__ import annotations

import shlex
from os import environ
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from migrations.db_config import resolve_database_url
from migrations.schema import (
    bank_accounts,
    classifications,
    companies,
    company_accounting_profiles,
    sessions,
    transactions,
    user_company_access,
    users,
)

# 该文件是“PostgreSQL 报表测试数据准备/清理”专用入口。
# 修改入口统一放在这里：
# 1) 若要调整“手动插入参数（企业类型/报表制度/是否插账本分录）”，
#    只改 `test_prepare_report_data` 里的局部变量；
# 2) 若要调整“插入的具体种子数据内容”，
#    改 `_insert_core_rows` / `_insert_journal_rows` / `_insert_ledger_rows`；
# 3) 若要调整“删除范围”，改 `_cleanup_in_connection`。
# 这组常量用于把报表测试数据和真实业务数据隔离在同一张 public 表中。
# 关键策略是“固定测试专用主键 + 每次测试前清理再插入 + 每次测试后再次清理”，
# 避免污染真实行，也避免并发或重跑时残留脏数据影响断言。
TEST_COMPANY_ID = "company_reporting_api_test"
TEST_FINANCE_USER_ID = "user_reporting_finance_test"
TEST_EMPLOYEE_USER_ID = "user_reporting_employee_test"
TEST_REVIEWER_ID = "reviewer_reporting_test@example.com"
TEST_FINANCE_SESSION_ID = "web:desktop:reporting-finance-test-session"
TEST_EMPLOYEE_SESSION_ID = "web:desktop:reporting-employee-test-session"
TEST_REVIEWER_SESSION_ID = "share:report:reporting-reviewer-test-session"
TEST_BANK_ACCOUNT_ID = "bank_reporting_test_1"
TEST_TXN_REVENUE_ID = "txn_reporting_revenue_1"
TEST_TXN_EXPENSE_ID = "txn_reporting_expense_1"
TEST_CLASSIFICATION_REVENUE_ID = "classification_reporting_revenue_1"
TEST_CLASSIFICATION_EXPENSE_ID = "classification_reporting_expense_1"
TEST_JE_REVENUE_ID = "je_reporting_revenue_1"
TEST_JE_EXPENSE_ID = "je_reporting_expense_1"
TEST_JL_REVENUE_BANK_ID = "jl_reporting_revenue_bank"
TEST_JL_REVENUE_SALES_ID = "jl_reporting_revenue_sales"
TEST_JL_EXPENSE_COST_ID = "jl_reporting_expense_cost"
TEST_JL_EXPENSE_BANK_ID = "jl_reporting_expense_bank"
TEST_LEDGER_706_ID = "ledger_reporting_706_2026_01"
TEST_LEDGER_606_ID = "ledger_reporting_606_2026_01"
TEST_LEDGER_512_ID = "ledger_reporting_512_2026_01"

_REPORT_TEST_DATABASE_URL_ENV = "KEEYA_REPORT_TEST_DATABASE_URL"
_BACKEND_ENV_FILE_ENV = "KEEYA_ENV_FILE"
_DEFAULT_BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
_DATABASE_ENV_KEYS = (
    "KEEYA_DATABASE_URL",
    "KEEYA_DB_DRIVER",
    "KEEYA_DB_HOST",
    "KEEYA_DB_PORT",
    "KEEYA_DB_NAME",
    "KEEYA_DB_USER",
    "KEEYA_DB_PASSWORD",
)


def resolve_public_reporting_database_url() -> str:
    """解析报表测试使用的 PostgreSQL 连接串。"""
    _ensure_database_env_loaded_from_backend_env()
    explicit_url = environ.get(_REPORT_TEST_DATABASE_URL_ENV, "").strip()
    if explicit_url:
        database_url = explicit_url
    else:
        try:
            database_url = resolve_database_url(environ, None)
        except ValueError as exc:
            raise RuntimeError(
                "reporting public-table tests require database env; "
                f"set {_REPORT_TEST_DATABASE_URL_ENV}/KEEYA_DATABASE_URL or "
                f"configure {_DEFAULT_BACKEND_ENV_FILE}"
            ) from exc
    if not database_url.startswith(("postgresql://", "postgresql+")):
        raise RuntimeError(
            "reporting public-table tests require PostgreSQL; "
            f"got {_REPORT_TEST_DATABASE_URL_ENV}={database_url!r}"
        )
    return database_url


def _ensure_database_env_loaded_from_backend_env() -> None:
    # `pytest` 直接运行时不会像 `backend/scripts/with_env.sh` 一样自动 source backend/.env。
    # 这里做“仅数据库键”的兜底加载：当进程里没有 DB 配置时，从 backend/.env 读取并注入，
    # 让报表测试默认复用仓库中已配置的远程 PostgreSQL 连接，而不是要求每次手工 export。
    if environ.get(_REPORT_TEST_DATABASE_URL_ENV, "").strip():
        return
    if _has_runtime_database_env():
        return

    configured_env_file = environ.get(_BACKEND_ENV_FILE_ENV, "").strip()
    env_file = Path(configured_env_file) if configured_env_file else _DEFAULT_BACKEND_ENV_FILE
    if not env_file.exists():
        return

    for key, value in _parse_shell_env_assignments(env_file.read_text(encoding="utf-8")).items():
        if key in _DATABASE_ENV_KEYS and not environ.get(key):
            environ[key] = value


def _has_runtime_database_env() -> bool:
    if environ.get("KEEYA_DATABASE_URL", "").strip():
        return True
    return any(
        environ.get(key, "").strip()
        for key in (
            "KEEYA_DB_HOST",
            "KEEYA_DB_PORT",
            "KEEYA_DB_NAME",
            "KEEYA_DB_USER",
            "KEEYA_DB_PASSWORD",
        )
    )


def _parse_shell_env_assignments(raw_text: str) -> dict[str, str]:
    # backend/.env 使用 shell 写法（支持 `export KEY=value` 与引号）。
    # 这里复用与项目 env 规范一致的 shlex 解析方式，只取赋值项并忽略注释/空行。
    parsed: dict[str, str] = {}
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        tokens = shlex.split(stripped, comments=False, posix=True)
        if not tokens:
            continue

        assignment = tokens[1] if tokens[0] == "export" and len(tokens) > 1 else tokens[0]
        key, separator, value = assignment.partition("=")
        if separator and key:
            parsed[key] = value
    return parsed


def _force_public_search_path(connection: Connection) -> None:
    # 报表测试明确要求操作 public 表。运行时连接池可能复用被改过 search_path 的连接，
    # 这里在每次造数/清理前强制切回 public，避免命中其他 schema 的同名表。
    connection.execute(text("SET search_path TO public"))


def has_legacy_public_ledger_journal_schema(connection: Connection) -> bool:
    """判断 public 表是否为 legacy 字段命名（`*_eur`、`entry_id`）。"""
    return _table_has_column(
        connection=connection,
        table_name="ledger_account_balances",
        column_name="period_credit_eur",
    ) and _table_has_column(
        connection=connection,
        table_name="journal_entries",
        column_name="entry_id",
    )


def _insert_report_test_data_into_public(
    *,
    enterprise_type: str | None,
    report_regime: str,
    include_ledger: bool,
    include_journal: bool,
) -> str:
    """向 PostgreSQL public 表插入报表测试数据（内部函数）。"""
    # 该函数是“插入测试数据”的统一入口：
    # - 在同一事务里先调用 cleanup，保证幂等重跑不残留脏数据；
    # - 再插入公司、用户、会话、交易、分类，以及按开关插入 ledger/journal。
    # 插入表清单（public schema）：
    # 1) 必插：
    #    - companies（公司主数据）
    #    - users（用户主数据）
    #    - user_company_access（公司-用户访问关系与角色）
    #    - sessions（登录会话/鉴权会话）
    #    - company_accounting_profiles（公司会计制度档案）
    #    - bank_accounts（公司银行账户）
    #    - pcg_categories（法国会计科目表基础字典）
    #    - transactions（银行交易流水）
    #    - classifications（交易分类结果，报表 fallback 数据源）
    # 2) include_journal=True 时尝试插入：
    #    - journal_entries（总账分录头）
    #    - journal_lines（总账分录行）
    #    （legacy public 结构会因 posting 外键约束跳过 journal 插入）；
    # 3) include_ledger=True 时插入：
    #    - ledger_account_balances（总账科目期间余额，报表优先数据源）。
    # 该函数仅供本文件“手动造数测试方法”复用，避免插入逻辑重复维护。
    database_url = resolve_public_reporting_database_url()
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            _force_public_search_path(connection)
            _cleanup_in_connection(connection)
            _insert_core_rows(
                connection=connection,
                enterprise_type=enterprise_type,
                report_regime=report_regime,
            )
            if include_journal:
                _insert_journal_rows(connection=connection)
            if include_ledger:
                _insert_ledger_rows(connection=connection)
    finally:
        engine.dispose()
    return database_url


def _clear_report_test_data_from_public(*, connection: Connection | None = None) -> None:
    """清理 PostgreSQL public 表中的报表测试数据（内部函数）。"""
    # 该函数仅供本文件“手动清理测试方法”与内部插入流程复用。
    if connection is not None:
        _force_public_search_path(connection)
        _cleanup_in_connection(connection)
        return
    engine = create_engine(resolve_public_reporting_database_url())
    try:
        with engine.begin() as owned_connection:
            _force_public_search_path(owned_connection)
            _cleanup_in_connection(owned_connection)
    finally:
        engine.dispose()


def test_prepare_report_data() -> None:
    """可直接执行：向 PostgreSQL public 表插入报表测试数据。"""
    # 这是“手动造数”的测试入口，改参数时直接改下面局部变量即可，不再依赖环境变量。
    # 局部变量可选值说明：
    # 1) enterprise_type: "micro" | "petite" | "moyenne" | "grande" | None
    #    - None 表示写入空 enterprise_type，用于测试模板 fallback 分支；
    # 2) report_regime: "base" | "abrege"；
    # 3) include_ledger: True | False（是否插入 ledger_account_balances）；
    # 4) include_journal: True | False（是否插入 journal_entries/journal_lines）。
    enterprise_type: str | None = "petite"
    report_regime = "base"
    include_ledger = True
    include_journal = True

    if enterprise_type not in {"micro", "petite", "moyenne", "grande", None}:
        raise RuntimeError(
            "enterprise_type 仅支持 micro/petite/moyenne/grande/None，"
            f"当前值: {enterprise_type}"
        )
    if report_regime not in {"base", "abrege"}:
        raise RuntimeError(f"report_regime 仅支持 base/abrege，当前值: {report_regime}")
    # 插入目标表（public schema）完整清单：
    # - 必插：
    #   companies（公司主数据）
    #   users（用户主数据）
    #   user_company_access（公司-用户访问关系与角色）
    #   sessions（登录会话/鉴权会话）
    #   company_accounting_profiles（公司会计制度档案）
    #   bank_accounts（公司银行账户）
    #   pcg_categories（法国会计科目表基础字典）
    #   transactions（银行交易流水）
    #   classifications（交易分类结果，报表 fallback 数据源）
    # - 条件插入：
    #   include_journal=True -> journal_entries（总账分录头）、journal_lines（总账分录行）
    #   include_ledger=True  -> ledger_account_balances（总账科目期间余额）
    # 第一步：执行统一插入流程（内部会先清理旧种子，再插入新种子，保证幂等）。
    database_url = _insert_report_test_data_into_public(
        enterprise_type=enterprise_type,
        report_regime=report_regime,
        include_ledger=include_ledger,
        include_journal=include_journal,
    )

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            _force_public_search_path(connection)
            # 第二步：用最小集合断言“关键种子确实入库”，避免只执行 SQL 但没生效。
            company_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM companies
                        WHERE id = :company_id
                        """
                    ),
                    {"company_id": TEST_COMPANY_ID},
                ).scalar_one()
                or 0
            )
            session_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM sessions
                        WHERE id IN (
                            :finance_session_id,
                            :employee_session_id,
                            :reviewer_session_id
                        )
                        """
                    ),
                    {
                        "finance_session_id": TEST_FINANCE_SESSION_ID,
                        "employee_session_id": TEST_EMPLOYEE_SESSION_ID,
                        "reviewer_session_id": TEST_REVIEWER_SESSION_ID,
                    },
                ).scalar_one()
                or 0
            )
            classification_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM classifications
                        WHERE id IN (:revenue_id, :expense_id)
                        """
                    ),
                    {
                        "revenue_id": TEST_CLASSIFICATION_REVENUE_ID,
                        "expense_id": TEST_CLASSIFICATION_EXPENSE_ID,
                    },
                ).scalar_one()
                or 0
            )
            assert company_count == 1
            assert session_count == 3
            assert classification_count == 2

            if include_ledger:
                # 只有在 include_ledger=True 时才要求账本余额行存在。
                ledger_count = int(
                    connection.execute(
                        text(
                            """
                            SELECT COUNT(*) AS row_count
                            FROM ledger_account_balances
                            WHERE company_id = :company_id
                            """
                        ),
                        {"company_id": TEST_COMPANY_ID},
                    ).scalar_one()
                    or 0
                )
                assert ledger_count >= 1

            if include_journal and (not has_legacy_public_ledger_journal_schema(connection)):
                # legacy 结构会跳过 journal 插入；modern 结构下才断言 journal 结果。
                journal_count = int(
                    connection.execute(
                        text(
                            """
                            SELECT COUNT(*) AS row_count
                            FROM journal_entries
                            WHERE id IN (:revenue_id, :expense_id)
                            """
                        ),
                        {
                            "revenue_id": TEST_JE_REVENUE_ID,
                            "expense_id": TEST_JE_EXPENSE_ID,
                        },
                    ).scalar_one()
                    or 0
                )
                assert journal_count == 2
    finally:
        engine.dispose()


def test_clear_report_data() -> None:
    """可直接执行：清理 PostgreSQL public 表中的报表测试数据。"""
    # 这是“手动清数”的测试入口，设计目标是你可以单独执行它做收尾：
    # 1) 固定调用 `clear_report_test_data`，保证删除范围与自动 fixture 完全一致；
    # 2) 执行后验证关键测试主键都已不存在，避免误以为清理成功但仍有残留。
    # 第一步：先执行统一清理流程（按外键依赖顺序删除）。
    _clear_report_test_data_from_public()
    database_url = resolve_public_reporting_database_url()
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            _force_public_search_path(connection)
            # 第二步：断言关键测试主键都清空，确认这次清理没有残留。
            company_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM companies
                        WHERE id = :company_id
                        """
                    ),
                    {"company_id": TEST_COMPANY_ID},
                ).scalar_one()
                or 0
            )
            session_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM sessions
                        WHERE id IN (
                            :finance_session_id,
                            :employee_session_id,
                            :reviewer_session_id
                        )
                        """
                    ),
                    {
                        "finance_session_id": TEST_FINANCE_SESSION_ID,
                        "employee_session_id": TEST_EMPLOYEE_SESSION_ID,
                        "reviewer_session_id": TEST_REVIEWER_SESSION_ID,
                    },
                ).scalar_one()
                or 0
            )
            transaction_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM transactions
                        WHERE id IN (:revenue_id, :expense_id)
                        """
                    ),
                    {
                        "revenue_id": TEST_TXN_REVENUE_ID,
                        "expense_id": TEST_TXN_EXPENSE_ID,
                    },
                ).scalar_one()
                or 0
            )
            classification_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM classifications
                        WHERE id IN (:revenue_id, :expense_id)
                        """
                    ),
                    {
                        "revenue_id": TEST_CLASSIFICATION_REVENUE_ID,
                        "expense_id": TEST_CLASSIFICATION_EXPENSE_ID,
                    },
                ).scalar_one()
                or 0
            )
            ledger_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM ledger_account_balances
                        WHERE company_id = :company_id
                        """
                    ),
                    {"company_id": TEST_COMPANY_ID},
                ).scalar_one()
                or 0
            )
            journal_count = int(
                connection.execute(
                    text(
                        """
                        SELECT COUNT(*) AS row_count
                        FROM journal_entries
                        WHERE company_id = :company_id
                        """
                    ),
                    {"company_id": TEST_COMPANY_ID},
                ).scalar_one()
                or 0
            )
            assert company_count == 0
            assert session_count == 0
            assert transaction_count == 0
            assert classification_count == 0
            assert ledger_count == 0
            assert journal_count == 0
    finally:
        engine.dispose()


def patch_reporting_resolution_for_public_tables(monkeypatch: Any) -> None:
    """把报表 source 读取逻辑补成“同时兼容 modern/legacy public 字段”。"""

    def _list_ledger_rows_for_period(
        connection: Connection,
        *,
        company_id: str,
        period_key: str,
    ) -> list[dict[str, object]]:
        if has_legacy_public_ledger_journal_schema(connection):
            rows = connection.execute(
                text(
                    """
                    SELECT
                        company_id,
                        fiscal_year,
                        period_key,
                        pcg_code,
                        CAST(opening_debit_eur AS BIGINT) AS opening_debit_minor,
                        CAST(opening_credit_eur AS BIGINT) AS opening_credit_minor,
                        CAST(period_debit_eur AS BIGINT) AS period_debit_minor,
                        CAST(period_credit_eur AS BIGINT) AS period_credit_minor,
                        CAST(closing_debit_eur AS BIGINT) AS closing_debit_minor,
                        CAST(closing_credit_eur AS BIGINT) AS closing_credit_minor
                    FROM ledger_account_balances
                    WHERE company_id = :company_id AND period_key = :period_key
                    """
                ),
                {"company_id": company_id, "period_key": period_key},
            ).mappings().all()
            return [dict(row) for row in rows]
        rows = connection.execute(
            text(
                """
                SELECT
                    company_id,
                    fiscal_year,
                    period_key,
                    pcg_code,
                    opening_debit_minor,
                    opening_credit_minor,
                    period_debit_minor,
                    period_credit_minor,
                    closing_debit_minor,
                    closing_credit_minor
                FROM ledger_account_balances
                WHERE company_id = :company_id AND period_key = :period_key
                """
            ),
            {"company_id": company_id, "period_key": period_key},
        ).mappings().all()
        return [dict(row) for row in rows]

    def _list_posted_journal_rows_through_period_end(
        connection: Connection,
        *,
        company_id: str,
        period_to: Any,
    ) -> list[dict[str, object]]:
        cutoff_date = period_to.date() if hasattr(period_to, "date") else period_to
        if has_legacy_public_ledger_journal_schema(connection):
            rows = connection.execute(
                text(
                    """
                    SELECT
                        CAST(je.entry_id AS TEXT) AS entry_id,
                        je.entry_date,
                        jl.pcg_code,
                        CAST(jl.debit_amount_eur AS BIGINT) AS debit_amount_minor,
                        CAST(jl.credit_amount_eur AS BIGINT) AS credit_amount_minor
                    FROM journal_lines jl
                    JOIN journal_entries je ON jl.entry_id = je.entry_id
                    WHERE
                        je.company_id = :company_id
                        AND je.status = 'posted'
                        AND je.entry_date <= :cutoff_date
                    ORDER BY je.entry_date ASC, jl.line_no ASC
                    """
                ),
                {"company_id": company_id, "cutoff_date": cutoff_date},
            ).mappings().all()
            return [dict(row) for row in rows]
        rows = connection.execute(
            text(
                """
                SELECT
                    je.id AS entry_id,
                    je.entry_date,
                    jl.pcg_code,
                    jl.debit_amount_minor,
                    jl.credit_amount_minor
                FROM journal_lines jl
                JOIN journal_entries je ON jl.entry_id = je.id
                WHERE
                    je.company_id = :company_id
                    AND je.status = 'posted'
                    AND je.entry_date <= :cutoff_date
                ORDER BY je.entry_date ASC, jl.line_no ASC
                """
            ),
            {"company_id": company_id, "cutoff_date": cutoff_date},
        ).mappings().all()
        return [dict(row) for row in rows]

    def _count_pending_postings_for_period(
        connection: Connection,
        *,
        company_id: str,
        period_from: Any,
        period_to: Any,
    ) -> int:
        from_date = period_from.date() if hasattr(period_from, "date") else period_from
        to_date = period_to.date() if hasattr(period_to, "date") else period_to
        if has_legacy_public_ledger_journal_schema(connection):
            value = connection.execute(
                text(
                    """
                    SELECT COUNT(entry_id) AS pending_count
                    FROM journal_entries
                    WHERE
                        company_id = :company_id
                        AND entry_date >= :from_date
                        AND entry_date <= :to_date
                        AND status IN ('draft', 'pending_posting')
                    """
                ),
                {
                    "company_id": company_id,
                    "from_date": from_date,
                    "to_date": to_date,
                },
            ).scalar_one()
            return int(value or 0)
        value = connection.execute(
            text(
                """
                SELECT COUNT(id) AS pending_count
                FROM journal_entries
                WHERE
                    company_id = :company_id
                    AND entry_date >= :from_date
                    AND entry_date <= :to_date
                    AND status IN ('draft', 'pending_posting')
                """
            ),
            {
                "company_id": company_id,
                "from_date": from_date,
                "to_date": to_date,
            },
        ).scalar_one()
        return int(value or 0)

    monkeypatch.setattr(
        "keeya_api.application.reporting_resolution_service.list_ledger_rows_for_period",
        _list_ledger_rows_for_period,
    )
    monkeypatch.setattr(
        "keeya_api.application.reporting_resolution_service.list_posted_journal_rows_through_period_end",
        _list_posted_journal_rows_through_period_end,
    )
    monkeypatch.setattr(
        "keeya_api.application.reporting_resolution_service.count_pending_postings_for_period",
        _count_pending_postings_for_period,
    )


def patch_auth_membership_resolution_for_public_tables(monkeypatch: Any) -> None:
    """兼容 public 表列差异，保证鉴权查询可在 user_company_access 稳定运行。"""

    def _load_user_company_access_in_connection(
        *,
        connection: Connection,
        company_id: str,
        user_id: str,
    ) -> dict[str, object] | None:
        if _table_has_column(
            connection=connection,
            table_name="user_company_access",
            column_name="granted_at",
        ):
            row = connection.execute(
                text(
                    """
                    SELECT
                        id,
                        company_id,
                        user_id,
                        role,
                        invited_by,
                        granted_at
                    FROM user_company_access
                    WHERE company_id = :company_id AND user_id = :user_id
                    LIMIT 1
                    """
                ),
                {"company_id": company_id, "user_id": user_id},
            ).mappings().one_or_none()
            return dict(row) if row is not None else None

        # 少数 public 测试库可能已建 user_company_access，但还没迁移 granted_at。
        # 运行时鉴权只依赖 role；这里返回同形态 dict，避免真实库列漂移影响报表链路测试。
        row = connection.execute(
            text(
                """
                SELECT
                    id,
                    company_id,
                    user_id,
                    role
                FROM user_company_access
                WHERE company_id = :company_id AND user_id = :user_id
                LIMIT 1
                """
            ),
            {"company_id": company_id, "user_id": user_id},
        ).mappings().one_or_none()
        if row is None:
            return None
        payload = dict(row)
        payload["invited_by"] = None
        payload["granted_at"] = None
        return payload

    def _load_user_company_access(company_id: str, user_id: str) -> dict[str, object] | None:
        from keeya_api.infra.database import get_engine

        engine = get_engine()
        with engine.begin() as connection:
            return _load_user_company_access_in_connection(
                connection=connection,
                company_id=company_id,
                user_id=user_id,
            )

    monkeypatch.setattr(
        "keeya_api.auth.repository.load_user_company_access_in_connection",
        _load_user_company_access_in_connection,
    )
    monkeypatch.setattr(
        "keeya_api.auth.repository.load_user_company_access",
        _load_user_company_access,
    )
    monkeypatch.setattr(
        "keeya_api.auth.service.load_user_company_access",
        _load_user_company_access,
    )


def update_revenue_ledger_credit_minor(
    connection: Connection,
    *,
    amount_minor: int,
) -> None:
    """兼容更新 revenue ledger 金额（测试用例里用于验证 artifact 快照不可变）。"""
    if has_legacy_public_ledger_journal_schema(connection):
        connection.execute(
            text(
                """
                UPDATE ledger_account_balances
                SET
                    period_credit_eur = :amount_minor,
                    closing_credit_eur = :amount_minor
                WHERE
                    company_id = :company_id
                    AND period_key = '2026-01'
                    AND pcg_code = '706'
                """
            ),
            {"amount_minor": amount_minor, "company_id": TEST_COMPANY_ID},
        )
        return
    connection.execute(
        text(
            """
            UPDATE ledger_account_balances
            SET
                period_credit_minor = :amount_minor,
                closing_credit_minor = :amount_minor
            WHERE id = :ledger_id
            """
        ),
        {"amount_minor": amount_minor, "ledger_id": TEST_LEDGER_706_ID},
    )


def _cleanup_in_connection(connection: Connection) -> None:
    # 这里集中定义“按依赖顺序删除测试数据”的 SQL，防止外键约束报错。
    # 删除顺序遵循“子表 -> 父表”，并同时兼容 modern/legacy 两套 public 字段。
    legacy_schema = has_legacy_public_ledger_journal_schema(connection)

    connection.execute(
        text(
            """
            DELETE FROM export_files
            WHERE company_id = :company_id
            """
        ),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text(
            """
            DELETE FROM report_files
            WHERE version_id IN (
                SELECT id FROM report_versions
                WHERE artifact_id IN (
                    SELECT id FROM report_artifacts WHERE company_id = :company_id
                )
            )
            """
        ),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text(
            """
            DELETE FROM report_versions
            WHERE artifact_id IN (
                SELECT id FROM report_artifacts WHERE company_id = :company_id
            )
            """
        ),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text("DELETE FROM report_snapshots WHERE company_id = :company_id"),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text("DELETE FROM report_artifacts WHERE company_id = :company_id"),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text(
            """
            DELETE FROM job_check_results
            WHERE job_id IN (SELECT id FROM jobs WHERE company_id = :company_id)
            """
        ),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text(
            """
            DELETE FROM job_items
            WHERE job_id IN (SELECT id FROM jobs WHERE company_id = :company_id)
            """
        ),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text("DELETE FROM notifications WHERE company_id = :company_id"),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text("DELETE FROM audit_logs WHERE company_id = :company_id"),
        {"company_id": TEST_COMPANY_ID},
    )
    connection.execute(
        text("DELETE FROM jobs WHERE company_id = :company_id"),
        {"company_id": TEST_COMPANY_ID},
    )

    if legacy_schema:
        connection.execute(
            text(
                """
                DELETE FROM journal_lines
                WHERE entry_id IN (
                    SELECT entry_id FROM journal_entries WHERE company_id = :company_id
                )
                """
            ),
            {"company_id": TEST_COMPANY_ID},
        )
        connection.execute(
            text("DELETE FROM journal_entries WHERE company_id = :company_id"),
            {"company_id": TEST_COMPANY_ID},
        )
        connection.execute(
            text("DELETE FROM ledger_account_balances WHERE company_id = :company_id"),
            {"company_id": TEST_COMPANY_ID},
        )
    else:
        connection.execute(
            text(
                """
                DELETE FROM journal_lines
                WHERE id IN (
                    :jl_revenue_bank,
                    :jl_revenue_sales,
                    :jl_expense_cost,
                    :jl_expense_bank
                )
                """
            ),
            {
                "jl_revenue_bank": TEST_JL_REVENUE_BANK_ID,
                "jl_revenue_sales": TEST_JL_REVENUE_SALES_ID,
                "jl_expense_cost": TEST_JL_EXPENSE_COST_ID,
                "jl_expense_bank": TEST_JL_EXPENSE_BANK_ID,
            },
        )
        connection.execute(
            text(
                """
                DELETE FROM journal_entries
                WHERE id IN (:je_revenue_id, :je_expense_id)
                """
            ),
            {
                "je_revenue_id": TEST_JE_REVENUE_ID,
                "je_expense_id": TEST_JE_EXPENSE_ID,
            },
        )
        connection.execute(
            text(
                """
                DELETE FROM ledger_account_balances
                WHERE id IN (:ledger_706, :ledger_606, :ledger_512)
                """
            ),
            {
                "ledger_706": TEST_LEDGER_706_ID,
                "ledger_606": TEST_LEDGER_606_ID,
                "ledger_512": TEST_LEDGER_512_ID,
            },
        )

    connection.execute(
        classifications.delete().where(
            classifications.c.id.in_(
                (TEST_CLASSIFICATION_REVENUE_ID, TEST_CLASSIFICATION_EXPENSE_ID)
            )
        )
    )
    connection.execute(
        transactions.delete().where(
            transactions.c.id.in_((TEST_TXN_REVENUE_ID, TEST_TXN_EXPENSE_ID))
        )
    )
    connection.execute(
        bank_accounts.delete().where(bank_accounts.c.id == TEST_BANK_ACCOUNT_ID)
    )
    connection.execute(
        company_accounting_profiles.delete().where(
            company_accounting_profiles.c.company_id == TEST_COMPANY_ID
        )
    )
    connection.execute(
        sessions.delete().where(
            sessions.c.id.in_(
                (
                    TEST_FINANCE_SESSION_ID,
                    TEST_EMPLOYEE_SESSION_ID,
                    TEST_REVIEWER_SESSION_ID,
                )
            )
        )
    )
    connection.execute(
        user_company_access.delete().where(
            user_company_access.c.id.in_(("access_finance_test_1", "access_employee_test_1"))
        )
    )
    connection.execute(
        users.delete().where(
            users.c.id.in_(
                (TEST_FINANCE_USER_ID, TEST_EMPLOYEE_USER_ID)
            )
        )
    )
    connection.execute(
        companies.delete().where(companies.c.id == TEST_COMPANY_ID)
    )


def _insert_core_rows(
    *,
    connection: Connection,
    enterprise_type: str | None,
    report_regime: str,
) -> None:
    connection.execute(
        companies.insert().values(
            id=TEST_COMPANY_ID,
            name="Reporting API Test Company",
        )
    )
    connection.execute(
        users.insert(),
        [
            {"id": TEST_FINANCE_USER_ID, "email": "reporting-finance-test@example.com"},
            {"id": TEST_EMPLOYEE_USER_ID, "email": "reporting-employee-test@example.com"},
        ],
    )
    # 角色体系已经统一到 canonical 值（owner/finance/employee/...），
    # 报表测试造数必须写入当前角色真相表，避免旧 memberships 口径污染鉴权链路。
    connection.execute(
        user_company_access.insert(),
        [
            {
                "id": "access_finance_test_1",
                "company_id": TEST_COMPANY_ID,
                "user_id": TEST_FINANCE_USER_ID,
                "role": "finance",
            },
            {
                "id": "access_employee_test_1",
                "company_id": TEST_COMPANY_ID,
                "user_id": TEST_EMPLOYEE_USER_ID,
                "role": "employee",
            },
        ],
    )
    connection.execute(
        sessions.insert(),
        [
            {
                "id": TEST_FINANCE_SESSION_ID,
                "company_id": TEST_COMPANY_ID,
                "actor_id": TEST_FINANCE_USER_ID,
                "actor_type": "user",
                "channel": "desktop",
            },
            {
                "id": TEST_EMPLOYEE_SESSION_ID,
                "company_id": TEST_COMPANY_ID,
                "actor_id": TEST_EMPLOYEE_USER_ID,
                "actor_type": "user",
                "channel": "desktop",
            },
            {
                "id": TEST_REVIEWER_SESSION_ID,
                "company_id": TEST_COMPANY_ID,
                "actor_id": TEST_REVIEWER_ID,
                "actor_type": "reviewer",
                "channel": "share",
                "share_scope": {
                    "share_link_id": "share-link-test-1",
                    "scope_code": "report_detail",
                    "permissions": ["task.view_self"],
                    "resource_ids": [],
                },
            },
        ],
    )
    if _column_is_date(
        connection=connection,
        table_name="company_accounting_profiles",
        column_name="fiscal_year_start",
    ):
        # 当 public 表是 legacy 版本时，`fiscal_year_start` 列是 `date`；
        # 这里改用原生 SQL 的 DATE 字面量，避免 SQLAlchemy 按仓库模型把参数绑定为 VARCHAR。
        connection.execute(
            text(
                """
                INSERT INTO company_accounting_profiles (
                    company_id,
                    country_code,
                    accounting_standard,
                    chart_version,
                    report_regime,
                    industry_type,
                    functional_currency,
                    fiscal_year_start,
                    is_active
                ) VALUES (
                    :company_id,
                    'FR',
                    'PCG_2026',
                    '2026.01',
                    :report_regime,
                    'generic',
                    'EUR',
                    DATE '2026-01-01',
                    TRUE
                )
                """
            ),
            {"company_id": TEST_COMPANY_ID, "report_regime": report_regime},
        )
    else:
        connection.execute(
            company_accounting_profiles.insert().values(
                company_id=TEST_COMPANY_ID,
                country_code="FR",
                accounting_standard="PCG_2026",
                chart_version="2026.01",
                report_regime=report_regime,
                industry_type="generic",
                functional_currency="EUR",
                fiscal_year_start="2026-01-01",
                is_active=True,
            )
        )
    connection.execute(
        bank_accounts.insert().values(
            id=TEST_BANK_ACCOUNT_ID,
            company_id=TEST_COMPANY_ID,
            display_name="BNP Test Account",
            enterprise_type=enterprise_type,
        )
    )
    # `pcg_categories` 常常是全局基础数据，public 库里通常已存在同码值。
    # 这里采用 `ON CONFLICT DO NOTHING`，避免重复插入时因主键冲突导致测试失败。
    connection.execute(
        text(
            """
            INSERT INTO pcg_categories (
                pcg_code,
                pcg_class,
                label_fr,
                display_name_sme,
                display_name_fr,
                chart_version,
                industry_scope,
                allow_manual_classification,
                needs_invoice
            ) VALUES
                (
                    '706', 7, 'Prestations de services', 'Service revenue',
                    'Prestations de services', '2026.01', '["generic"]', TRUE, FALSE
                ),
                (
                    '606', 6, 'Achats non stockes', 'Operating expenses',
                    'Achats non stockes', '2026.01', '["generic"]', TRUE, FALSE
                ),
                ('512', 5, 'Banque', 'Bank', 'Banque', '2026.01', '["generic"]', TRUE, FALSE),
                (
                    '401', 4, 'Fournisseurs', 'Suppliers',
                    'Fournisseurs', '2026.01', '["generic"]', TRUE, FALSE
                ),
                ('101', 1, 'Capital', 'Capital', 'Capital', '2026.01', '["generic"]', TRUE, FALSE)
            ON CONFLICT (pcg_code) DO NOTHING
            """
        )
    )
    connection.execute(
        transactions.insert(),
        [
            {
                "id": TEST_TXN_REVENUE_ID,
                "company_id": TEST_COMPANY_ID,
                "bank_account_id": TEST_BANK_ACCOUNT_ID,
                "booked_at": "2026-01-15T00:00:00+00:00",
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
                "id": TEST_TXN_EXPENSE_ID,
                "company_id": TEST_COMPANY_ID,
                "bank_account_id": TEST_BANK_ACCOUNT_ID,
                "booked_at": "2026-01-18T00:00:00+00:00",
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
                "id": TEST_CLASSIFICATION_REVENUE_ID,
                "company_id": TEST_COMPANY_ID,
                "transaction_id": TEST_TXN_REVENUE_ID,
                "invoice_id": None,
                "pcg_code": "706",
                "pcg_name_fr": "Prestations de services",
                "pcg_name_en": "Service revenue",
                "classification_status": "auto_classified",
                "reconciliation_status": "Matched",
                "confidence": 0.99,
                "source": "preset_keyword",
                "reasoning": "deterministic revenue rule",
                "matched_rule_id": None,
                "industry_type": "generic",
                "created_by": TEST_FINANCE_USER_ID,
                "version_no": 1,
                "status": "auto_classified",
            },
            {
                "id": TEST_CLASSIFICATION_EXPENSE_ID,
                "company_id": TEST_COMPANY_ID,
                "transaction_id": TEST_TXN_EXPENSE_ID,
                "invoice_id": None,
                "pcg_code": "606",
                "pcg_name_fr": "Achats non stockes",
                "pcg_name_en": "Operating expenses",
                "classification_status": "auto_classified",
                "reconciliation_status": "Matched",
                "confidence": 0.99,
                "source": "preset_keyword",
                "reasoning": "deterministic expense rule",
                "matched_rule_id": None,
                "industry_type": "generic",
                "created_by": TEST_FINANCE_USER_ID,
                "version_no": 1,
                "status": "auto_classified",
            },
        ],
    )


def _insert_journal_rows(*, connection: Connection) -> None:
    if has_legacy_public_ledger_journal_schema(connection):
        # legacy public `journal_entries` 依赖 `posting_batches` 外键，
        # 若不补整套 posting 领域上下文（period/batch/event），直接插入会违反外键。
        # 当前报表测试的主真相源是 ledger，因此 legacy 模式下跳过 journal 造数，
        # 避免把本测试扩展成 posting 子系统联调。
        return

    connection.execute(
        text(
            """
            INSERT INTO journal_entries (
                id,
                company_id,
                source_event_id,
                entry_no,
                entry_date,
                entry_type,
                status,
                currency,
                description,
                total_debit_minor,
                total_credit_minor,
                is_balanced,
                posted_at
            ) VALUES
                (
                    :je_revenue_id,
                    :company_id,
                    'evt_revenue_1',
                    'JE-2026-001',
                    TIMESTAMPTZ '2026-01-15 00:00:00+00',
                    'recognition',
                    'posted',
                    'EUR',
                    'Revenue recognition',
                    150000,
                    150000,
                    TRUE,
                    TIMESTAMPTZ '2026-01-15 00:00:00+00'
                ),
                (
                    :je_expense_id,
                    :company_id,
                    'evt_expense_1',
                    'JE-2026-002',
                    TIMESTAMPTZ '2026-01-18 00:00:00+00',
                    'recognition',
                    'posted',
                    'EUR',
                    'Expense recognition',
                    45000,
                    45000,
                    TRUE,
                    TIMESTAMPTZ '2026-01-18 00:00:00+00'
                )
            """
        ),
        {
            "je_revenue_id": TEST_JE_REVENUE_ID,
            "je_expense_id": TEST_JE_EXPENSE_ID,
            "company_id": TEST_COMPANY_ID,
        },
    )
    connection.execute(
        text(
            """
            INSERT INTO journal_lines (
                id,
                entry_id,
                line_no,
                pcg_code,
                debit_amount_minor,
                credit_amount_minor,
                description
            ) VALUES
                (:jl_revenue_bank, :je_revenue_id, 1, '512', 150000, 0, 'Cash in'),
                (:jl_revenue_sales, :je_revenue_id, 2, '706', 0, 150000, 'Revenue'),
                (:jl_expense_cost, :je_expense_id, 1, '606', 45000, 0, 'Expense'),
                (:jl_expense_bank, :je_expense_id, 2, '512', 0, 45000, 'Cash out')
            """
        ),
        {
            "je_revenue_id": TEST_JE_REVENUE_ID,
            "je_expense_id": TEST_JE_EXPENSE_ID,
            "jl_revenue_bank": TEST_JL_REVENUE_BANK_ID,
            "jl_revenue_sales": TEST_JL_REVENUE_SALES_ID,
            "jl_expense_cost": TEST_JL_EXPENSE_COST_ID,
            "jl_expense_bank": TEST_JL_EXPENSE_BANK_ID,
        },
    )


def _insert_ledger_rows(*, connection: Connection) -> None:
    if has_legacy_public_ledger_journal_schema(connection):
        connection.execute(
            text(
                """
                INSERT INTO ledger_account_balances (
                    balance_id,
                    company_id,
                    fiscal_year,
                    period_key,
                    pcg_code,
                    opening_debit_eur,
                    opening_credit_eur,
                    period_debit_eur,
                    period_credit_eur,
                    closing_debit_eur,
                    closing_credit_eur
                ) VALUES
                    (940000001, :company_id, 2026, '2026-01', '706', 0, 0, 0, 150000, 0, 150000),
                    (940000002, :company_id, 2026, '2026-01', '606', 0, 0, 45000, 0, 45000, 0),
                    (940000003, :company_id, 2026, '2026-01', '512', 0, 0, 150000, 45000, 105000, 0)
                """
            ),
            {"company_id": TEST_COMPANY_ID},
        )
        return

    connection.execute(
        text(
            """
            INSERT INTO ledger_account_balances (
                id,
                company_id,
                fiscal_year,
                period_key,
                pcg_code,
                opening_debit_minor,
                opening_credit_minor,
                period_debit_minor,
                period_credit_minor,
                closing_debit_minor,
                closing_credit_minor
            ) VALUES
                (:ledger_706, :company_id, 2026, '2026-01', '706', 0, 0, 0, 150000, 0, 150000),
                (:ledger_606, :company_id, 2026, '2026-01', '606', 0, 0, 45000, 0, 45000, 0),
                (:ledger_512, :company_id, 2026, '2026-01', '512', 0, 0, 150000, 45000, 105000, 0)
            """
        ),
        {
            "company_id": TEST_COMPANY_ID,
            "ledger_706": TEST_LEDGER_706_ID,
            "ledger_606": TEST_LEDGER_606_ID,
            "ledger_512": TEST_LEDGER_512_ID,
        },
    )


def _table_has_column(
    *,
    connection: Connection,
    table_name: str,
    column_name: str,
) -> bool:
    return (
        connection.execute(
            text(
                """
                SELECT 1
                FROM information_schema.columns
                WHERE
                    table_schema = 'public'
                    AND table_name = :table_name
                    AND column_name = :column_name
                LIMIT 1
                """
            ),
            {"table_name": table_name, "column_name": column_name},
        ).scalar_one_or_none()
        is not None
    )


def _column_is_date(
    *,
    connection: Connection,
    table_name: str,
    column_name: str,
) -> bool:
    return (
        connection.execute(
            text(
                """
                SELECT data_type
                FROM information_schema.columns
                WHERE
                    table_schema = 'public'
                    AND table_name = :table_name
                    AND column_name = :column_name
                LIMIT 1
                """
            ),
            {"table_name": table_name, "column_name": column_name},
        ).scalar_one_or_none()
        == "date"
    )
