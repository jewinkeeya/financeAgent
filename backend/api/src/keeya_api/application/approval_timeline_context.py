"""审批详情时间线的 actor 上下文组装。

该模块只负责把后端已有的审批主状态、action log 和 users 展示名，
整理成前端可直接消费的 `step -> actor label` 轻量映射。

设计边界：
1. 不修改共享 contract，继续把结果放进 detail.workflow_context；
2. 不在这里做多语言文案，本模块只返回稳定的人名/账号标签；
3. 当前节点若只有角色责任、没有唯一 user 绑定，则交给前端做本地 role 文案兜底。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.engine import Connection, RowMapping

from migrations.schema import users


def resolve_timeline_user_labels(
    connection: Connection,
    *,
    user_ids: Sequence[str],
) -> dict[str, str]:
    """批量解析用户展示名。

    中文注释：审批时间线只需要一个稳定可读 label，不承担权限判断或角色真相源；
    因此这里复用 `users.name -> users.email -> user_id` 的降级顺序即可。
    """

    deduped_user_ids = tuple(dict.fromkeys(user_id for user_id in user_ids if user_id))
    if not deduped_user_ids:
        return {}

    rows = (
        connection.execute(
            select(
                users.c.id,
                func.coalesce(users.c.name, users.c.email).label("display_label"),
            ).where(users.c.id.in_(deduped_user_ids))
        )
        .mappings()
        .all()
    )
    return {
        str(row["id"]): str(row["display_label"])
        for row in rows
        if row.get("display_label") is not None
    }


def build_timeline_actor_labels(
    *,
    ticket: Mapping[str, object],
    action_logs: Sequence[RowMapping | Mapping[str, object]],
    applicant_label: str | None,
    user_labels_by_id: Mapping[str, str],
) -> dict[str, str]:
    """把审批 actor 投影成时间线 step -> actor label。

    中文注释：Submitted / department_review / finance_review / owner_review / finished
    这些 step 不是数据库主字段，而是详情页时间线的展示层投影。
    这里统一把 applicant 与 action log approver 归并到 step 维度，避免前端再自己猜。
    """

    labels: dict[str, str] = {}
    if applicant_label:
        labels["submitted"] = applicant_label

    ticket_status = _nullable_str(ticket.get("status")) or ""
    terminal_status = ticket_status in {"approved", "rejected", "closed"}

    for log in action_logs:
        step_key = _get_timeline_step_key_for_action_log(log)
        approver_id = _nullable_str(log.get("approver_id"))
        if approver_id is None:
            continue

        actor_label = user_labels_by_id.get(approver_id) or approver_id
        if step_key != "finished":
            labels.setdefault(step_key, actor_label)
        if terminal_status and _is_terminal_approval_decision_action(log):
            # finished 节点表示“最后业务审批结论由谁作出”，不是“谁点击了归档/关闭”。
            # 因此只让 approve/reject 决策日志覆盖终点 actor，close 日志只能影响时间线的关闭时间。
            labels["finished"] = actor_label

    return labels


def _get_timeline_step_key_for_action_log(log: RowMapping | Mapping[str, object]) -> str:
    normalized_action = (_nullable_str(log.get("action")) or "").lower()
    node_code = _nullable_str(log.get("node_code")) or ""
    if "close" in normalized_action or node_code in {"approval_completed", "closed", "archived"}:
        return "finished"
    if "submit" in normalized_action:
        return "submitted"

    if node_code in {"department_review", "finance_review", "owner_review"}:
        return node_code
    return "submitted"


def _is_terminal_approval_decision_action(log: RowMapping | Mapping[str, object]) -> bool:
    normalized_action = (_nullable_str(log.get("action")) or "").lower()
    return "approve" in normalized_action or "reject" in normalized_action


def _nullable_str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None
