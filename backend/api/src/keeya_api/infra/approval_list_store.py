"""审批列表 read model 查询。

本模块只服务 Approvals 列表页，不承载审批状态机写入逻辑。
之所以从 `approval_workflow_store.py` 拆出，是因为老文件已经超过单文件
1500 行治理阈值；列表新增 draft 过滤不应该继续把职责塞回超限仓储。
"""

from __future__ import annotations

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.sql.elements import ColumnElement

from migrations.schema import approval_action_logs, approval_rule_hits, approval_tickets, users

DRAFT_APPROVAL_STATUS = "draft"
SOFT_DELETED_DRAFT_APPROVAL_STATUS = "draft_deleted"


def list_approval_ticket_page(
    connection: Connection,
    *,
    actor_id: str,
    company_id: str,
    page: int,
    page_size: int,
    role: str,
    scope: str,
    search: str | None,
) -> tuple[list[RowMapping], int]:
    """读取审批列表页所需的审批单切片。

    draft 草稿是申请人提交前的私有准备对象：`all`、`submitted_by_me`
    和兼容保留的 `draft` scope 中只给当前申请人展示；正式审批对象继续按
    原来的申请人、当前节点和历史审批人规则可见。`draft_deleted` 是软删除状态，
    列表查询必须统一过滤。
    """

    latest_actions = (
        select(
            approval_action_logs.c.ticket_id,
            func.max(approval_action_logs.c.acted_at).label("latest_action_at"),
        )
        .where(approval_action_logs.c.company_id == company_id)
        .group_by(approval_action_logs.c.ticket_id)
        .subquery()
    )
    terminal_decisions = (
        select(
            approval_action_logs.c.ticket_id,
            case(
                (approval_action_logs.c.action == "approval.approve", "approved"),
                (approval_action_logs.c.action == "approval.reject", "rejected"),
                else_=None,
            ).label("terminal_decision"),
            func.row_number()
            .over(
                partition_by=approval_action_logs.c.ticket_id,
                order_by=(approval_action_logs.c.acted_at.desc(), approval_action_logs.c.id.desc()),
            )
            .label("decision_rank"),
        )
        .where(
            approval_action_logs.c.company_id == company_id,
            approval_action_logs.c.action.in_(("approval.approve", "approval.reject")),
        )
        .subquery()
    )
    rule_counts = (
        select(
            approval_rule_hits.c.ticket_id,
            func.count(approval_rule_hits.c.id).label("rule_hit_count"),
        )
        .where(approval_rule_hits.c.company_id == company_id)
        .group_by(approval_rule_hits.c.ticket_id)
        .subquery()
    )
    reviewed_by_actor = exists().where(
        approval_action_logs.c.company_id == company_id,
        approval_action_logs.c.ticket_id == approval_tickets.c.id,
        approval_action_logs.c.approver_id == actor_id,
    )
    current_node_role_match = _approval_current_node_role_clause(role=role)
    formal_requires_action = _formal_approval_requires_action_clause(
        actor_id=actor_id,
        role=role,
    )
    draft_owned_by_actor = and_(
        approval_tickets.c.status == DRAFT_APPROVAL_STATUS,
        approval_tickets.c.applicant_id == actor_id,
    )
    requires_action = or_(draft_owned_by_actor, formal_requires_action)
    conditions = [
        approval_tickets.c.company_id == company_id,
        approval_tickets.c.status != SOFT_DELETED_DRAFT_APPROVAL_STATUS,
        _approval_visibility_clause(
            actor_id=actor_id,
            current_node_role_match=current_node_role_match,
            reviewed_by_actor=reviewed_by_actor,
            role=role,
        ),
    ]
    if scope == "action_required":
        # `Needs my action` 表示已经进入正式审批/补件流程的待办；
        # 草稿虽然也可操作，但它是“我创建的”下的生命周期状态，不能和正式审批待办混在一起。
        conditions.append(formal_requires_action)
    elif scope == "submitted_by_me":
        # AI 编辑注释：Draft 只是审批单生命周期状态，不是独立的归属视角。
        # 申请人视角下，“我创建的”需要覆盖还未正式提交的草稿和已经进入审批链的正式单；
        # 页面可以继续通过 status badge 告诉用户它是 draft，而不是把 draft 做成并列 filter。
        conditions.append(approval_tickets.c.applicant_id == actor_id)
    elif scope == "reviewed_by_me":
        conditions.append(
            and_(
                approval_tickets.c.status != DRAFT_APPROVAL_STATUS,
                or_(reviewed_by_actor, current_node_role_match),
            )
        )
    elif scope == "draft":
        conditions.append(draft_owned_by_actor)

    search_condition = _approval_search_clause(search=search)
    if search_condition is not None:
        conditions.append(search_condition)

    from_clause = approval_tickets.outerjoin(
        latest_actions,
        latest_actions.c.ticket_id == approval_tickets.c.id,
    ).outerjoin(
        terminal_decisions,
        and_(
            terminal_decisions.c.ticket_id == approval_tickets.c.id,
            terminal_decisions.c.decision_rank == 1,
        ),
    ).outerjoin(rule_counts, rule_counts.c.ticket_id == approval_tickets.c.id).outerjoin(
        users,
        users.c.id == approval_tickets.c.applicant_id,
    )
    statement = (
        select(
            approval_tickets,
            func.coalesce(users.c.name, users.c.email).label("applicant_label"),
            latest_actions.c.latest_action_at,
            terminal_decisions.c.terminal_decision,
            func.coalesce(rule_counts.c.rule_hit_count, 0).label("rule_hit_count"),
            requires_action.label("requires_action"),
            reviewed_by_actor.label("has_actor_action"),
            current_node_role_match.label("current_node_role_match"),
        )
        .select_from(from_clause)
        .where(*conditions)
        .order_by(approval_tickets.c.updated_at.desc(), approval_tickets.c.id.asc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    )
    count_statement = select(func.count()).select_from(approval_tickets).where(*conditions)
    rows = list(connection.execute(statement).mappings().all())
    total = int(connection.execute(count_statement).scalar_one())
    return rows, total


def _approval_visibility_clause(
    *,
    actor_id: str,
    current_node_role_match: ColumnElement[bool],
    reviewed_by_actor: ColumnElement[bool],
    role: str,
) -> ColumnElement[bool]:
    """返回审批列表的行级可见性条件。"""

    draft_owned_by_actor = and_(
        approval_tickets.c.status == DRAFT_APPROVAL_STATUS,
        approval_tickets.c.applicant_id == actor_id,
    )
    formal_visible_to_actor = and_(
        approval_tickets.c.status != DRAFT_APPROVAL_STATUS,
        or_(
            approval_tickets.c.applicant_id == actor_id,
            reviewed_by_actor,
            current_node_role_match,
        ),
    )
    if role == "system":
        return or_(draft_owned_by_actor, approval_tickets.c.status != DRAFT_APPROVAL_STATUS)
    # 审批单提交后只能给申请人、当前节点责任人和历史已处理人展示。
    # finance/owner 是后续节点审批人时也必须等 current_node 流转到自己，不能在 All 列表提前看到。
    return or_(draft_owned_by_actor, formal_visible_to_actor)


def _formal_approval_requires_action_clause(*, actor_id: str, role: str) -> ColumnElement[bool]:
    """返回正式审批/补件对象是否需要当前用户处理。"""

    return and_(
        approval_tickets.c.status != DRAFT_APPROVAL_STATUS,
        or_(
            _approval_current_node_role_clause(role=role),
            (
                approval_tickets.c.applicant_id == actor_id
            )
            & (approval_tickets.c.status == "pending_supplemental"),
        ),
    )


def _approval_current_node_role_clause(*, role: str) -> ColumnElement[bool]:
    """把当前用户角色映射为审批节点责任条件。"""

    if role == "finance":
        return approval_tickets.c.current_node == "finance_review"
    if role == "owner":
        return approval_tickets.c.current_node == "owner_review"
    if role == "department_head":
        return approval_tickets.c.current_node == "department_review"
    return approval_tickets.c.id == "__keeya_no_matching_approval_node__"


def _approval_search_clause(*, search: str | None) -> ColumnElement[bool] | None:
    """构造审批列表搜索条件。"""

    normalized = search.strip().lower() if search else ""
    if not normalized:
        return None
    term = f"%{normalized}%"
    return or_(
        func.lower(approval_tickets.c.id).like(term),
        func.lower(approval_tickets.c.source_doc_id).like(term),
        func.lower(func.coalesce(approval_tickets.c.counterparty_name, "")).like(term),
        func.lower(func.coalesce(approval_tickets.c.applicant_id, "")).like(term),
        func.lower(func.coalesce(approval_tickets.c.status, "")).like(term),
        func.lower(func.coalesce(approval_tickets.c.current_node, "")).like(term),
    )
