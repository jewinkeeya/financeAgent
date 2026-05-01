"""分类/对账存储访问层。

本模块集中封装 PRD09 相关的分类、匹配、分摊与 reconciliation truth 读写。
这里不承载业务判断，只负责把应用层已确定的结果稳定落到正式表，并为后续人工复核、
readiness 评估和审计追溯提供一致的数据读取口径。
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import MetaData, Select, Table, and_, func, inspect, literal, select, update
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.infra.database import get_engine
from migrations.schema import (
    approval_tickets,
    approval_transaction_matches,
    classifications,
    company_accounting_profiles,
    invoices,
    pcg_categories,
    preset_keyword_rule_overrides,
    preset_keyword_rules,
    reconciliation_allocations,
    transactions,
)


def list_active_pcg_categories(company_id: str) -> tuple[list[RowMapping], RowMapping | None]:
    """读取当前企业可用的 PCG 目录及会计档案。"""

    with get_engine().begin() as connection:
        category_rows = list(
            connection.execute(
                select(pcg_categories)
                .where(pcg_categories.c.is_active.is_(True))
                .order_by(pcg_categories.c.pcg_code.asc())
            )
            .mappings()
            .all()
        )
        profile_row = (
            connection.execute(
                select(company_accounting_profiles).where(
                    company_accounting_profiles.c.company_id == company_id
                )
            )
            .mappings()
            .one_or_none()
        )
    return category_rows, profile_row


def get_pcg_category(pcg_code: str) -> RowMapping | None:
    """按编码读取单个有效 PCG。"""

    with get_engine().begin() as connection:
        return (
            connection.execute(
                select(pcg_categories).where(
                    pcg_categories.c.pcg_code == pcg_code,
                    pcg_categories.c.is_active.is_(True),
                )
            )
            .mappings()
            .one_or_none()
        )


def _load_classification_pcg_name_zh(
    connection: Connection,
    *,
    pcg_code: str | None,
) -> str | None:
    """为 classification 真相行回填中文展示名。

    中文注释：
    1. `classifications.pcg_name_zh` 的真相来源不是调用方临时拼出来的文案，而是
       `pcg_categories.display_name_zh`；
    2. 写入层在这里统一查主数据，避免自动分类、人工修正、debug pipeline 各自漏写；
    3. 若当前 `pcg_code` 为空或主数据里没有中文展示名，则显式写 `NULL`，不伪造默认值。
    """

    if pcg_code is None:
        return None
    return connection.execute(
        select(pcg_categories.c.display_name_zh).where(
            pcg_categories.c.pcg_code == pcg_code
        )
    ).scalar_one_or_none()


def get_transaction(company_id: str, transaction_id: str) -> RowMapping | None:
    """读取单笔流水。"""

    with get_engine().begin() as connection:
        return (
            connection.execute(
                select(transactions).where(
                    transactions.c.company_id == company_id,
                    transactions.c.id == transaction_id,
                )
            )
            .mappings()
            .one_or_none()
        )


def get_approval_ticket(company_id: str, approval_ticket_id: str) -> RowMapping | None:
    """读取单张审批单。"""

    with get_engine().begin() as connection:
        return (
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == company_id,
                    approval_tickets.c.id == approval_ticket_id,
                )
            )
            .mappings()
            .one_or_none()
        )


def list_transactions_in_period(
    company_id: str,
    *,
    period_from: datetime | None = None,
    period_to: datetime | None = None,
) -> list[RowMapping]:
    """按期间列出流水，供批量分类使用。"""

    statement: Select[tuple[object, ...]] = select(transactions).where(
        transactions.c.company_id == company_id
    )
    if period_from is not None:
        statement = statement.where(transactions.c.booked_at >= period_from)
    if period_to is not None:
        statement = statement.where(transactions.c.booked_at <= period_to)
    statement = statement.order_by(transactions.c.booked_at.asc(), transactions.c.id.asc())
    with get_engine().begin() as connection:
        return list(connection.execute(statement).mappings().all())


def list_transaction_list_rows(
    company_id: str,
    *,
    period_from: datetime | None = None,
    period_to: datetime | None = None,
    classification_status: str | None = None,
    reconciliation_status: str | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> tuple[list[RowMapping], int]:
    """读取交易列表视图所需的流水与最新分类摘要。"""

    with get_engine().begin() as connection:
        match_table = _resolve_approval_match_table(connection)
        statement = _apply_transaction_view_filters(
            _build_transaction_view_statement(
                include_reasoning=False,
                match_table=match_table,
            ),
            company_id=company_id,
            period_from=period_from,
            period_to=period_to,
            classification_status=classification_status,
            reconciliation_status=reconciliation_status,
        )
        count_statement = _apply_transaction_view_filters(
            select(func.count(transactions.c.id)).select_from(_transaction_view_from_clause()),
            company_id=company_id,
            period_from=period_from,
            period_to=period_to,
            classification_status=classification_status,
            reconciliation_status=reconciliation_status,
        )
        if limit is not None:
            statement = statement.limit(limit).offset(offset)
        rows = list(connection.execute(statement).mappings().all())
        total = int(connection.execute(count_statement).scalar_one())
    return rows, total


def get_transaction_detail_row(company_id: str, transaction_id: str) -> RowMapping | None:
    """读取交易详情视图所需的流水与最新分类摘要。"""

    with get_engine().begin() as connection:
        match_table = _resolve_approval_match_table(connection)
        statement = _apply_transaction_view_filters(
            _build_transaction_view_statement(
                include_reasoning=True,
                match_table=match_table,
            ).where(transactions.c.id == transaction_id),
            company_id=company_id,
            period_from=None,
            period_to=None,
            classification_status=None,
            reconciliation_status=None,
        )
        return connection.execute(statement).mappings().one_or_none()


def list_reconciliation_workbench_rows(
    company_id: str,
    *,
    status: str | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> tuple[list[RowMapping], int]:
    """读取 Reconciliation 工作台的审批单-流水匹配行。

    中文注释：
    1. 这个 read model 的主对象是 `approval_transaction_matches`，不是 `transactions`；
    2. `transactions` 与 `approval_tickets` 只作为关联对象展示；
    3. allocation 摘要只读取 active allocation，不在查询层推导新的分摊结论。
    """

    statement = _apply_reconciliation_workbench_filters(
        _build_reconciliation_workbench_statement(),
        company_id=company_id,
        status=status,
    )
    count_statement = _apply_reconciliation_workbench_filters(
        select(func.count(approval_transaction_matches.c.id)),
        company_id=company_id,
        status=status,
    )
    if limit is not None:
        statement = statement.limit(limit).offset(offset)

    with get_engine().begin() as connection:
        rows = list(connection.execute(statement).mappings().all())
        total = int(connection.execute(count_statement).scalar_one())
    return rows, total


def list_reconciliation_workbench_summary_rows(company_id: str) -> list[RowMapping]:
    """按企业统计 Reconciliation 工作台全局状态分布。

    中文注释：
    - 这里故意不接收 `status / offset / limit`，因为顶部统计卡表达的是整个
      `approval_transaction_matches` 工作台的状态分布；
    - tab 筛选只影响列表行和分页 total，不能反向污染 summary；
    - 前端拿到该 read model 后只负责展示，不在浏览器重新聚合当前页 rows。
    """

    statement = (
        select(
            approval_transaction_matches.c.reconciliation_status.label("reconciliation_status"),
            func.count(approval_transaction_matches.c.id).label("row_count"),
        )
        .where(approval_transaction_matches.c.company_id == company_id)
        .group_by(approval_transaction_matches.c.reconciliation_status)
        .order_by(approval_transaction_matches.c.reconciliation_status.asc())
    )
    with get_engine().begin() as connection:
        return list(connection.execute(statement).mappings().all())


def get_company_invoice(company_id: str, invoice_id: str) -> RowMapping | None:
    """按公司域读取单张发票，避免详情页跨租户回读票据。"""

    with get_engine().begin() as connection:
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


def get_company_profile(company_id: str) -> RowMapping | None:
    """读取企业会计档案，用于行业过滤与规则判断。"""

    with get_engine().begin() as connection:
        return (
            connection.execute(
                select(company_accounting_profiles).where(
                    company_accounting_profiles.c.company_id == company_id
                )
            )
            .mappings()
            .one_or_none()
        )


def list_active_keyword_rules() -> tuple[list[RowMapping], list[RowMapping]]:
    """读取启用中的预置关键词规则及行业覆盖。"""

    with get_engine().begin() as connection:
        rules = list(
            connection.execute(
                select(preset_keyword_rules)
                .where(preset_keyword_rules.c.is_active.is_(True))
                .order_by(
                    preset_keyword_rules.c.priority.desc(),
                    preset_keyword_rules.c.rule_id.asc(),
                )
            )
            .mappings()
            .all()
        )
        overrides = list(connection.execute(select(preset_keyword_rule_overrides)).mappings().all())
    return rules, overrides


def get_invoice(invoice_id: str) -> RowMapping | None:
    """读取单张发票/票据。"""

    with get_engine().begin() as connection:
        return (
            connection.execute(select(invoices).where(invoices.c.id == invoice_id))
            .mappings()
            .one_or_none()
        )


def _build_transaction_view_statement(
    *,
    include_reasoning: bool,
    match_table: Table | None,
) -> Select[tuple[object, ...]]:
    """构造交易列表/详情共用的查询骨架。"""

    match_approval_ticket_id = _transaction_match_value_subquery(
        match_table,
        "approval_ticket_id",
    )
    allocation_approval_ticket_id = _transaction_allocation_value_subquery(
        reconciliation_allocations.c.source_object_id
    )
    selected_columns: list[object] = [
        transactions,
        classifications.c.classification_status,
        classifications.c.pcg_code,
        classifications.c.source,
        classifications.c.confidence,
        func.coalesce(allocation_approval_ticket_id, match_approval_ticket_id).label(
            "approval_ticket_id"
        ),
        _transaction_match_value_subquery(match_table, "match_status").label("match_status"),
        _transaction_match_value_subquery(match_table, "score").label("match_score"),
        _transaction_match_value_subquery(match_table, "match_confidence").label(
            "match_confidence"
        ),
        _transaction_match_value_subquery(match_table, "match_source").label("match_source"),
        _transaction_allocation_value_subquery(
            reconciliation_allocations.c.allocation_group_id
        ).label("allocation_group_id"),
        _transaction_allocation_value_subquery(reconciliation_allocations.c.status).label(
            "allocation_status"
        ),
        _transaction_allocation_value_subquery(reconciliation_allocations.c.confidence).label(
            "allocation_confidence"
        ),
        _transaction_match_candidate_count_subquery(match_table).label("candidate_count"),
    ]
    if include_reasoning:
        selected_columns.append(classifications.c.reasoning.label("classification_reasoning"))
    return (
        select(*selected_columns)
        .select_from(_transaction_view_from_clause())
        .order_by(transactions.c.booked_at.desc(), transactions.c.id.desc())
    )


def _transaction_view_from_clause():
    """返回交易视图使用的固定 outer join from clause。"""

    return transactions.outerjoin(
        classifications,
        classifications.c.transaction_id == transactions.c.id,
    )


def _transaction_match_value_subquery(match_table: Table | None, column_name: str):
    """为交易列表读取最新匹配候选的单列摘要。"""

    # AI 编辑注释：`approval_transaction_matches` 是一对多候选表，不能直接 join 到列表查询，
    # 否则同一笔交易会因为多个候选被展开成多行。这里用相关子查询只取当前交易最优/最新候选，
    # 把“候选详情”压缩成列表可安全展示的一列摘要。
    if match_table is None:
        return select(literal(None)).scalar_subquery()
    column = match_table.c[column_name]
    return (
        select(column)
        .where(
            match_table.c.company_id == transactions.c.company_id,
            match_table.c.transaction_id == transactions.c.id,
        )
        .order_by(
            match_table.c.candidate_rank.is_(None).asc(),
            match_table.c.candidate_rank.asc(),
            match_table.c.updated_at.desc(),
            match_table.c.id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )


def _transaction_allocation_value_subquery(column: object):
    """为交易列表读取 active allocation 的单列摘要。"""

    # AI 编辑注释：人工对账会写入 `reconciliation_allocations`，而不一定重写 AI 候选表；
    # 因此列表必须从 active allocation 兜底读取审批单和确认状态，才能表达真实对账进度。
    return (
        select(column)
        .where(
            reconciliation_allocations.c.company_id == transactions.c.company_id,
            reconciliation_allocations.c.bank_transaction_id == transactions.c.id,
            reconciliation_allocations.c.status != "cancelled",
        )
        .order_by(
            (reconciliation_allocations.c.status == "confirmed").desc(),
            reconciliation_allocations.c.confirmed_at.desc(),
            reconciliation_allocations.c.updated_at.desc(),
            reconciliation_allocations.c.id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )


def _transaction_match_candidate_count_subquery(match_table: Table | None):
    """统计当前交易仍保留的匹配候选数量。"""

    if match_table is None:
        return select(literal(0)).scalar_subquery()
    return (
        select(func.count(match_table.c.id))
        .where(
            match_table.c.company_id == transactions.c.company_id,
            match_table.c.transaction_id == transactions.c.id,
        )
        .scalar_subquery()
    )


def _build_reconciliation_workbench_statement() -> Select[tuple[object, ...]]:
    """构造 Reconciliation 工作台的 canonical 匹配查询骨架。"""

    # AI 编辑注释：这里刻意不复用 `_resolve_approval_match_table` 的历史表名探测。
    # 用户本次纠偏的对象边界就是 `approval_transaction_matches`，
    # 新工作台必须直接读取这张正式表，避免旧 invoice match 兼容层回到主入口。
    from_clause = approval_transaction_matches.outerjoin(
        approval_tickets,
        and_(
            approval_tickets.c.company_id == approval_transaction_matches.c.company_id,
            approval_tickets.c.id == approval_transaction_matches.c.approval_ticket_id,
        ),
    ).outerjoin(
        transactions,
        and_(
            transactions.c.company_id == approval_transaction_matches.c.company_id,
            transactions.c.id == approval_transaction_matches.c.transaction_id,
        ),
    )
    return (
        select(
            approval_transaction_matches.c.id.label("match_id"),
            approval_transaction_matches.c.approval_ticket_id.label("match_approval_ticket_id"),
            approval_transaction_matches.c.transaction_id.label("match_transaction_id"),
            approval_transaction_matches.c.batch_id,
            approval_transaction_matches.c.match_status,
            approval_transaction_matches.c.reconciliation_status.label(
                "match_reconciliation_status"
            ),
            approval_transaction_matches.c.score,
            approval_transaction_matches.c.match_confidence,
            approval_transaction_matches.c.match_source,
            approval_transaction_matches.c.candidate_rank,
            approval_transaction_matches.c.collision_group_key,
            approval_transaction_matches.c.notes,
            approval_transaction_matches.c.created_at.label("match_created_at"),
            approval_transaction_matches.c.updated_at.label("match_updated_at"),
            approval_tickets.c.id.label("approval_id"),
            approval_tickets.c.ticket_type.label("approval_ticket_type"),
            approval_tickets.c.status.label("approval_status"),
            approval_tickets.c.amount_minor.label("approval_amount_minor"),
            approval_tickets.c.currency.label("approval_currency"),
            approval_tickets.c.counterparty_name.label("approval_counterparty_name"),
            approval_tickets.c.expected_date.label("approval_expected_date"),
            approval_tickets.c.due_date.label("approval_due_date"),
            approval_tickets.c.external_reference.label("approval_external_reference"),
            approval_tickets.c.reconciliation_status.label("approval_reconciliation_status"),
            transactions.c.id.label("transaction_id_value"),
            transactions.c.booked_at.label("transaction_booked_at"),
            transactions.c.amount_minor.label("transaction_amount_minor"),
            transactions.c.currency.label("transaction_currency"),
            transactions.c.counterparty_name.label("transaction_counterparty_name"),
            transactions.c.description.label("transaction_description"),
            transactions.c.bank_reference.label("transaction_bank_reference"),
            transactions.c.reconciliation_status.label("transaction_reconciliation_status"),
            _match_allocation_value_subquery(
                reconciliation_allocations.c.allocation_group_id
            ).label("allocation_group_id"),
            _match_allocation_value_subquery(reconciliation_allocations.c.status).label(
                "allocation_status"
            ),
            _match_allocation_sum_subquery().label("allocation_amount_minor"),
            _match_allocation_value_subquery(reconciliation_allocations.c.currency).label(
                "allocation_currency"
            ),
            _match_allocation_count_subquery().label("allocation_line_count"),
        )
        .select_from(from_clause)
        .order_by(
            approval_transaction_matches.c.updated_at.desc(),
            approval_transaction_matches.c.id.desc(),
        )
    )


def _apply_reconciliation_workbench_filters(
    statement: Select[tuple[object, ...]],
    *,
    company_id: str,
    status: str | None,
) -> Select[tuple[object, ...]]:
    """对 Reconciliation 工作台统一施加租户与状态过滤。"""

    scoped_statement = statement.where(approval_transaction_matches.c.company_id == company_id)
    if status is not None:
        scoped_statement = scoped_statement.where(
            approval_transaction_matches.c.reconciliation_status == status
        )
    return scoped_statement


def _match_allocation_base_filters():
    """返回 workbench allocation 摘要使用的相关子查询过滤条件。"""

    return (
        reconciliation_allocations.c.company_id == approval_transaction_matches.c.company_id,
        reconciliation_allocations.c.source_object_type == "approval_ticket",
        reconciliation_allocations.c.source_object_id
        == approval_transaction_matches.c.approval_ticket_id,
        reconciliation_allocations.c.bank_transaction_id
        == approval_transaction_matches.c.transaction_id,
        reconciliation_allocations.c.status != "cancelled",
    )


def _match_allocation_value_subquery(column: object):
    """读取匹配行对应 active allocation 的单列摘要。"""

    return (
        select(column)
        .where(*_match_allocation_base_filters())
        .order_by(
            (reconciliation_allocations.c.status == "confirmed").desc(),
            reconciliation_allocations.c.confirmed_at.desc(),
            reconciliation_allocations.c.updated_at.desc(),
            reconciliation_allocations.c.id.desc(),
        )
        .limit(1)
        .scalar_subquery()
    )


def _match_allocation_sum_subquery():
    """统计匹配行对应 active allocation 的总金额。"""

    return (
        select(func.coalesce(func.sum(reconciliation_allocations.c.allocated_amount_minor), 0))
        .where(*_match_allocation_base_filters())
        .scalar_subquery()
    )


def _match_allocation_count_subquery():
    """统计匹配行对应 active allocation 分录数。"""

    return (
        select(func.count(reconciliation_allocations.c.id))
        .where(*_match_allocation_base_filters())
        .scalar_subquery()
    )


def _resolve_approval_match_table(connection: Connection) -> Table | None:
    """解析当前数据库里可用的审批-流水匹配表。"""

    # AI 编辑注释：线上数据库当前仍保留旧表名 `invoice_transaction_matches`，
    # 但运行时代码语义已经切到“审批单-流水匹配”。为了不要求线上立刻改库，
    # 查询与写入在同一个存储层入口做表名探测：优先使用新表，旧表存在时反射旧表；
    # 两张表都不存在时，只读交易视图退化为空匹配摘要，避免辅助表缺失拖垮流水列表。
    table_names = set(inspect(connection).get_table_names())
    if approval_transaction_matches.name in table_names:
        return approval_transaction_matches
    if "invoice_transaction_matches" in table_names:
        return Table("invoice_transaction_matches", MetaData(), autoload_with=connection)
    return None


def _apply_transaction_view_filters(
    statement: Select[tuple[object, ...]],
    *,
    company_id: str,
    period_from: datetime | None,
    period_to: datetime | None,
    classification_status: str | None,
    reconciliation_status: str | None,
) -> Select[tuple[object, ...]]:
    """对交易视图统一施加 company / status / period 过滤。"""

    scoped_statement = statement.where(transactions.c.company_id == company_id)
    if period_from is not None:
        scoped_statement = scoped_statement.where(transactions.c.booked_at >= period_from)
    if period_to is not None:
        scoped_statement = scoped_statement.where(transactions.c.booked_at <= period_to)
    if classification_status is not None:
        scoped_statement = scoped_statement.where(
            classifications.c.classification_status == classification_status
        )
    if reconciliation_status is not None:
        scoped_statement = scoped_statement.where(
            transactions.c.reconciliation_status == reconciliation_status
        )
    return scoped_statement


def get_classification_by_transaction(
    connection: Connection,
    transaction_id: str,
) -> RowMapping | None:
    return (
        connection.execute(
            select(classifications).where(classifications.c.transaction_id == transaction_id)
        )
        .mappings()
        .one_or_none()
    )


def upsert_classification(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
    invoice_id: str | None,
    pcg_code: str | None,
    pcg_name_fr: str | None,
    pcg_name_en: str | None,
    classification_status: str,
    reconciliation_status: str | None,
    confidence: float | None,
    source: str | None,
    reasoning: str | None,
    matched_rule_id: str | None,
    industry_type: str | None,
    created_by: str,
) -> RowMapping:
    """插入或更新单笔流水的正式分类结果。

    这里统一维护 `version_no` 与 `updated_at`，保证自动分类、LLM fallback 与人工修正
    最终都落到同一张正式分类表，而不是由调用方各自拼接更新逻辑。
    """

    existing = get_classification_by_transaction(connection, transaction_id)
    # 中文注释：`pcg_name_zh` 必须和 `pcg_categories.display_name_zh` 同源，
    # 因此在正式写表前统一查一次主数据，避免不同入口各写各的中文名。
    pcg_name_zh = _load_classification_pcg_name_zh(connection, pcg_code=pcg_code)
    values = {
        "company_id": company_id,
        "transaction_id": transaction_id,
        "invoice_id": invoice_id,
        "pcg_code": pcg_code,
        "pcg_name_fr": pcg_name_fr,
        "pcg_name_en": pcg_name_en,
        "pcg_name_zh": pcg_name_zh,
        "classification_status": classification_status,
        "reconciliation_status": reconciliation_status,
        "confidence": confidence,
        "source": source,
        "reasoning": reasoning,
        "matched_rule_id": matched_rule_id,
        "industry_type": industry_type,
        "created_by": created_by,
        "status": classification_status,
        "updated_at": datetime.utcnow(),
    }
    if existing is None:
        connection.execute(
            classifications.insert().values(
                id=f"classification:{transaction_id}",
                version_no=1,
                created_at=datetime.utcnow(),
                **values,
            )
        )
    else:
        connection.execute(
            update(classifications)
            .where(classifications.c.id == existing["id"])
            .values(
                version_no=int(existing["version_no"]) + 1,
                **values,
            )
        )
    return (
        connection.execute(
            select(classifications).where(classifications.c.transaction_id == transaction_id)
        )
        .mappings()
        .one()
    )


def list_match_candidate_approvals(
    company_id: str,
    *,
    approval_ticket_id: str | None,
) -> list[RowMapping]:
    """列出自动对账可消费的审批单候选。"""

    statement = select(approval_tickets).where(approval_tickets.c.company_id == company_id)
    if approval_ticket_id is not None:
        statement = statement.where(approval_tickets.c.id == approval_ticket_id)
    else:
        statement = statement.where(approval_tickets.c.matched_transaction_id.is_(None))
    statement = statement.order_by(approval_tickets.c.created_at.asc(), approval_tickets.c.id.asc())
    with get_engine().begin() as connection:
        return list(connection.execute(statement).mappings().all())


def list_match_candidate_transactions(
    company_id: str,
    *,
    transaction_id: str | None,
) -> list[RowMapping]:
    """列出自动对账可消费的流水候选。"""

    statement = select(transactions).where(transactions.c.company_id == company_id)
    if transaction_id is not None:
        statement = statement.where(transactions.c.id == transaction_id)
    statement = statement.order_by(transactions.c.booked_at.asc(), transactions.c.id.asc())
    with get_engine().begin() as connection:
        return list(connection.execute(statement).mappings().all())


def load_latest_match_for_transaction(
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    with get_engine().begin() as connection:
        match_table = _resolve_approval_match_table(connection)
        if match_table is None:
            return None
        return (
            connection.execute(
                select(match_table)
                .where(
                    match_table.c.company_id == company_id,
                    match_table.c.transaction_id == transaction_id,
                )
                .order_by(
                    match_table.c.created_at.desc(),
                    match_table.c.id.desc(),
                )
            )
            .mappings()
            .first()
        )


def list_confirmed_allocations_for_transaction(
    company_id: str,
    transaction_id: str,
) -> list[RowMapping]:
    """读取某笔流水已确认的 allocation。"""

    with get_engine().begin() as connection:
        return list(
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.company_id == company_id,
                    reconciliation_allocations.c.bank_transaction_id == transaction_id,
                    reconciliation_allocations.c.status == "confirmed",
                )
            )
            .mappings()
            .all()
        )


def list_allocations_for_group(
    company_id: str,
    allocation_group_id: str,
) -> list[RowMapping]:
    """读取某个 allocation_group 下的全部分摊记录。"""

    with get_engine().begin() as connection:
        return list(
            connection.execute(
                select(reconciliation_allocations).where(
                    reconciliation_allocations.c.company_id == company_id,
                    reconciliation_allocations.c.allocation_group_id == allocation_group_id,
                )
            )
            .mappings()
            .all()
        )


def list_active_allocations_for_approval(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
) -> list[RowMapping]:
    return list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.source_object_type == "approval_ticket",
                reconciliation_allocations.c.source_object_id == approval_ticket_id,
                reconciliation_allocations.c.status != "cancelled",
            )
        )
        .mappings()
        .all()
    )


def list_active_allocations_for_transaction(
    connection: Connection,
    *,
    company_id: str,
    transaction_id: str,
) -> list[RowMapping]:
    return list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.bank_transaction_id == transaction_id,
                reconciliation_allocations.c.status != "cancelled",
            )
        )
        .mappings()
        .all()
    )


def list_approvals_by_transaction(
    company_id: str,
    transaction_id: str,
) -> list[RowMapping]:
    """按流水反查相关审批单。

    优先读取 reconciliation_allocations 里的正式关联；若历史数据尚未分摊化，则回退到
    `matched_transaction_id`，保证 readiness 与旧数据兼容。
    """

    with get_engine().begin() as connection:
        rows = list(
            connection.execute(
                select(approval_tickets)
                .select_from(
                    approval_tickets.join(
                        reconciliation_allocations,
                        (
                            reconciliation_allocations.c.source_object_type == "approval_ticket"
                        )
                        & (
                            reconciliation_allocations.c.source_object_id
                            == approval_tickets.c.id
                        ),
                    )
                )
                .where(
                    approval_tickets.c.company_id == company_id,
                    reconciliation_allocations.c.company_id == company_id,
                    reconciliation_allocations.c.bank_transaction_id == transaction_id,
                    reconciliation_allocations.c.status != "cancelled",
                )
                .order_by(approval_tickets.c.id.asc())
            )
            .mappings()
            .all()
        )
        if rows:
            return rows
        return list(
            connection.execute(
                select(approval_tickets).where(
                    approval_tickets.c.company_id == company_id,
                    approval_tickets.c.matched_transaction_id == transaction_id,
                )
            )
            .mappings()
            .all()
        )


def load_approval_by_transaction(
    company_id: str,
    transaction_id: str,
) -> RowMapping | None:
    approvals = list_approvals_by_transaction(company_id, transaction_id)
    if not approvals:
        return None
    return approvals[0]


def upsert_approval_transaction_match(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str | None,
    transaction_id: str | None,
    batch_id: str,
    match_status: str,
    reconciliation_status: str,
    score: float | None,
    match_confidence: str | None,
    match_source: str | None,
    candidate_rank: int | None,
    collision_group_key: str | None,
    notes: str | None,
) -> RowMapping:
    """插入或更新审批单与流水的匹配记录。

    中文注释：匹配表现在只承载“审批单 <-> 银行流水”的正式物理匹配真相。
    审批单下挂了哪些票据证据，应继续回到 `approval_tickets.evidence_source_file_ids`
    与 OCR evidence resolver 读取，不能再在这里压扁成单张 invoice 关联。
    """

    match_table = _resolve_approval_match_table(connection)
    if match_table is None:
        raise RuntimeError("approval transaction match table is not available")

    existing = (
        connection.execute(
            select(match_table).where(
                match_table.c.company_id == company_id,
                match_table.c.approval_ticket_id == approval_ticket_id,
                match_table.c.transaction_id == transaction_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    values = {
        "company_id": company_id,
        "approval_ticket_id": approval_ticket_id,
        "transaction_id": transaction_id,
        "batch_id": batch_id,
        "match_status": match_status,
        "reconciliation_status": reconciliation_status,
        "score": score,
        "match_confidence": match_confidence,
        "match_source": match_source,
        "candidate_rank": candidate_rank,
        "collision_group_key": collision_group_key,
        "notes": notes,
        "updated_at": datetime.utcnow(),
    }
    if existing is None:
        connection.execute(
            match_table.insert().values(
                id=f"match:{uuid4()}",
                created_at=datetime.utcnow(),
                **values,
            )
        )
    else:
        connection.execute(
            update(match_table)
            .where(match_table.c.id == existing["id"])
            .values(**values)
        )
    return (
        connection.execute(
            select(match_table).where(
                match_table.c.company_id == company_id,
                match_table.c.approval_ticket_id == approval_ticket_id,
                match_table.c.transaction_id == transaction_id,
            )
        )
        .mappings()
        .one()
    )


def supersede_stale_reconciliation_truth(
    connection: Connection,
    *,
    company_id: str,
    approval_ticket_id: str,
    keep_transaction_id: str,
) -> None:
    """撤销旧的自动匹配真相，只保留当前最新 transaction。

    这是 reconciliation 的 backstop：当同一审批单重新命中新流水时，旧 match、
    旧 allocation 与旧流水状态都必须同步失效，避免一个审批单同时挂在两笔流水上。
    """

    match_table = _resolve_approval_match_table(connection)
    if match_table is None:
        return

    stale_matches = list(
        connection.execute(
            select(match_table).where(
                match_table.c.company_id == company_id,
                match_table.c.approval_ticket_id == approval_ticket_id,
                match_table.c.transaction_id.is_not(None),
                match_table.c.transaction_id != keep_transaction_id,
            )
        )
        .mappings()
        .all()
    )
    stale_transaction_ids = [
        str(row["transaction_id"])
        for row in stale_matches
        if row.get("transaction_id") is not None
    ]

    if stale_transaction_ids:
        # 先把被替换流水的聚合状态回落为 pending，后续如仍有有效 allocation，
        # 上层会再根据正式 truth 重新回刷。
        connection.execute(
            update(transactions)
            .where(transactions.c.id.in_(stale_transaction_ids))
            .values(
                reconciliation_status="pending",
                updated_at=datetime.utcnow(),
            )
        )

    for row in stale_matches:
        existing_notes = str(row["notes"]) if row.get("notes") else ""
        superseded_notes = (
            f"{existing_notes}; superseded by a newer reconciliation match"
            if existing_notes
            else "superseded by a newer reconciliation match"
        )
        connection.execute(
            update(match_table)
            .where(match_table.c.id == row["id"])
            .values(
                transaction_id=None,
                match_status="no_match",
                reconciliation_status="Missing_Transaction",
                score=None,
                match_confidence=None,
                match_source=None,
                candidate_rank=None,
                collision_group_key=None,
                notes=superseded_notes,
                updated_at=datetime.utcnow(),
            )
        )

    connection.execute(
        update(reconciliation_allocations)
        .where(
            reconciliation_allocations.c.company_id == company_id,
            reconciliation_allocations.c.source_object_type == "approval_ticket",
            reconciliation_allocations.c.source_object_id == approval_ticket_id,
            reconciliation_allocations.c.bank_transaction_id != keep_transaction_id,
            reconciliation_allocations.c.status != "cancelled",
        )
        .values(
            status="cancelled",
            updated_at=datetime.utcnow(),
        )
    )


def upsert_reconciliation_allocation(
    connection: Connection,
    *,
    allocation_group_id: str,
    company_id: str,
    source_object_type: str,
    source_object_id: str,
    source_line_id: str | None = None,
    approval_ticket_id: str | None = None,
    invoice_id: str | None = None,
    source_file_id: str | None = None,
    bank_transaction_id: str,
    allocated_amount_minor: int,
    currency: str,
    allocation_direction: str,
    allocated_pcg_code: str | None = None,
    allocation_basis: str | None = None,
    match_mode: str,
    match_evidence_json: dict[str, object] | None,
    confidence: float | None,
    confirmed_by: str | None,
    confirmed_at: datetime | None,
    status: str,
) -> RowMapping:
    """插入或更新正式 allocation 记录。"""

    resolved_source_line_id = source_line_id or source_object_id
    resolved_approval_ticket_id = (
        approval_ticket_id
        if approval_ticket_id is not None
        else source_object_id
        if source_object_type == "approval_ticket"
        else None
    )
    existing = (
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.allocation_group_id == allocation_group_id,
                reconciliation_allocations.c.source_object_type == source_object_type,
                reconciliation_allocations.c.source_object_id == source_object_id,
                reconciliation_allocations.c.source_line_id == resolved_source_line_id,
                reconciliation_allocations.c.bank_transaction_id == bank_transaction_id,
            )
        )
        .mappings()
        .one_or_none()
    )
    values = {
        "allocation_group_id": allocation_group_id,
        "company_id": company_id,
        "source_object_type": source_object_type,
        "source_object_id": source_object_id,
        "source_line_id": resolved_source_line_id,
        "approval_ticket_id": resolved_approval_ticket_id,
        "invoice_id": invoice_id,
        "source_file_id": source_file_id,
        "bank_transaction_id": bank_transaction_id,
        "allocated_amount_minor": allocated_amount_minor,
        "currency": currency,
        "allocation_direction": allocation_direction,
        "allocated_pcg_code": allocated_pcg_code,
        "allocation_basis": allocation_basis,
        "match_mode": match_mode,
        "match_evidence_json": match_evidence_json,
        "confidence": confidence,
        "confirmed_by": confirmed_by,
        "confirmed_at": confirmed_at,
        "status": status,
        "updated_at": datetime.utcnow(),
    }
    if existing is None:
        connection.execute(
            reconciliation_allocations.insert().values(
                id=f"allocation:{uuid4()}",
                created_at=datetime.utcnow(),
                **values,
            )
        )
    else:
        connection.execute(
            update(reconciliation_allocations)
            .where(reconciliation_allocations.c.id == existing["id"])
            .values(**values)
        )
    return (
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.allocation_group_id == allocation_group_id,
                reconciliation_allocations.c.source_object_type == source_object_type,
                reconciliation_allocations.c.source_object_id == source_object_id,
                reconciliation_allocations.c.source_line_id == resolved_source_line_id,
                reconciliation_allocations.c.bank_transaction_id == bank_transaction_id,
            )
        )
        .mappings()
        .one()
    )


def cancel_allocations_not_in_group(
    connection: Connection,
    *,
    company_id: str,
    allocation_group_id: str,
    keep_pairs: set[tuple[str, str]],
    keep_line_keys: set[tuple[str, str, str]] | None = None,
) -> list[RowMapping]:
    """取消当前 allocation group 中未被本次请求保留的分摊记录。"""

    existing_rows = list(
        connection.execute(
            select(reconciliation_allocations).where(
                reconciliation_allocations.c.company_id == company_id,
                reconciliation_allocations.c.allocation_group_id == allocation_group_id,
                reconciliation_allocations.c.status != "cancelled",
            )
        )
        .mappings()
        .all()
    )
    cancelled_rows: list[RowMapping] = []
    for row in existing_rows:
        pair = (str(row["source_object_id"]), str(row["bank_transaction_id"]))
        line_key = (
            str(row["source_object_id"]),
            str(row["bank_transaction_id"]),
            str(row.get("source_line_id") or row["source_object_id"]),
        )
        if keep_line_keys is not None:
            if line_key in keep_line_keys:
                continue
        elif pair in keep_pairs:
            continue
        cancelled_rows.append(row)
        connection.execute(
            update(reconciliation_allocations)
            .where(reconciliation_allocations.c.id == row["id"])
            .values(
                status="cancelled",
                updated_at=datetime.utcnow(),
            )
        )
    return cancelled_rows


def update_approval_ticket_match(
    connection: Connection,
    *,
    approval_ticket_id: str,
    matched_transaction_id: str | None,
    reconciliation_status: str | None,
    match_score: int | None,
    match_source: str | None,
) -> None:
    """回写审批单侧的聚合对账状态。"""

    connection.execute(
        update(approval_tickets)
        .where(approval_tickets.c.id == approval_ticket_id)
        .values(
            matched_transaction_id=matched_transaction_id,
            reconciliation_status=reconciliation_status,
            match_score=match_score,
            match_source=match_source,
            updated_at=datetime.utcnow(),
        )
    )


def update_transaction_reconciliation_status(
    connection: Connection,
    *,
    transaction_id: str,
    reconciliation_status: str,
) -> None:
    """回写流水侧的聚合对账状态。"""

    connection.execute(
        update(transactions)
        .where(transactions.c.id == transaction_id)
        .values(
            reconciliation_status=reconciliation_status,
            updated_at=datetime.utcnow(),
        )
    )
