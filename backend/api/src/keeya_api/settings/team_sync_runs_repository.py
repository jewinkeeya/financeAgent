"""Teams 同步运行记录页专用的只读查询。"""

from __future__ import annotations

from sqlalchemy import Select, select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import team_sync_runs


def list_team_sync_runs(
    *,
    connection: Connection,
    company_id: str,
) -> list[RowMapping]:
    """返回当前企业的 Teams 同步运行历史。

    中文注释：
    运行记录页的主真相源只有 `team_sync_runs`。这里刻意不 join 绑定诊断或成员表，
    避免把“同步运行历史”与“成员绑定健康态”重新揉成一份折叠视图，导致页面职责倒退。
    排序固定为 `started_at DESC, id DESC`，这样同一时刻写入的记录也能稳定返回最近一条。
    """

    statement: Select[tuple[object, ...]] = (
        select(team_sync_runs)
        .where(team_sync_runs.c.company_id == company_id)
        .order_by(team_sync_runs.c.started_at.desc(), team_sync_runs.c.id.desc())
    )
    return list(connection.execute(statement).mappings().all())
