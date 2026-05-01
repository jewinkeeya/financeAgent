"""Posting API 编排与查询桥接层。

这个模块把 Router 与底层 posting 服务隔开：
1. `prepare/run` 入口统一走会计事件准备与正式过账服务；
2. 查询入口把 `approval_posting_links`、`journal_entries` 适配成
   对外 contract（接口响应约定）；
3. collection/revenue bridge 的追溯信息在这里按 ticket 粒度汇总回显。

它不直接生成分录，也不自己维护 SQL 真相，只负责应用层编排与响应聚合。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException, status
from sqlalchemy.engine import Connection, RowMapping

from keeya_api.application.accounting_event_service import (
    prepare_posting,
    to_prepare_response,
)
from keeya_api.application.journal_posting_service import (
    get_journal_entry_response,
    post_prepared_events,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.posting_store import (
    get_approval_ticket,
    get_collection_revenue_link,
    get_posting_link_by_ticket,
    list_collection_revenue_links_for_collection_ticket,
    list_collection_revenue_links_for_revenue_ticket,
    upsert_collection_revenue_link,
)
from keeya_api.infra.telemetry import (
    log_backend_task_lifecycle_events,
    normalize_backend_task_role,
)
from keeya_api.utils.posting import build_stable_object_id
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalPostingLinkResponseContract,
    CollectionRevenueBridgeLinkContract,
    CollectionRevenueBridgeTraceabilityContract,
    CollectionRevenueLinkUpsertRequestContract,
    JournalEntryResponseContract,
    PostingPrepareRequestContract,
    PostingPrepareResponseContract,
    PostingRunRequestContract,
    PostingRunResponseContract,
)
from keeya_domain import ApprovalPostingStatus

logger = logging.getLogger(__name__)

POSTING_MODULE_NAME = "reporting"
RUN_POSTING_TOOL_NAME = "run_posting"


def handle_prepare_posting(
    *,
    auth_context: AuthContext,
    request: PostingPrepareRequestContract,
) -> PostingPrepareResponseContract:
    """处理 `/api/posting/prepare`。

    prepare 入口用于提前暴露 skipped reason、posting link 和 prepared events，
    让调用方在真正 run 之前就能看到当前审批/交易是否满足过账前置条件。
    """

    with get_engine().begin() as connection:
        prepared = prepare_posting(
            connection=connection,
            auth_context=auth_context,
            request=request,
        )
        return to_prepare_response(prepared)


def handle_run_posting(
    *,
    auth_context: AuthContext,
    request: PostingRunRequestContract,
) -> PostingRunResponseContract:
    """处理 `/api/posting/run`。

    run 先复用 prepare 逻辑校验前置条件，再在同一事务里写正式凭证，
    从而保证准备结果与实际落账使用的是同一套判断与幂等键。
    """

    prepare_request = PostingPrepareRequestContract.model_validate(request.model_dump())
    with get_engine().begin() as connection:
        prepared = prepare_posting(
            connection=connection,
            auth_context=auth_context,
            request=prepare_request,
        )
        if prepared.skipped_reason_codes:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "posting prerequisites are not satisfied",
                    "reason_codes": prepared.skipped_reason_codes,
                },
            )
        # prepare 与 run 共用同一组 prepared_event_rows，确保幂等键、模板与 bridge 追溯
        # 不会因为再次拼装参数而出现两套口径。
        posted_result = post_prepared_events(
            connection=connection,
            company_id=request.company_id,
            prepared_event_rows=prepared.prepared_event_rows,
        )
        # AI 编辑注释：transaction 入口也可能通过 allocation_group 关联多张审批单。
        # journal 写完后统一重跑 prepare，让 approval_posting_links 根据已 posted
        # 的 accounting_events 刷新为 posted；否则只有 approval_ticket_id 入口会更新桥接状态。
        refreshed = prepare_posting(
            connection=connection,
            auth_context=auth_context,
            request=prepare_request,
        )
        posting_status = (
            refreshed.posting_status.value
            if refreshed.posting_status
            else posted_result.posting_status.value
        )
        response = PostingRunResponseContract(
            company_id=request.company_id,
            posting_status=posting_status,
            # 中文注释：
            # 这里返回的是 `accounting_events` 的主键集合，因此必须显式对齐到
            # 新列名 `event_id`；posted entry 仍然沿用 `journal_entries.id`。
            event_ids=[str(row["event_id"]) for row in posted_result.event_rows],
            posted_entry_ids=[str(row["id"]) for row in posted_result.entry_rows],
            skipped_reason_codes=[],
        )
    log_backend_task_lifecycle_events(
        logger=logger,
        message_template="posting_telemetry %s",
        module=POSTING_MODULE_NAME,
        company_id=auth_context.company_id,
        role=normalize_backend_task_role(auth_context.role.value),
        channel=auth_context.channel.value,
        tool_name=RUN_POSTING_TOOL_NAME,
        business_ref_type=_posting_business_ref_type(request),
        business_ref_id=_posting_business_ref_id(request),
        job_type="posting_run",
    )
    return response


def get_posting_link_detail(
    *,
    auth_context: AuthContext,
    ticket_id: str,
) -> ApprovalPostingLinkResponseContract:
    """读取审批单的 posting bridge 详情。

    该接口面向“审批单为何已过账/未过账、关联到哪些凭证、是否存在 collection-revenue bridge”
    这类追溯场景，因此会把 posting refs 与 bridge traceability 一并展开。
    """

    with get_engine().begin() as connection:
        link_row = get_posting_link_by_ticket(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        if link_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="posting link not found",
            )
        posting_refs = (
            link_row["posting_refs_json"]
            if isinstance(link_row["posting_refs_json"], dict)
            else {}
        )
        approval_ticket_row = get_approval_ticket(
            connection,
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        )
        return ApprovalPostingLinkResponseContract(
            link_id=str(link_row["id"]),
            company_id=str(link_row["company_id"]),
            ticket_id=str(link_row["ticket_id"]),
            ticket_type=str(link_row["ticket_type"]),
            allocation_group_id=_nullable_str(link_row.get("allocation_group_id")),
            payment_execution_ref=_nullable_str(link_row.get("payment_execution_ref")),
            payment_export_batch_no=_nullable_str(link_row.get("payment_export_batch_no")),
            approval_display_ref=_nullable_str(link_row.get("approval_display_ref")),
            bank_reference_json=(
                link_row["bank_reference_json"]
                if isinstance(link_row["bank_reference_json"], dict)
                else None
            ),
            posting_status=ApprovalPostingStatus(str(link_row["posting_status"])),
            posting_refs=posting_refs,
            last_posted_at=_nullable_datetime(link_row.get("last_posted_at")),
            collection_revenue_bridge=_build_collection_revenue_bridge_traceability(
                connection=connection,
                company_id=auth_context.company_id,
                ticket_id=ticket_id,
                approval_ticket_row=approval_ticket_row,
                fallback_ticket_type=str(link_row["ticket_type"]),
            ),
        )


def get_journal_entry_detail(
    *,
    auth_context: AuthContext,
    entry_id: str,
) -> JournalEntryResponseContract:
    """读取单张正式凭证详情。"""

    with get_engine().begin() as connection:
        return get_journal_entry_response(
            connection=connection,
            company_id=auth_context.company_id,
            entry_id=entry_id,
        )


def upsert_collection_revenue_link_detail(
    *,
    auth_context: AuthContext,
    request: CollectionRevenueLinkUpsertRequestContract,
) -> CollectionRevenueBridgeLinkContract:
    """创建或更新一条 collection/revenue bridge。

    这里把 PRD16 的“财务人工关联”落成正式写入口：
    1. 先校验 collection/revenue 两张审批单都存在且类型正确；
    2. 再按 ticket pair 做幂等 upsert；
    3. 已存在的 bridge 保留首个 linked_by / linked_at，避免重复点击把审计起点冲掉。
    """

    with get_engine().begin() as connection:
        collection_ticket_row = get_approval_ticket(
            connection,
            company_id=request.company_id,
            ticket_id=request.collection_ticket_id,
        )
        if collection_ticket_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="collection ticket not found",
            )
        revenue_ticket_row = get_approval_ticket(
            connection,
            company_id=request.company_id,
            ticket_id=request.revenue_ticket_id,
        )
        if revenue_ticket_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="revenue ticket not found",
            )
        _assert_collection_revenue_link_ticket_types(
            collection_ticket_row=collection_ticket_row,
            revenue_ticket_row=revenue_ticket_row,
        )
        existing_link = get_collection_revenue_link(
            connection,
            company_id=request.company_id,
            collection_ticket_id=request.collection_ticket_id,
            revenue_ticket_id=request.revenue_ticket_id,
        )
        link_row = upsert_collection_revenue_link(
            connection,
            link_id=build_stable_object_id(
                "crlink_",
                request.company_id,
                request.collection_ticket_id,
                request.revenue_ticket_id,
            ),
            values={
                "company_id": request.company_id,
                "collection_ticket_id": request.collection_ticket_id,
                "revenue_ticket_id": request.revenue_ticket_id,
                "link_type": request.link_type,
                "linked_by": (
                    _nullable_str(existing_link.get("linked_by"))
                    if isinstance(existing_link, Mapping)
                    else auth_context.actor_id
                )
                or auth_context.actor_id,
                "linked_at": (
                    existing_link.get("linked_at")
                    if (
                        isinstance(existing_link, Mapping)
                        and existing_link.get("linked_at") is not None
                    )
                    else datetime.now(UTC)
                ),
                "notes": (
                    request.notes
                    if request.notes is not None
                    else (
                        _nullable_str(existing_link.get("notes"))
                        if isinstance(existing_link, Mapping)
                        else None
                    )
                ),
            },
        )
        return _to_collection_revenue_bridge_link_contract(link_row)


def _nullable_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _nullable_datetime(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _posting_business_ref_type(request: PostingRunRequestContract) -> str:
    if request.approval_ticket_id is not None:
        return "approval_ticket"
    return "transaction"


def _posting_business_ref_id(request: PostingRunRequestContract) -> str:
    if request.approval_ticket_id is not None:
        return request.approval_ticket_id
    if request.transaction_id is None:
        raise ValueError("posting run request missing business reference")
    return request.transaction_id


def _assert_collection_revenue_link_ticket_types(
    *,
    collection_ticket_row: RowMapping,
    revenue_ticket_row: RowMapping,
) -> None:
    collection_ticket_type = str(collection_ticket_row["ticket_type"])
    revenue_ticket_type = str(revenue_ticket_row["ticket_type"])
    if collection_ticket_type != "customer_collection":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="collection ticket must use customer_collection ticket_type",
        )
    if revenue_ticket_type != "revenue":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="revenue ticket must use revenue ticket_type",
        )


def _build_collection_revenue_bridge_traceability(
    *,
    connection: Connection,
    company_id: str,
    ticket_id: str,
    approval_ticket_row: RowMapping | None,
    fallback_ticket_type: str,
) -> CollectionRevenueBridgeTraceabilityContract | None:
    """按当前 ticket 类型决定是否外显 bridge traceability。

    这里显式只认 `approval_tickets.ticket_type` 的 runtime 口径：
    - `customer_collection` 视为 collection 侧；
    - `revenue` 视为 revenue 侧。
    其他票据类型直接返回 `None`，从而保证 expense / reimbursement / vendor payment
    这些既有 posting 主链不会平白引入新的 bridge 依赖。
    """

    ticket_type = fallback_ticket_type
    if isinstance(approval_ticket_row, Mapping):
        ticket_type = str(approval_ticket_row.get("ticket_type") or fallback_ticket_type)
    elif approval_ticket_row is not None:
        ticket_type = str(getattr(approval_ticket_row, "ticket_type", fallback_ticket_type))

    if ticket_type == "customer_collection":
        link_rows = list_collection_revenue_links_for_collection_ticket(
            connection,
            company_id=company_id,
            collection_ticket_id=ticket_id,
        )
        ticket_role: Literal["collection", "revenue"] = "collection"
    elif ticket_type == "revenue":
        link_rows = list_collection_revenue_links_for_revenue_ticket(
            connection,
            company_id=company_id,
            revenue_ticket_id=ticket_id,
        )
        ticket_role = "revenue"
    else:
        return None

    # 这里禁止使用 allocation 或 posting refs 做“补猜”。
    # 没有 bridge rows 就显式返回 missing，让调用方知道当前 traceability
    # 还缺 collection-to-revenue 真相，而不是误以为系统已经能从别的对象推导出来。
    if not link_rows:
        return CollectionRevenueBridgeTraceabilityContract(
            applicable=True,
            ticket_role=ticket_role,
            status="missing",
            warning_codes=["collection_revenue_bridge_missing"],
            links=[],
        )
    return CollectionRevenueBridgeTraceabilityContract(
        applicable=True,
        ticket_role=ticket_role,
        status="linked",
        warning_codes=[],
        links=[_to_collection_revenue_bridge_link_contract(row) for row in link_rows],
    )


def _to_collection_revenue_bridge_link_contract(
    row: object,
) -> CollectionRevenueBridgeLinkContract:
    """把 bridge row 适配为外显 contract（bridge 响应约定）。

    并显式维持 ticket-pair 粒度。
    """

    if not isinstance(row, Mapping):
        raise TypeError("collection revenue bridge row must be a mapping")
    return CollectionRevenueBridgeLinkContract(
        link_id=str(row["id"]),
        collection_ticket_id=str(row["collection_ticket_id"]),
        revenue_ticket_id=str(row["revenue_ticket_id"]),
        link_type=str(row["link_type"]),
        linked_by=_nullable_str(row.get("linked_by")),
        linked_at=_nullable_datetime(row.get("linked_at")),
        notes=_nullable_str(row.get("notes")),
    )
