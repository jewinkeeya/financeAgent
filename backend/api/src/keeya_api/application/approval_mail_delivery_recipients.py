from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import Select, select
from sqlalchemy.engine import Connection

from keeya_api.application.approval_mail_delivery_config import nullable_str
from keeya_api.infra.database import get_engine
from migrations.schema import user_company_access, users


def load_receiver_email_map(*, company_id: str, receiver_ids: Sequence[str]) -> dict[str, str]:
    """把审批通知 receiver(user_id) 解析为公司成员邮箱。"""

    if not receiver_ids:
        return {}
    with get_engine().begin() as connection:
        return load_receiver_email_map_in_connection(
            connection=connection,
            company_id=company_id,
            receiver_ids=receiver_ids,
        )


def load_receiver_email_map_in_connection(
    *,
    connection: Connection,
    company_id: str,
    receiver_ids: Sequence[str],
) -> dict[str, str]:
    """在指定事务中解析收件邮箱，供 facade 和测试复用。"""

    unique_receiver_ids = tuple(sorted(set(receiver_ids)))
    if not unique_receiver_ids:
        return {}

    # 中文注释：审批通知计划中的 receiver 是 Keeya 内部 user_id。
    # 邮箱必须从当前 company 访问关系解析，不能信任上游自由传入的外部地址。
    statement: Select[tuple[object, ...]] = (
        select(user_company_access.c.user_id, users.c.email)
        .join(users, users.c.id == user_company_access.c.user_id)
        .where(
            user_company_access.c.company_id == company_id,
            user_company_access.c.user_id.in_(unique_receiver_ids),
        )
    )
    rows = connection.execute(statement).mappings().all()
    output: dict[str, str] = {}
    for row in rows:
        user_id = nullable_str(row.get("user_id"))
        email = nullable_str(row.get("email"))
        if user_id is None or email is None:
            continue
        output[user_id] = email
    return output
