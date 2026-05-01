"""银行账户设置页持久化访问辅助。

中文注释：
这个模块只做 bank account settings 页面需要的最小 SQL 读写，把“读 bank_accounts
作为唯一真相源”和“把 company_accounting_profiles 退化成只读诊断上下文”这两条边界
固定在仓储层，避免路由或服务层自己拼 SQL 时把语义写散。
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Select, select
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import OperationalError, ProgrammingError

from keeya_api.settings.repository import MissingSettingsTableError
from migrations.schema import bank_accounts, company_accounting_profiles

BANK_ACCOUNTS_TABLE_NAME = "bank_accounts"
COMPANY_ACCOUNTING_PROFILES_TABLE_NAME = "company_accounting_profiles"


def list_bank_account_rows_for_settings(
    *,
    connection: Connection,
    company_id: str,
) -> list[RowMapping]:
    """读取当前公司可编辑的银行账户列表。

    中文注释：
    这里按公司隔离、按 display_name 排序返回完整银行账户行，页面再决定怎么展示；
    不在仓储里做前端分页或过滤，避免把 settings 页想看的“全量真相”裁掉。
    """

    try:
        statement: Select[tuple[object, ...]] = (
            select(bank_accounts)
            .where(bank_accounts.c.company_id == company_id)
            .order_by(bank_accounts.c.display_name.asc(), bank_accounts.c.id.asc())
        )
        return list(connection.execute(statement).mappings().all())
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=BANK_ACCOUNTS_TABLE_NAME,
        )
        raise


def load_bank_account_row_for_settings(
    *,
    connection: Connection,
    company_id: str,
    bank_account_id: str,
) -> RowMapping | None:
    """按 company + bank_account_id 读取一条银行账户行。"""

    try:
        return (
            connection.execute(
                select(bank_accounts).where(
                    bank_accounts.c.company_id == company_id,
                    bank_accounts.c.id == bank_account_id,
                )
            )
            .mappings()
            .one_or_none()
        )
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=BANK_ACCOUNTS_TABLE_NAME,
        )
        raise


def insert_bank_account_row_for_settings(
    *,
    connection: Connection,
    values: Mapping[str, object],
) -> None:
    """插入一条新的银行账户基础配置行。"""

    try:
        connection.execute(bank_accounts.insert().values(**values))
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=BANK_ACCOUNTS_TABLE_NAME,
        )
        raise


def update_bank_account_row_for_settings(
    *,
    connection: Connection,
    company_id: str,
    bank_account_id: str,
    values: Mapping[str, object],
) -> None:
    """按 company + bank_account_id 更新一条银行账户基础配置行。"""

    try:
        connection.execute(
            bank_accounts.update()
            .where(
                bank_accounts.c.company_id == company_id,
                bank_accounts.c.id == bank_account_id,
            )
            .values(**values)
        )
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=BANK_ACCOUNTS_TABLE_NAME,
        )
        raise


def list_bank_account_enterprise_types(
    *,
    connection: Connection,
    company_id: str,
) -> list[str]:
    """收集当前公司银行账户上已经配置过的 enterprise_type 集合。

    中文注释：
    routing summary 只需要知道“缺失 / 唯一 / 冲突”这些诊断态，不需要把账户整行
    再抬给 service 层。因此这里返回去重后的 enterprise_type 字符串集合，供上层
    复用 template route diagnostics 规则。
    """

    try:
        rows = connection.execute(
            select(bank_accounts.c.enterprise_type)
            .where(bank_accounts.c.company_id == company_id)
            .order_by(bank_accounts.c.id.asc())
        ).all()
    except (OperationalError, ProgrammingError) as exc:
        _raise_missing_settings_table_if_needed(
            exc,
            table_name=BANK_ACCOUNTS_TABLE_NAME,
        )
        raise
    return sorted(
        {
            str(row[0]).strip().lower()
            for row in rows
            if isinstance(row[0], str) and str(row[0]).strip()
        }
    )


def load_bank_account_routing_profile_row(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """读取只读路由诊断所需的 company_accounting_profiles 上下文。

    中文注释：
    这个表只承担 diagnostics 上下文，不是 bank account settings 的真相源。
    因此它缺表或缺行时都只做降级返回，不阻断 bank_accounts 主流程。
    """

    try:
        return (
            connection.execute(
                select(company_accounting_profiles).where(
                    company_accounting_profiles.c.company_id == company_id
                )
            )
            .mappings()
            .one_or_none()
        )
    except (OperationalError, ProgrammingError) as exc:
        if _is_missing_settings_table_error(
            exc,
            table_name=COMPANY_ACCOUNTING_PROFILES_TABLE_NAME,
        ):
            return None
        raise


def _raise_missing_settings_table_if_needed(
    error: OperationalError | ProgrammingError,
    *,
    table_name: str,
) -> None:
    """把不同数据库驱动的缺表错误统一映射成稳定的设置域异常。"""

    if _is_missing_settings_table_error(error, table_name=table_name):
        raise MissingSettingsTableError(table_name) from error


def _is_missing_settings_table_error(
    error: OperationalError | ProgrammingError,
    *,
    table_name: str,
) -> bool:
    """判断当前数据库异常是否只是“表还没迁移”这一类可恢复场景。"""

    error_message = str(getattr(error, "orig", error)).lower()
    missing_table_markers = (
        "does not exist",
        "undefinedtable",
        "no such table",
    )
    return table_name.lower() in error_message and any(
        marker in error_message for marker in missing_table_markers
    )
