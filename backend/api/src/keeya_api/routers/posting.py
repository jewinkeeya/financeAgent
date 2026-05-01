"""Posting API 路由层。

这个文件只负责 HTTP 协议适配：
1. 暴露 prepare/run 与查询接口；
2. 在写入和读取前调用 secondary access guard；
3. 把请求/响应 contract（接口入参与出参约定）交给 application 层处理。

它不参与会计事件准备、正式过账或 bridge 聚合逻辑。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from keeya_api.application.posting_bridge import (
    get_journal_entry_detail,
    get_posting_link_detail,
    handle_prepare_posting,
    handle_run_posting,
    upsert_collection_revenue_link_detail,
)
from keeya_api.application.posting_flow_query import (
    get_posting_flow_detail,
    list_posting_flow,
)
from keeya_api.auth.dependencies import (
    AUTH_CONTEXT_DEPENDENCY,
    auth_guard,
    authorize_secondary_access,
    resolve_journal_entry_policy_target,
    resolve_posting_link_policy_target,
    resolve_posting_write_policy_target,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ApprovalPostingLinkResponseContract,
    CollectionRevenueBridgeLinkContract,
    CollectionRevenueLinkUpsertRequestContract,
    JournalEntryResponseContract,
    PostingPrepareRequestContract,
    PostingPrepareResponseContract,
    PostingRunRequestContract,
    PostingRunResponseContract,
)

router = APIRouter(prefix="/api", tags=["posting"])

POSTING_READ_AUTH = AUTH_CONTEXT_DEPENDENCY
PostingFlowStatus = Literal[
    "not_started",
    "draft",
    "pending_posting",
    "partially_posted",
    "posted",
    "reversed",
]
POSTING_FLOW_READ_AUTH = Depends(
    auth_guard(required_actions=("posting.view",), share_mode="deny")
)


@router.post("/posting/prepare", response_model=PostingPrepareResponseContract)
def prepare_posting_route(
    http_request: Request,
    request: PostingPrepareRequestContract,
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> PostingPrepareResponseContract:
    """准备正式过账所需的会计事件草稿。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="posting.prepare.write",
        required_actions=("posting.run",),
        target=resolve_posting_write_policy_target(
            company_id=request.company_id,
            approval_ticket_id=request.approval_ticket_id,
            transaction_id=request.transaction_id,
        ),
    )
    return handle_prepare_posting(auth_context=guarded_context, request=request)


@router.post("/posting/run", response_model=PostingRunResponseContract)
def run_posting_route(
    http_request: Request,
    request: PostingRunRequestContract,
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> PostingRunResponseContract:
    """执行正式过账。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="posting.run.write",
        required_actions=("posting.run",),
        target=resolve_posting_write_policy_target(
            company_id=request.company_id,
            approval_ticket_id=request.approval_ticket_id,
            transaction_id=request.transaction_id,
        ),
    )
    try:
        return handle_run_posting(auth_context=guarded_context, request=request)
    except HTTPException as exc:
        if exc.status_code == 409 and isinstance(exc.detail, dict):
            detail = dict(exc.detail)
            # AI 编辑注释：posting run 失败时只补结构化任务外壳字段，
            # 不把未生成 journal 的失败路径伪装成业务成功；下游 Dashboard/E2E
            # 依赖这些字段区分“HTTP 执行到达”和“业务结果可信”。
            detail.setdefault("business_result_generated", False)
            detail.setdefault(
                "job_id",
                f"posting-run:{request.approval_ticket_id or request.transaction_id or 'unknown'}",
            )
            raise HTTPException(status_code=exc.status_code, detail=detail) from exc
        raise


@router.post(
    "/posting/collection-revenue-links",
    response_model=CollectionRevenueBridgeLinkContract,
)
def upsert_collection_revenue_link_route(
    http_request: Request,
    request: CollectionRevenueLinkUpsertRequestContract,
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> CollectionRevenueBridgeLinkContract:
    """创建或更新 collection/revenue bridge。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="posting.run.write",
        required_actions=("posting.run",),
        target=resolve_posting_link_policy_target(
            company_id=request.company_id,
            ticket_id=request.collection_ticket_id,
        ),
    )
    return upsert_collection_revenue_link_detail(
        auth_context=guarded_context,
        request=request,
    )


@router.get("/posting/flow")
def list_posting_flow_route(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
    status: Annotated[PostingFlowStatus | None, Query()] = None,
    auth_context: AuthContext = POSTING_FLOW_READ_AUTH,
) -> dict[str, object]:
    """读取当前 company 下的 Posting Flow 列表。"""

    # AI 编辑注释：新只读 API 明确只接受 posting.view，不能沿用旧
    # `/posting/links` 的 posting.run fallback。handler 只做参数与鉴权接线，
    # 审批可见性、event/allocation/journal 聚合全部下沉到 application read model。
    return list_posting_flow(
        auth_context=auth_context,
        page=page,
        page_size=page_size,
        status=status,
    )


@router.get("/posting/flow/{ticket_id}")
def get_posting_flow_route(
    ticket_id: str,
    auth_context: AuthContext = POSTING_FLOW_READ_AUTH,
) -> dict[str, object]:
    """读取单张审批单的 Posting Flow 详情。"""

    # AI 编辑注释：详情页的对象存在性由 company-scoped read model 统一收敛；
    # 不存在、跨公司、审批未通过或 closed rejected 都返回 404，避免通过授权错误
    # 或状态差异泄露审批单是否存在。
    return get_posting_flow_detail(auth_context=auth_context, ticket_id=ticket_id)


@router.get("/posting/links/{ticket_id}", response_model=ApprovalPostingLinkResponseContract)
def get_posting_link_route(
    http_request: Request,
    ticket_id: str,
    auth_context: AuthContext = POSTING_READ_AUTH,
) -> ApprovalPostingLinkResponseContract:
    """读取审批单的 posting bridge 详情。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="posting.link.read",
        required_actions=("posting.view", "posting.run"),
        target=resolve_posting_link_policy_target(
            company_id=auth_context.company_id,
            ticket_id=ticket_id,
        ),
    )
    return get_posting_link_detail(auth_context=guarded_context, ticket_id=ticket_id)


@router.get("/journal-entries/{entry_id}", response_model=JournalEntryResponseContract)
def get_journal_entry_route(
    http_request: Request,
    entry_id: str,
    auth_context: AuthContext = POSTING_READ_AUTH,
) -> JournalEntryResponseContract:
    """读取单张正式凭证详情。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="journal_entry.read",
        required_actions=("posting.view", "posting.run"),
        target=resolve_journal_entry_policy_target(
            company_id=auth_context.company_id,
            entry_id=entry_id,
        ),
    )
    return get_journal_entry_detail(auth_context=guarded_context, entry_id=entry_id)
