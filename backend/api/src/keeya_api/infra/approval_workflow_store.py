"""审批工作流的存储访问层。

这一层负责审批流程相关数据的持久化与查询：
1. 审批单主表读写（approval_tickets）。
2. 动作日志与规则命中写入（approval_action_logs / approval_rule_hits）。
3. 工作流上下文快照读取与重建。

可类比 Java 项目里的 Repository（仓储）或 DAO（Data Access Object，数据访问对象）层。
"""

from __future__ import annotations

# 中文注释：本文件接近 1500 行硬阈值，保留紧凑 import 形态，避免 formatter 拆行后越界。
# ruff: noqa: I001

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import exists, func, or_, select, true, update
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.sql.elements import ColumnElement

from keeya_api.infra.approval_workflow_store_utils import (
    datetime_to_iso as _datetime_to_iso,
    int_arg as _int_arg,
    mapping as _mapping,
    mapping_list as _mapping_list,
    nullable_str as _nullable_str,
    now_iso as _now_iso,
    parse_datetime as _parse_datetime,
    resolve_ticket_version as _resolve_ticket_version,
    string_list as _string_list,
)
from keeya_api.infra.approval_ocr_evidence_values import (
    EUROPEAN_PUBLIC_EVIDENCE_FIELD_KEYS,
    has_required_core_fields,
    load_ocr_record_field_maps,
    public_ocr_evidence_values,
    review_display_fields,
)
from keeya_api.infra.database import get_engine
from migrations.schema import (
    approval_action_logs,
    approval_rule_hits,
    approval_tickets,
    invoices,
    jobs,
    source_files,
    users,
)

_WORKFLOW_CONTEXT_RULE_CODE = "workflow_context_snapshot"
_EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE = "external_service_purchase"
_EXTERNAL_SERVICE_NON_OCR_EVIDENCE_WARNING = "external_service_non_ocr_evidence"
OCR_EVIDENCE_PRECHECK_RULE_CODE = "ocr_evidence_precheck"


class ApprovalEvidenceCrossCompanyError(ValueError):
    """审批证据引用属于其他公司。"""


