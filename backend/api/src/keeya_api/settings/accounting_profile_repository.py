"""会计画像设置页持久化访问辅助。

本模块只封装 `/settings/accounting-profile` 需要的最小 SQL 读写：
1. 读取 company 主表上的兜底上下文；
2. 读取和写入 `company_accounting_profiles`；
3. 读取 `bank_accounts.enterprise_type` 形成只读诊断信息。

注意：
- 这里不做 legacy 行业归一，不拼 warning，不做权限判断；
- `enterprise_type` 仍然只是报表模板路由的只读真相源输入，不能在 repository
  层被替换成 `report_regime` 或其它 profile 字段。
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Select, select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import bank_accounts, companies, company_accounting_profiles


def load_accounting_profile_company_row(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """读取 GET/PATCH 都需要的 company 兜底上下文。"""

    statement: Select[tuple[object, ...]] = select(
        companies.c.id.label("company_id"),
        companies.c.country_code,
        companies.c.main_business_code,
    ).where(companies.c.id == company_id)
    return connection.execute(statement).mappings().one_or_none()


def load_accounting_profile_row(
    *,
    connection: Connection,
    company_id: str,
) -> RowMapping | None:
    """按公司读取单条会计画像记录。"""

    return (
        connection.execute(
            select(company_accounting_profiles).where(
                company_accounting_profiles.c.company_id == company_id
            )
        )
        .mappings()
        .one_or_none()
    )


def list_company_enterprise_types(
    *,
    connection: Connection,
    company_id: str,
) -> list[str]:
    """读取公司名下所有银行账户的 enterprise_type 去重结果。

    中文注释：
    settings 页只需要知道“缺失 / 唯一 / 冲突”这三个诊断态，因此这里返回
    归一后的字符串集合，不把 bank account 明细整行抬到 service 层，避免
    会计画像页误把账户列表当成可编辑真相源。
    """

    rows = connection.execute(
        select(bank_accounts.c.enterprise_type)
        .where(bank_accounts.c.company_id == company_id)
        .order_by(bank_accounts.c.id.asc())
    ).all()
    return sorted(
        {
            str(row[0]).strip()
            for row in rows
            if isinstance(row[0], str) and str(row[0]).strip()
        }
    )


def insert_accounting_profile_row(
    *,
    connection: Connection,
    company_id: str,
    values: Mapping[str, object],
) -> None:
    """首次写入 company_accounting_profiles。"""

    connection.execute(
        company_accounting_profiles.insert().values(
            company_id=company_id,
            **values,
        )
    )


def update_accounting_profile_row(
    *,
    connection: Connection,
    company_id: str,
    values: Mapping[str, object],
) -> None:
    """更新既有会计画像记录。"""

    connection.execute(
        company_accounting_profiles.update()
        .where(company_accounting_profiles.c.company_id == company_id)
        .values(**values)
    )
