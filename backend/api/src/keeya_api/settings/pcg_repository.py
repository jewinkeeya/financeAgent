"""PCG 设置管理持久层。

本模块只负责对 `pcg_categories` 做稳定读写，不承载字段校验和权限判断。
这样 settings router/service 维护的还是“管理面编排”，而不是把 SQL 拼装散到多处。
"""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Select, select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import pcg_categories


def list_pcg_categories_for_settings(*, connection: Connection) -> list[RowMapping]:
    """返回维护页需要的完整 PCG 主数据列表。

    这里刻意不复用分类目录接口的“只看启用 + 按企业行业过滤”逻辑，
    因为维护页要能看到停用项与全部行业项，否则就无法做真正的主数据治理。
    """

    statement: Select[tuple[object, ...]] = (
        select(pcg_categories)
        .order_by(pcg_categories.c.pcg_class.asc(), pcg_categories.c.pcg_code.asc())
    )
    return list(connection.execute(statement).mappings().all())


def load_pcg_category_for_settings(
    *,
    connection: Connection,
    pcg_code: str,
) -> RowMapping | None:
    """按主键读取一条 PCG 主数据。"""

    return (
        connection.execute(
            select(pcg_categories).where(pcg_categories.c.pcg_code == pcg_code)
        )
        .mappings()
        .one_or_none()
    )


def insert_pcg_category_for_settings(
    *,
    connection: Connection,
    values: Mapping[str, object],
) -> None:
    """插入一条新的 PCG 主数据。"""

    connection.execute(pcg_categories.insert().values(**values))


def update_pcg_category_for_settings(
    *,
    connection: Connection,
    pcg_code: str,
    values: Mapping[str, object],
) -> None:
    """更新一条已存在的 PCG 主数据。"""

    connection.execute(
        pcg_categories.update()
        .where(pcg_categories.c.pcg_code == pcg_code)
        .values(**values)
    )