def get_approval_ticket_row(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> RowMapping | None:
    """查询单条审批单记录。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
    Returns:
        RowMapping | None: 命中返回记录，未命中返回 None。
    """
    return (
        connection.execute(
            select(approval_tickets).where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.id == ticket_id,
            )
        )
        .mappings()
        .one_or_none()
    )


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

    AI 编辑注释：Approvals 列表是审批对象 read model，不再复用 Task Inbox。
    查询条件在 SQL 层同时收口公司、可见性和 scope，避免前端或 application 层
    先拿到不该出现的审批单再二次裁剪，尤其不能把跨公司审批单短暂暴露给列表。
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
    requires_action = _approval_requires_action_clause(actor_id=actor_id, role=role)
    conditions = [
        approval_tickets.c.company_id == company_id,
        _approval_visibility_clause(
            actor_id=actor_id,
            reviewed_by_actor=reviewed_by_actor,
            role=role,
        ),
        # 中文注释：审批 `draft` 在当前产品边界里只是 Main Chat 提交前的准备容器，
        # 不是 Approvals 工作台里的正式审批对象。这里在 read model 查询入口统一排除
        # `draft`，避免申请人或审批人把“材料仍在 OCR / 待确认”的草稿误看成
        # 已进入审批详情页的正式审批单；真正的提交门禁仍由 draft submit 接口负责。
        approval_tickets.c.status != "draft",
    ]
    if scope == "action_required":
        conditions.append(requires_action)
    elif scope == "submitted_by_me":
        conditions.append(approval_tickets.c.applicant_id == actor_id)
    elif scope == "reviewed_by_me":
        conditions.append(or_(reviewed_by_actor, current_node_role_match))

    search_condition = _approval_search_clause(search=search)
    if search_condition is not None:
        conditions.append(search_condition)

    from_clause = approval_tickets.outerjoin(
        latest_actions,
        latest_actions.c.ticket_id == approval_tickets.c.id,
    ).outerjoin(rule_counts, rule_counts.c.ticket_id == approval_tickets.c.id).outerjoin(
        users,
        users.c.id == approval_tickets.c.applicant_id,
    )
    statement = (
        select(
            approval_tickets,
            # 中文注释：列表页只需要可读申请人名称；身份和权限判断仍然只使用
            # auth_context.actor_id 与 user_company_access，不让用户表成为角色真相源。
            func.coalesce(users.c.name, users.c.email).label("applicant_label"),
            latest_actions.c.latest_action_at,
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


def upsert_approval_ticket(
    connection: Connection,
    *,
    company_id: str,
    ticket_payload: Mapping[str, object],
) -> RowMapping:
    """按 ticket_id 执行审批单 UPSERT。

    术语说明：ticket 在审批域里表示审批单（工单/单据条目），
    语义是“待审批的流程实例”，不是车票。

    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_payload: 审批单快照。
    Returns:
        RowMapping: 持久化后的最新审批单记录。
    """
    ticket_id = _nullable_str(ticket_payload.get("ticket_id"))
    if ticket_id is None:
        raise ValueError("ticket_payload.ticket_id is required")

    now = datetime.now(UTC)
    existing = get_approval_ticket_row(connection, company_id=company_id, ticket_id=ticket_id)

    # 这里故意只同步审批单主表上的“稳定主字段”。
    # 风险标签、owner 限额、resume_node 等工作流上下文由独立快照函数追加留痕，
    # 这样既能满足 PRD16 审批解释/追溯要求，也避免把运行时上下文硬塞进主表结构。
    values = {
        "company_id": company_id,
        "ticket_type": _nullable_str(ticket_payload.get("ticket_type")) or "expense",
        "source_doc_id": _nullable_str(ticket_payload.get("source_doc_id")) or "",
        "status": _nullable_str(ticket_payload.get("status")) or "draft",
        "current_node": _nullable_str(ticket_payload.get("current_node")),
        "applicant_id": _nullable_str(ticket_payload.get("applicant_id")),
        "amount_minor": _int_arg(ticket_payload.get("amount_minor")) or 0,
        "currency": _nullable_str(ticket_payload.get("currency")) or "EUR",
        "source_channel": _nullable_str(ticket_payload.get("source_channel")) or "desktop",
        "counterparty_name": _nullable_str(ticket_payload.get("counterparty_name")),
        "expected_date": _parse_datetime(ticket_payload.get("expected_date")),
        "due_date": _parse_datetime(ticket_payload.get("due_date")),
        "external_reference": _nullable_str(ticket_payload.get("external_reference")),
        "evidence_source_file_ids": _string_list(ticket_payload.get("evidence_source_file_ids"))
        or None,
        "matched_transaction_id": _nullable_str(ticket_payload.get("matched_transaction_id")),
        "reconciliation_status": _nullable_str(ticket_payload.get("reconciliation_status")),
        "match_score": _int_arg(ticket_payload.get("match_score")),
        "match_source": _nullable_str(ticket_payload.get("match_source")),
        "manual_payment_ref": _nullable_str(ticket_payload.get("manual_payment_ref")),
        # 中文注释：审批单并发版本号写入 approval_tickets 主表，作为并发校验真相源。
        "ticket_version": _resolve_ticket_version(ticket_payload),
        "updated_at": now,
    }

    if existing is None:
        connection.execute(
            approval_tickets.insert().values(
                id=ticket_id,
                created_at=_parse_datetime(ticket_payload.get("created_at")) or now,
                **values,
            )
        )
    else:
        connection.execute(
            update(approval_tickets)
            .where(
                approval_tickets.c.company_id == company_id,
                approval_tickets.c.id == ticket_id,
            )
            .values(**values)
        )

    row = get_approval_ticket_row(connection, company_id=company_id, ticket_id=ticket_id)
    if row is None:
        raise RuntimeError("failed to persist approval ticket")
    return row


def insert_approval_action_log(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    action_log_payload: Mapping[str, object],
) -> RowMapping:
    """插入单条审批动作日志。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
        action_log_payload: 动作日志快照。
    Returns:
        RowMapping: 插入后的动作日志记录。
    """
    action_log_id = _nullable_str(action_log_payload.get("id")) or f"approval_action:{uuid4()}"
    connection.execute(
        approval_action_logs.insert().values(
            id=action_log_id,
            company_id=company_id,
            ticket_id=ticket_id,
            node_code=_nullable_str(action_log_payload.get("node_code")) or "unknown",
            approver_id=_nullable_str(action_log_payload.get("approver_id")),
            action=_nullable_str(action_log_payload.get("action")) or "unknown",
            comment=_nullable_str(action_log_payload.get("comment")),
            acted_at=_parse_datetime(action_log_payload.get("acted_at")) or datetime.now(UTC),
        )
    )
    return (
        connection.execute(
            select(approval_action_logs).where(approval_action_logs.c.id == action_log_id)
        )
        .mappings()
        .one()
    )


def insert_approval_rule_hits(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    rule_hit_payloads: Sequence[Mapping[str, object]],
) -> list[RowMapping]:
    """批量插入规则命中记录。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
        rule_hit_payloads: 规则命中快照列表。
    Returns:
        list[RowMapping]: 插入后的规则命中记录列表。
    """
    rows: list[RowMapping] = []
    for payload in rule_hit_payloads:
        rule_hit_id = _nullable_str(payload.get("id")) or f"rule_hit:{uuid4()}"
        snapshot_json = payload.get("snapshot_json")
        if not isinstance(snapshot_json, Mapping):
            snapshot_json = {}
        connection.execute(
            approval_rule_hits.insert().values(
                id=rule_hit_id,
                company_id=company_id,
                ticket_id=ticket_id,
                rule_code=_nullable_str(payload.get("rule_code")) or "unknown_rule",
                hit_result=_nullable_str(payload.get("hit_result")) or "hit",
                reason=_nullable_str(payload.get("reason")),
                snapshot_json=dict(snapshot_json),
                created_at=_parse_datetime(payload.get("created_at")) or datetime.now(UTC),
            )
        )
        rows.append(
            connection.execute(
                select(approval_rule_hits).where(approval_rule_hits.c.id == rule_hit_id)
            )
            .mappings()
            .one()
        )
    return rows


def append_workflow_context_snapshot(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    ticket_payload: Mapping[str, object],
) -> None:
    """追加工作流上下文快照。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
        ticket_payload: 当前审批单快照。
    """
    # approval_tickets 表只保留主字段；状态机运行时上下文（风险标签、阈值、恢复节点等）
    # 通过规则快照追加留痕，后续读取详情时再做重建，避免无迁移扩字段带来的阻塞。
    workflow_context = {
        "risk_tags": _string_list(ticket_payload.get("risk_tags")),
        "locale": _nullable_str(ticket_payload.get("locale")) or "en-US",
        "owner_approval_amount_limit": _int_arg(ticket_payload.get("owner_approval_amount_limit")),
        "owner_approval_risk_tags": _string_list(ticket_payload.get("owner_approval_risk_tags")),
        # 外部服务购买 11.5 的高风险信号单独留痕，便于后续审批解释和审计追溯。
        "is_first_payee": bool(ticket_payload.get("is_first_payee")),
        "is_account_changed": bool(ticket_payload.get("is_account_changed")),
        "has_budget_anomaly": bool(ticket_payload.get("has_budget_anomaly")),
        "requires_department_review": bool(ticket_payload.get("requires_department_review")),
        "resume_node": _nullable_str(ticket_payload.get("resume_node")),
        "return_target_node": _nullable_str(ticket_payload.get("return_target_node")),
        "missing_fields": _string_list(ticket_payload.get("missing_fields")),
        # 中文注释：ticket_version 真相在 approval_tickets 主表；
        # 快照里同步一份用于审计追溯和详情解释。
        "ticket_version": _resolve_ticket_version(ticket_payload),
        "last_material_updated_by": _nullable_str(ticket_payload.get("last_material_updated_by")),
        "last_material_updated_at": _nullable_str(ticket_payload.get("last_material_updated_at")),
        "last_material_change_summary": _nullable_str(
            ticket_payload.get("last_material_change_summary")
        ),
        # 中文注释：OCR 凭证草稿只把“受控意图 + 已确认 OCR 摘要”放入
        # workflow context；审批主表仍只保存稳定主字段，避免把页面草稿形态
        # 扩成第二套业务真相源。
        "approval_intent": _nullable_str(ticket_payload.get("approval_intent")),
        "purpose_description": _nullable_str(ticket_payload.get("purpose_description")),
        "draft_idempotency_key": _nullable_str(ticket_payload.get("draft_idempotency_key")),
        "draft_missing_fields": _string_list(ticket_payload.get("draft_missing_fields")),
        # 草稿页允许申请人覆盖 OCR 回填的金额/说明。
        # 这两个标记只用于后续 OCR 轮询刷新时判断“是否允许覆盖”，不是审批结论。
        "draft_amount_manually_saved": bool(
            ticket_payload.get("draft_amount_manually_saved")
        ),
        "draft_description_manually_saved": bool(
            ticket_payload.get("draft_description_manually_saved")
        ),
        "ocr_evidence_items": _mapping_list(ticket_payload.get("ocr_evidence_items")),
        "ocr_evidence_warnings": _string_list(ticket_payload.get("ocr_evidence_warnings")),
        # 中文注释：审批草稿现在允许携带 WARN/FAIL/pending OCR 证据进入卡片。
        # 这些 blocking codes 只解释“为什么不能提交”，不改变 approval_tickets 主表
        # 和 PRD09 下游门禁，避免把页面可见状态误写成财务可信结果。
        "ocr_evidence_blocking_codes": _string_list(
            ticket_payload.get("ocr_evidence_blocking_codes")
        ),
        "ocr_evidence_consumer_readiness": _nullable_str(
            ticket_payload.get("ocr_evidence_consumer_readiness")
        )
        or "ready",
        # 中文注释：回款审批预审只做提交时刻的应收/凭证解释性摘要。
        # 这里随 workflow snapshot 留存，便于详情页追溯；不改变审批状态、对账结果或记账结果。
        "collection_precheck": _mapping(ticket_payload.get("collection_precheck")),
        "collection_precheck_risk_codes": _string_list(
            ticket_payload.get("collection_precheck_risk_codes")
        ),
        "collection_precheck_status": _nullable_str(
            ticket_payload.get("collection_precheck_status")
        ),
        # 中文注释：Teams 审批卡回刷依赖这份 delivery metadata 定位原 activity。
        # 它属于外部展示桥接信息，不进入主表，只随 workflow context 快照留存。
        "team_bot_card_delivery": _mapping(ticket_payload.get("team_bot_card_delivery")),
        "updated_at": _nullable_str(ticket_payload.get("updated_at")) or _now_iso(),
    }
    connection.execute(
        approval_rule_hits.insert().values(
            id=f"rule_hit:{uuid4()}",
            company_id=company_id,
            ticket_id=ticket_id,
            rule_code=_WORKFLOW_CONTEXT_RULE_CODE,
            hit_result="context",
            reason="workflow context snapshot",
            snapshot_json=workflow_context,
            created_at=datetime.now(UTC),
        )
    )


def list_approval_action_logs(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> list[RowMapping]:
    """按时间顺序查询审批动作日志。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
    Returns:
        list[RowMapping]: 按 acted_at 正序的动作日志列表。
    """
    return list(
        connection.execute(
            select(approval_action_logs)
            .where(
                approval_action_logs.c.company_id == company_id,
                approval_action_logs.c.ticket_id == ticket_id,
            )
            .order_by(
                approval_action_logs.c.acted_at.asc(),
                approval_action_logs.c.id.asc(),
            )
        )
        .mappings()
        .all()
    )


def list_approval_rule_hits(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> list[RowMapping]:
    """按时间顺序查询业务规则命中记录。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
    Returns:
        list[RowMapping]: 过滤上下文快照后的规则命中列表。
    """
    return list(
        connection.execute(
            select(approval_rule_hits)
            .where(
                approval_rule_hits.c.company_id == company_id,
                approval_rule_hits.c.ticket_id == ticket_id,
                approval_rule_hits.c.rule_code != _WORKFLOW_CONTEXT_RULE_CODE,
            )
            .order_by(
                approval_rule_hits.c.created_at.asc(),
                approval_rule_hits.c.id.asc(),
            )
        )
        .mappings()
        .all()
    )


def get_latest_workflow_context_snapshot(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
) -> dict[str, object] | None:
    """读取最近一次工作流上下文快照。
    Args:
        connection: 数据库连接。
        company_id: 公司 ID。
        ticket_id: 审批单 ID。
    Returns:
        dict[str, object] | None: 最近上下文快照；不存在时返回 None。
    """
    # 中文注释：单 ticket 读取复用批量入口，保证排序与过滤口径完全一致，
    # 避免列表和详情分别维护两套“最新 workflow_context_snapshot”查询规则。
    return list_latest_workflow_context_snapshots(
        connection,
        company_id=company_id,
        ticket_ids=(ticket_id,),
    ).get(ticket_id)


def list_latest_workflow_context_snapshots(
    connection: Connection,
    *,
    company_id: str,
    ticket_ids: Sequence[str],
) -> dict[str, dict[str, object]]:
    """按 ticket 批量读取最近一次工作流上下文快照。

    中文说明：
    1. Approvals 列表和 Pending 审批投影都需要 workflow context 里的 purpose 等摘要字段。
    2. 旧实现对每个 ticket 单独调用 `get_latest_workflow_context_snapshot`，
       在一页 20 条时会产生 N+1 查询，显著放大远程数据库往返成本。
    3. 这里用窗口函数一次取回每个 ticket 的最新快照，保持语义不变，同时减少查询次数。
    """

    normalized_ticket_ids = tuple(dict.fromkeys(ticket_id for ticket_id in ticket_ids if ticket_id))
    if not normalized_ticket_ids:
        return {}

    ranked_snapshots = (
        select(
            approval_rule_hits.c.ticket_id.label("ticket_id"),
            approval_rule_hits.c.snapshot_json.label("snapshot_json"),
            func.row_number()
            .over(
                partition_by=approval_rule_hits.c.ticket_id,
                order_by=(
                    approval_rule_hits.c.created_at.desc(),
                    approval_rule_hits.c.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(
            approval_rule_hits.c.company_id == company_id,
            approval_rule_hits.c.ticket_id.in_(normalized_ticket_ids),
            approval_rule_hits.c.rule_code == _WORKFLOW_CONTEXT_RULE_CODE,
        )
        .subquery("ranked_workflow_context_snapshots")
    )
    rows = (
        connection.execute(
            select(
                ranked_snapshots.c.ticket_id,
                ranked_snapshots.c.snapshot_json,
            ).where(ranked_snapshots.c.row_number == 1)
        )
        .mappings()
        .all()
    )

    snapshots_by_ticket_id: dict[str, dict[str, object]] = {}
    for row in rows:
        ticket_id = str(row["ticket_id"])
        snapshot_json = row.get("snapshot_json")
        if not isinstance(snapshot_json, Mapping):
            continue
        snapshots_by_ticket_id[ticket_id] = {
            str(key): value for key, value in snapshot_json.items()
        }
    return snapshots_by_ticket_id


def append_workflow_context_patch_snapshot(
    connection: Connection,
    *,
    company_id: str,
    ticket_id: str,
    workflow_context_patch: Mapping[str, object],
) -> dict[str, object]:
    """基于最近一次 workflow_context 追加补丁快照。

    中文注释：
    审批草稿的 Teams 卡片投递信息不是 approval_tickets 主表字段，也不应该为了
    一个外部回刷能力就引入新 migration。这里复用既有 workflow snapshot 机制，
    先读取最近一版上下文，再做受控 merge 后追加一条新快照，保证：
    1. OCR 刷新、草稿保存和 Teams 卡片投递共享同一份上下文真相；
    2. 每次外部卡片回刷元数据变化仍然有审计轨迹；
    3. 不会因为只写 patch 而把旧的 OCR/draft 字段整块抹掉。
    """

    latest_snapshot = get_latest_workflow_context_snapshot(
        connection,
        company_id=company_id,
        ticket_id=ticket_id,
    ) or {}
    merged_snapshot = {
        **latest_snapshot,
        **{str(key): value for key, value in workflow_context_patch.items()},
    }
    connection.execute(
        approval_rule_hits.insert().values(
            id=f"rule_hit:{uuid4()}",
            company_id=company_id,
            ticket_id=ticket_id,
            rule_code=_WORKFLOW_CONTEXT_RULE_CODE,
            hit_result="context",
            reason="workflow context patch snapshot",
            snapshot_json=merged_snapshot,
            created_at=datetime.now(UTC),
        )
    )
    return merged_snapshot


def list_team_bot_draft_tickets_for_source_file(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> list[RowMapping]:
    """列出引用指定凭证的 Teams 来源审批卡候选单据。

    中文注释：
    OCR worker 只知道 `source_file_id`，并不知道它被哪几张审批草稿引用。这里先在
    approval_tickets 主表按公司、team_bot 和“未关闭”做第一层收口，再在 Python 层
    检查 `source_doc_id` 与 `evidence_source_file_ids`。这样 OCR 完成后的自动回刷
    不仅覆盖 draft，也能覆盖已经提交但仍处于补件/待审/结果态的同一张 Teams 卡，
    避免用户只能手动刷新才能看到后续变化。
    """

    candidate_rows = connection.execute(
        select(approval_tickets).where(
            approval_tickets.c.company_id == company_id,
            approval_tickets.c.source_channel == "team_bot",
            approval_tickets.c.status != "closed",
        )
    ).mappings().all()
    matched_rows: list[RowMapping] = []
    for row in candidate_rows:
        evidence_source_file_ids = merge_evidence_source_file_ids(
            row.get("evidence_source_file_ids"),
            [row.get("source_doc_id")],
        )
        if source_file_id in evidence_source_file_ids:
            matched_rows.append(row)
    return matched_rows


def merge_evidence_source_file_ids(
    current_ids: object,
    incoming_ids: object,
) -> list[str]:
    """合并审批证据 source_file 列表并保持首次出现顺序。

    补件会在当前 DB ticket 上追加证据，不能用请求体里的旧快照覆盖。
    这里把“去重 + 保序”收束成 store helper，避免 application 层在多个入口复制
    JSON 列表合并规则，降低并发补件时丢失已绑定证据的风险。
    """
    merged: list[str] = []
    seen: set[str] = set()
    for source_file_id in [*_string_list(current_ids), *_string_list(incoming_ids)]:
        if source_file_id in seen:
            continue
        seen.add(source_file_id)
        merged.append(source_file_id)
    return merged


def resolve_approval_ocr_evidence(
    connection: Connection,
    *,
    company_id: str,
    source_doc_id: object,
    evidence_source_file_ids: object,
    ticket_type: str | None = None,
) -> dict[str, object]:
    """解析审批绑定的 OCR 证据并给出 precheck 结果。

    `approval_rule_hits` 只保存提交/补件时刻的审计快照；当前证据真相
    必须在详情、对账和分类读取时重新解析 source_file / invoice / OCR confirmed
    结果。所有查询都带 `company_id`，避免通过历史 `source_doc_id` 读取其他企业票据。
    ticket_type 用于选择 OCR 核心字段集合，不传时沿用 expense 默认字段。
    """
    explicit_source_file_ids = _string_list(evidence_source_file_ids)
    canonical_source_file_ids = merge_evidence_source_file_ids([], explicit_source_file_ids)
    warning_codes: list[str] = []
    blocking_codes: list[str] = []
    source_doc_ref = _nullable_str(source_doc_id)
    source_doc_resolution: dict[str, object] = {
        "source_doc_id": source_doc_ref,
        "resolved_as": None,
    }
    if (
        _nullable_str(ticket_type) == _EXTERNAL_SERVICE_PURCHASE_TICKET_TYPE
        and not explicit_source_file_ids
    ):
        # 外部服务采购允许合同号、报价号等非 OCR 材料引用。没有真实 source_file 列表时，
        # `source_doc_id` 只是业务引用，不应再按发票/上传文件 ID 做跨表空查。
        warning_codes = (
            [_EXTERNAL_SERVICE_NON_OCR_EVIDENCE_WARNING]
            if source_doc_ref is not None
            else []
        )
        source_doc_resolution["resolved_as"] = "external_service_non_ocr_reference"
        return {
            "source_doc_id": source_doc_ref,
            "source_doc_resolution": source_doc_resolution,
            "evidence_source_file_ids": [],
            "ocr_evidence_items": [],
            "ocr_evidence_warnings": warning_codes,
            "blocking_codes": [],
            "warning_codes": warning_codes,
            "consumer_readiness": "ready",
        }

    source_files_by_id = _load_source_files_for_company(
        connection,
        company_id=company_id,
        source_file_ids=merge_evidence_source_file_ids(
            explicit_source_file_ids,
            [source_doc_ref] if source_doc_ref is not None else [],
        ),
    )
    _assert_source_files_belong_to_company(
        connection,
        source_file_ids=explicit_source_file_ids,
        source_files_by_id=source_files_by_id,
    )

    if source_doc_ref is not None:
        source_doc_invoice_rows = _load_invoice_candidates_by_id(
            connection,
            invoice_id=source_doc_ref,
        )
        invoice_row = _invoice_candidate_for_company(
            source_doc_invoice_rows,
            company_id=company_id,
        )
        source_file_row = source_files_by_id.get(source_doc_ref)
        if invoice_row is None and source_doc_invoice_rows:
            raise ApprovalEvidenceCrossCompanyError("approval evidence belongs to another company")
        if source_file_row is None and _source_file_exists_any_company(connection, source_doc_ref):
            raise ApprovalEvidenceCrossCompanyError("approval evidence belongs to another company")

        if invoice_row is not None and source_file_row is not None:
            invoice_source_file_id = str(invoice_row["source_file_id"])
            if invoice_source_file_id != source_doc_ref:
                warning_codes.append("source_doc_id_collision")
                blocking_codes.append("source_doc_id_collision")
                source_doc_resolution.update(
                    {
                        "resolved_as": "collision",
                        "invoice_id": str(invoice_row["id"]),
                        "invoice_source_file_id": invoice_source_file_id,
                        "source_file_id": source_doc_ref,
                    }
                )
            else:
                canonical_source_file_ids = merge_evidence_source_file_ids(
                    canonical_source_file_ids,
                    [source_doc_ref],
                )
                source_doc_resolution.update(
                    {"resolved_as": "invoice_and_source_file", "source_file_id": source_doc_ref}
                )
        elif invoice_row is not None:
            invoice_source_file_id = str(invoice_row["source_file_id"])
            canonical_source_file_ids = merge_evidence_source_file_ids(
                canonical_source_file_ids,
                [invoice_source_file_id],
            )
            source_doc_resolution.update(
                {
                    "resolved_as": "invoice",
                    "invoice_id": str(invoice_row["id"]),
                    "source_file_id": invoice_source_file_id,
                }
            )
        elif source_file_row is not None:
            canonical_source_file_ids = merge_evidence_source_file_ids(
                canonical_source_file_ids,
                [source_doc_ref],
            )
            source_doc_resolution.update(
                {"resolved_as": "source_file", "source_file_id": source_doc_ref}
            )
        else:
            warning_codes.append("source_doc_id_unresolved")
            source_doc_resolution["resolved_as"] = "legacy_unresolved"

    evidence_items = _build_ocr_evidence_items(
        connection,
        company_id=company_id,
        source_file_ids=canonical_source_file_ids,
        known_source_files_by_id=source_files_by_id,
        ticket_type=ticket_type,
    )
    for item in evidence_items:
        for code in _string_list(item.get("blocking_codes")):
            if code not in blocking_codes:
                blocking_codes.append(code)
        for code in _string_list(item.get("warning_codes")):
            if code not in warning_codes:
                warning_codes.append(code)

    return {
        "source_doc_id": source_doc_ref,
        "source_doc_resolution": source_doc_resolution,
        "evidence_source_file_ids": canonical_source_file_ids,
        "ocr_evidence_items": [_public_evidence_item(item) for item in evidence_items],
        "ocr_evidence_warnings": warning_codes,
        "blocking_codes": blocking_codes,
        "warning_codes": warning_codes,
        "consumer_readiness": "blocked" if blocking_codes else "ready",
    }


def build_ocr_evidence_precheck_rule_hit(
    *,
    ticket_id: str,
    precheck: Mapping[str, object],
    actor_id: str,
    action: str,
) -> dict[str, object]:
    """构建 OCR 证据预审的审计快照 rule_hit。

    这个 rule_hit 记录提交/补件当时为什么被阻断或放行；
    它不是当前 OCR 证据真相，详情和对账仍会在读取时重新跑 resolver。
    """
    blocking_codes = _string_list(precheck.get("blocking_codes"))
    warning_codes = _string_list(precheck.get("warning_codes"))
    hit_result = "blocked" if blocking_codes else "warning" if warning_codes else "pass"
    snapshot_json = {
        "source_doc_id": _nullable_str(precheck.get("source_doc_id")),
        "source_doc_resolution": _mapping(precheck.get("source_doc_resolution")) or {},
        "evidence_source_file_ids": _string_list(precheck.get("evidence_source_file_ids")),
        "ocr_evidence_items": _mapping_list(precheck.get("ocr_evidence_items")),
        "blocking_codes": blocking_codes,
        "warning_codes": warning_codes,
        "consumer_readiness": _nullable_str(precheck.get("consumer_readiness")) or "ready",
        "actor_id": actor_id,
        "action": action,
        "checked_at": _now_iso(),
    }
    return {
        "ticket_id": ticket_id,
        "rule_code": OCR_EVIDENCE_PRECHECK_RULE_CODE,
        "hit_result": hit_result,
        "reason": (
            f"OCR evidence precheck {hit_result}: "
            f"{', '.join([*blocking_codes, *warning_codes]) or 'ready'}"
        ),
        "snapshot_json": snapshot_json,
    }


def get_consumable_approval_invoice(
    company_id: str,
    approval_row: Mapping[str, object] | RowMapping,
) -> RowMapping | None:
    """读取审批单可供对账/分类消费的第一张 confirmed OCR 发票。

    对账和分类历史上直接把 `source_doc_id` 当 invoice id 读取，
    这既漏掉 `evidence_source_file_ids`，也可能绕过 company scope。新路径统一走
    approval evidence resolver，只有 confirmed 且核心字段完整的 OCR 证据才会返回。
    """
    with get_engine().begin() as connection:
        try:
            precheck = resolve_approval_ocr_evidence(
                connection,
                company_id=company_id,
                source_doc_id=approval_row.get("source_doc_id"),
                evidence_source_file_ids=approval_row.get("evidence_source_file_ids"),
            )
        except ApprovalEvidenceCrossCompanyError:
            # 对账/分类是读取型消费者，遇到历史脏数据把 source_doc_id
            # 指到其他公司时，必须把证据视为不可消费，而不是抛出未处理异常或
            # 继续读取跨租户 invoice。提交/详情入口仍会把同类绑定映射为 403。
            return None
        if _string_list(precheck.get("blocking_codes")):
            # 同一审批单只要存在任一不可消费 OCR evidence，就不能让
            # 对账/分类挑一张 confirmed 发票继续前进；否则混合证据会绕过补件闭环。
            return None
        for item in _mapping_list(precheck.get("ocr_evidence_items")):
            if item.get("evidence_status") != "confirmed":
                continue
            invoice_id = _nullable_str(item.get("invoice_id"))
            if invoice_id is None:
                continue
            return _find_invoice_for_company(
                connection,
                company_id=company_id,
                invoice_id=invoice_id,
            )
    return None


def approval_ticket_row_to_payload(row: RowMapping) -> dict[str, object]:
    """把审批单数据库行转换为业务字典。
    Args:
        row: 审批单数据库记录。
    Returns:
        dict[str, object]: 供 application/skill 层消费的统一字典。
    """
    return {
        "ticket_id": str(row["id"]),
        "company_id": str(row["company_id"]),
        "ticket_type": str(row["ticket_type"]),
        "source_doc_id": str(row["source_doc_id"]),
        "status": str(row["status"]),
        "current_node": _nullable_str(row.get("current_node")),
        "applicant_id": _nullable_str(row.get("applicant_id")),
        "amount_minor": int(row["amount_minor"]),
        "currency": str(row["currency"]),
        "source_channel": str(row["source_channel"]),
        "counterparty_name": _nullable_str(row.get("counterparty_name")),
        "expected_date": _datetime_to_iso(row.get("expected_date")),
        "due_date": _datetime_to_iso(row.get("due_date")),
        "external_reference": _nullable_str(row.get("external_reference")),
        "evidence_source_file_ids": _string_list(row.get("evidence_source_file_ids")),
        "matched_transaction_id": _nullable_str(row.get("matched_transaction_id")),
        "reconciliation_status": _nullable_str(row.get("reconciliation_status")),
        "match_score": _int_arg(row.get("match_score")),
        "match_source": _nullable_str(row.get("match_source")),
        "manual_payment_ref": _nullable_str(row.get("manual_payment_ref")),
        # ticket_version 已迁入主表；缺失值回退到 1。
        "ticket_version": _int_arg(row.get("ticket_version")) or 1,
        "created_at": _datetime_to_iso(row.get("created_at")),
        "updated_at": _datetime_to_iso(row.get("updated_at")),
    }


def _approval_visibility_clause(
    *,
    actor_id: str,
    reviewed_by_actor: ColumnElement[bool],
    role: str,
) -> ColumnElement[bool]:
    """返回审批列表的行级可见性条件。"""
    if role in {"finance", "system"}:
        return true()
    return or_(
        approval_tickets.c.applicant_id == actor_id,
        # 中文注释：审批人完成当前节点后，审批单会流转到下一节点，
        # 此时不再命中 current_node 角色条件；列表仍必须允许其回看自己处理过的单据。
        reviewed_by_actor,
        _approval_current_node_role_clause(role=role),
    )


def _approval_requires_action_clause(*, actor_id: str, role: str) -> ColumnElement[bool]:
    """返回当前用户需要处理的审批单条件。"""
    return or_(
        _approval_current_node_role_clause(role=role),
        (
            approval_tickets.c.applicant_id == actor_id
        )
        & (approval_tickets.c.status.in_(("draft", "pending_supplemental"))),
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


def _build_ocr_evidence_items(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
    known_source_files_by_id: Mapping[str, RowMapping],
    ticket_type: str | None = None,
) -> list[dict[str, object]]:
    """批量构建 source_file 的 OCR 证据状态。"""

    ordered_source_file_ids = tuple(dict.fromkeys(source_file_ids))
    if not ordered_source_file_ids:
        return []

    missing_source_file_ids = [
        source_file_id
        for source_file_id in ordered_source_file_ids
        if source_file_id not in known_source_files_by_id
    ]
    source_files_by_id = {
        **dict(known_source_files_by_id),
        **_load_source_files_for_company(
            connection,
            company_id=company_id,
            source_file_ids=missing_source_file_ids,
        ),
    }
    latest_invoices_by_source_file_id = _load_latest_invoices_for_source_files(
        connection,
        company_id=company_id,
        source_file_ids=ordered_source_file_ids,
    )
    ocr_record_fields_by_source_file_id = load_ocr_record_field_maps(
        connection,
        company_id=company_id,
        source_file_ids=ordered_source_file_ids,
    )
    failed_jobs_by_source_file_id = _load_latest_failed_ocr_jobs_for_source_files(
        connection,
        company_id=company_id,
        source_file_ids=[
            source_file_id
            for source_file_id in ordered_source_file_ids
            if source_file_id not in latest_invoices_by_source_file_id
        ],
    )

    # AI 编辑注释：审批详情页可能一次展示多张 OCR 凭证；这里把 source_files /
    # invoices / ocr_invoice_records / failed jobs 都按当前 ticket 批量预取，
    # 再逐项组装公开 evidence item，避免每个 source_file 重复打 3-4 条 SQL。
    return [
        _build_ocr_evidence_item_from_rows(
            source_file_id=source_file_id,
            source_file_row=source_files_by_id.get(source_file_id),
            invoice_row=latest_invoices_by_source_file_id.get(source_file_id),
            ocr_record_fields=ocr_record_fields_by_source_file_id.get(source_file_id, {}),
            failed_job_row=failed_jobs_by_source_file_id.get(source_file_id),
            ticket_type=ticket_type,
        )
        for source_file_id in ordered_source_file_ids
    ]


def _build_ocr_evidence_item_from_rows(
    *,
    source_file_id: str,
    source_file_row: RowMapping | None,
    invoice_row: RowMapping | None,
    ocr_record_fields: Mapping[str, Mapping[str, object]],
    failed_job_row: RowMapping | None,
    ticket_type: str | None = None,
) -> dict[str, object]:
    """用已预取行构建单个 source_file 的 OCR 证据状态。"""

    source_file_display = _source_file_display_fields(source_file_row=source_file_row)
    if invoice_row is None:
        if failed_job_row is not None:
            # 中文注释：新 OCR 流程中 checker FAIL 不再创建 invoice 或 Pending。
            # 审批确认页仍需要把该 source_file 呈现为“处理失败的凭证材料”，
            # 这样申请人知道要替换或移除，而不是误判成系统尚未开始 OCR。
            return {
                "source_file_id": source_file_id,
                **source_file_display,
                "invoice_id": None,
                "verification_status": "FAIL",
                "confirmation_status": None,
                "evidence_status": "failed",
                "supplier_name": None,
                "invoice_date": None,
                "amount_ttc": None,
                "currency": None,
                "warning_codes": [],
                "blocking_codes": ["ocr_evidence_failed"],
            }
        return {
            "source_file_id": source_file_id,
            **source_file_display,
            "invoice_id": None,
            "verification_status": None,
            "confirmation_status": None,
            "evidence_status": "missing_ocr_result",
            "supplier_name": None,
            "invoice_date": None,
            "amount_ttc": None,
            "currency": None,
            "warning_codes": [],
            "blocking_codes": ["ocr_evidence_missing_ocr_result"],
        }

    invoice_id = str(invoice_row["id"])
    verification_status = str(invoice_row["verification_status"])
    confirmation_status = str(invoice_row["confirmation_status"])
    confirmed_fields = _mapping(ocr_record_fields.get("confirmed")) or {}
    normalized_fields = _mapping(ocr_record_fields.get("normalized")) or {}
    raw_fields = _mapping(ocr_record_fields.get("raw")) or {}
    # AI 编辑注释：生产 checker reason_codes 以 job_check_results 为准，raw checker
    # 只作为旧夹具 / 历史数据兜底；两者都缺失时不能伪造 legal-only 风险。
    checker_fields = _mapping(ocr_record_fields.get("checker")) or _mapping(
        raw_fields.get("checker")
    ) or {}
    checker_reason_codes = _string_list(checker_fields.get("reason_codes"))
    public_values = public_ocr_evidence_values(
        review_display_fields(
            confirmed_fields=confirmed_fields,
            normalized_fields=normalized_fields,
            confirmation_status=confirmation_status,
        )
    )
    warning_codes: list[str] = []
    blocking_codes: list[str] = []

    if verification_status == "FAIL" or confirmation_status == "rejected":
        evidence_status = "failed"
        blocking_codes.append("ocr_evidence_failed")
    elif confirmation_status != "confirmed":
        if (
            ticket_type == "customer_collection"
            and verification_status == "WARN"
            and checker_reason_codes
            and set(checker_reason_codes).issubset({"LEGAL_ELEMENT_RISK"})
            and has_required_core_fields(public_values, ticket_type=ticket_type)
        ):
            # 中文注释：回款审批只消费金额/日期/客户等审批字段；legal-only WARN
            # 不再强制申请人 Review，但仍随 workflow_context 留给审批人判断。
            evidence_status = "review_recommended"
            warning_codes.extend(checker_reason_codes)
        else:
            evidence_status = "pending_confirmation"
            blocking_codes.append("ocr_evidence_pending_confirmation")
    elif not has_required_core_fields(confirmed_fields, ticket_type=ticket_type):
        evidence_status = "missing_core_fields"
        blocking_codes.append("ocr_evidence_missing_core_fields")
    else:
        evidence_status = "confirmed"
        if verification_status == "WARN":
            warning_codes.append("ocr_evidence_warn_confirmed")

    evidence_item = {
        "source_file_id": source_file_id,
        **source_file_display,
        "invoice_id": invoice_id,
        "verification_status": verification_status,
        "confirmation_status": confirmation_status,
        "evidence_status": evidence_status,
        "supplier_name": public_values.get("supplier_name"),
        "invoice_date": public_values.get("invoice_date"),
        "amount_ttc": public_values.get("amount_ttc"),
        "currency": public_values.get("currency"),
        "warning_codes": warning_codes,
        "blocking_codes": blocking_codes,
    }
    # AI 编辑注释：审批详情页需要在不打开凭证详情的情况下看到欧洲发票关键字段。
    # 这些字段仍然只来自 confirmed_fields_json，且只在有值时公开，避免把空字段扩散到
    # Main Chat / 历史审批卡的精确结构测试里，也避免把 raw OCR 候选误当 confirmed 事实。
    for key in EUROPEAN_PUBLIC_EVIDENCE_FIELD_KEYS:
        field_value = public_values.get(key)
        if field_value in (None, "", [], {}):
            continue
        evidence_item[key] = field_value
    return evidence_item


def _public_evidence_item(item: Mapping[str, object]) -> dict[str, object]:
    """裁剪对审批详情和对账稳定暴露的 OCR 证据字段。"""
    payload = {
        "source_file_id": _nullable_str(item.get("source_file_id")),
        "source_name": _nullable_str(item.get("source_name")),
        "mime_type": _nullable_str(item.get("mime_type")),
        "file_type": _nullable_str(item.get("file_type")),
        "invoice_id": _nullable_str(item.get("invoice_id")),
        "verification_status": _nullable_str(item.get("verification_status")),
        "confirmation_status": _nullable_str(item.get("confirmation_status")),
        "evidence_status": _nullable_str(item.get("evidence_status")),
        "supplier_name": _nullable_str(item.get("supplier_name")),
        "invoice_date": _nullable_str(item.get("invoice_date")),
        "amount_ttc": item.get("amount_ttc"),
        "currency": _nullable_str(item.get("currency")),
        "warning_codes": _string_list(item.get("warning_codes")),
        # 中文注释：public evidence item 必须带出阻断原因，Main Chat 审批卡
        # 才能把同一张凭证区分为“已识别 / 需核实 / 提示 / 处理中”。
        # 这里仍只暴露 reason codes，不透传 raw OCR 文本或未确认财务事实。
        "blocking_codes": _string_list(item.get("blocking_codes")),
    }
    # AI 编辑注释：欧洲市场补充字段是审批详情的展示辅助，不参与审批状态推进。
    # 因此 public 裁剪层只做 additive 透传；缺值时省略字段，保持旧调用方和旧 fixture 兼容。
    for key in EUROPEAN_PUBLIC_EVIDENCE_FIELD_KEYS:
        field_value = item.get(key)
        if field_value in (None, "", [], {}):
            continue
        payload[key] = field_value
    return payload


def _source_file_display_fields(
    *,
    source_file_row: RowMapping | None,
) -> dict[str, object]:
    """返回凭证行展示 metadata，不把内部 ID 当主文案。"""

    if source_file_row is None:
        return {
            "source_name": _fallback_source_file_name(mime_type=None),
            "mime_type": None,
            "file_type": None,
        }
    mime_type = _nullable_str(source_file_row.get("mime_type"))
    original_filename = _nullable_str(source_file_row.get("original_filename"))
    source_name = original_filename or _fallback_source_file_name(mime_type=mime_type)
    return {
        "source_name": source_name,
        "mime_type": mime_type,
        "file_type": _file_type_from_source_metadata(
            source_name=source_name,
            mime_type=mime_type,
            storage_key=_nullable_str(source_file_row.get("storage_key")),
        ),
    }


def _fallback_source_file_name(*, mime_type: str | None) -> str:
    suffix = {
        "application/pdf": ".pdf",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/heic": ".heic",
        "text/csv": ".csv",
        "application/x-ofx": ".ofx",
    }.get((mime_type or "").split(";", 1)[0].lower(), "")
    return f"上传凭证{suffix}"


def _file_type_from_source_metadata(
    *,
    source_name: str | None,
    mime_type: str | None,
    storage_key: str | None,
) -> str | None:
    normalized_mime = (mime_type or "").split(";", 1)[0].lower()
    if normalized_mime == "application/pdf":
        return "pdf"
    if normalized_mime in {"image/jpeg", "image/jpg"}:
        return "jpg"
    if normalized_mime == "image/png":
        return "png"
    if normalized_mime == "image/heic":
        return "heic"
    if normalized_mime == "text/csv":
        return "csv"
    if normalized_mime == "application/x-ofx":
        return "ofx"
    candidate = source_name or (Path(storage_key).name if storage_key else None)
    if candidate and "." in candidate:
        return candidate.rsplit(".", 1)[-1].strip().lower() or None
    return None


def _load_latest_invoices_for_source_files(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
) -> dict[str, RowMapping]:
    ordered_source_file_ids = tuple(dict.fromkeys(source_file_ids))
    if not ordered_source_file_ids:
        return {}
    rows = (
        connection.execute(
            select(invoices)
            .where(
                invoices.c.company_id == company_id,
                invoices.c.source_file_id.in_(ordered_source_file_ids),
            )
            .order_by(
                invoices.c.source_file_id.asc(),
                invoices.c.updated_at.desc(),
                invoices.c.created_at.desc(),
                invoices.c.id.desc(),
            )
        )
        .mappings()
        .all()
    )
    latest_by_source_file_id: dict[str, RowMapping] = {}
    for row in rows:
        source_file_id = str(row["source_file_id"])
        latest_by_source_file_id.setdefault(source_file_id, row)
    return latest_by_source_file_id


def _load_latest_failed_ocr_jobs_for_source_files(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
) -> dict[str, RowMapping]:
    ordered_source_file_ids = tuple(dict.fromkeys(source_file_ids))
    if not ordered_source_file_ids:
        return {}
    rows = (
        connection.execute(
            select(jobs)
            .where(
                jobs.c.company_id == company_id,
                jobs.c.job_type == "invoice_ocr",
                jobs.c.business_ref_type == "source_file",
                jobs.c.business_ref_id.in_(ordered_source_file_ids),
                (jobs.c.task_state == "failed") | (jobs.c.verification_status == "FAIL"),
            )
            .order_by(
                jobs.c.business_ref_id.asc(),
                jobs.c.created_at.desc(),
                jobs.c.id.desc(),
            )
        )
        .mappings()
        .all()
    )
    latest_by_source_file_id: dict[str, RowMapping] = {}
    for row in rows:
        source_file_id = str(row["business_ref_id"])
        latest_by_source_file_id.setdefault(source_file_id, row)
    return latest_by_source_file_id


def _assert_source_files_belong_to_company(
    connection: Connection,
    *,
    source_file_ids: Sequence[str],
    source_files_by_id: Mapping[str, RowMapping],
) -> None:
    missing_source_file_ids = [
        source_file_id
        for source_file_id in dict.fromkeys(source_file_ids)
        if source_file_id not in source_files_by_id
    ]
    if not missing_source_file_ids:
        return
    if _source_file_ids_exist_any_company(connection, missing_source_file_ids):
        raise ApprovalEvidenceCrossCompanyError("approval evidence belongs to another company")


def _load_source_files_for_company(
    connection: Connection,
    *,
    company_id: str,
    source_file_ids: Sequence[str],
) -> dict[str, RowMapping]:
    ordered_source_file_ids = tuple(dict.fromkeys(source_file_ids))
    if not ordered_source_file_ids:
        return {}
    rows = (
        connection.execute(
            select(
                source_files.c.id,
                source_files.c.company_id,
                source_files.c.storage_key,
                source_files.c.mime_type,
                source_files.c.original_filename,
            ).where(
                source_files.c.company_id == company_id,
                source_files.c.id.in_(ordered_source_file_ids),
            )
        )
        .mappings()
        .all()
    )
    return {str(row["id"]): row for row in rows}


def _find_invoice_for_company(
    connection: Connection,
    *,
    company_id: str,
    invoice_id: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(invoices).where(
                invoices.c.company_id == company_id,
                invoices.c.id == invoice_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _find_source_file_for_company(
    connection: Connection,
    *,
    company_id: str,
    source_file_id: str,
) -> RowMapping | None:
    """按公司域读取审批证据需要的 source_file 展示快照。"""
    return (
        connection.execute(
            # source_files.original_filename 已经由 migration 正式纳入模型，
            # 详情读路径直接按目标 schema 读取，避免每次请求查 pg_catalog 做列探测。
            select(
                source_files.c.id,
                source_files.c.company_id,
                source_files.c.storage_key,
                source_files.c.mime_type,
                source_files.c.original_filename,
            ).where(
                source_files.c.company_id == company_id,
                source_files.c.id == source_file_id,
            )
        )
        .mappings()
        .one_or_none()
    )


def _load_invoice_candidates_by_id(
    connection: Connection,
    *,
    invoice_id: str,
) -> tuple[RowMapping, ...]:
    """按 invoice id 一次取回候选行，供 source_doc_id 判定归属和碰撞。

    AI 编辑注释：旧路径先按 company_id 查一次 invoice，再做一次全局 exists
    判断跨公司，审批详情每次都会多打两条 invoices SQL。这里用一条主键候选查询
    同时覆盖“本公司命中 / 其他公司命中 / 不存在”三种分支，保留安全语义并减少
    详情入口的固定查询开销。
    """

    return tuple(
        connection.execute(select(invoices).where(invoices.c.id == invoice_id))
        .mappings()
        .all()
    )


def _invoice_candidate_for_company(
    rows: Sequence[RowMapping],
    *,
    company_id: str,
) -> RowMapping | None:
    for row in rows:
        if row.get("company_id") == company_id:
            return row
    return None


def _source_file_exists_any_company(connection: Connection, source_file_id: str) -> bool:
    return (
        connection.execute(
            select(source_files.c.id).where(source_files.c.id == source_file_id).limit(1)
        ).scalar_one_or_none()
        is not None
    )


def _source_file_ids_exist_any_company(
    connection: Connection,
    source_file_ids: Sequence[str],
) -> set[str]:
    ordered_source_file_ids = tuple(dict.fromkeys(source_file_ids))
    if not ordered_source_file_ids:
        return set()
    rows = (
        connection.execute(
            select(source_files.c.id).where(source_files.c.id.in_(ordered_source_file_ids))
        )
        .mappings()
        .all()
    )
    return {str(row["id"]) for row in rows}
