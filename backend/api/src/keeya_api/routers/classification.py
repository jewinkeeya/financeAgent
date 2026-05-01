"""分类与对账路由。

本模块只负责把分类目录、交易列表、人工修正、对账、批量分类和 dashboard summary
映射成 HTTP 接口，并复用统一的 secondary access 校验，防止 share/session 绕过
应用层的公司域和动作权限限制。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from keeya_api.application.classification_batch_service import (
    build_dashboard_summary,
    run_classification_batch,
)
from keeya_api.application.classification_detail_service import (
    get_transaction_detail_view,
    list_pcg_category_catalog,
    list_transactions_view,
)
from keeya_api.application.classification_manual_fix_service import (
    upsert_manual_classification,
)
from keeya_api.application.classification_task import (
    ClassificationTaskAcceptedResponseContract,
    submit_classification_task,
    submit_reconciliation_task,
    validate_reconciliation_task_scope,
)
from keeya_api.application.reconciliation_manual_adjust_service import (
    upsert_manual_reconciliation_allocations,
)
from keeya_api.application.reconciliation_match_service import (
    run_reconciliation_matching,
)
from keeya_api.application.reconciliation_transaction_allocation_service import (
    get_transaction_allocation_draft,
    upsert_transaction_reconciliation_allocations,
)
from keeya_api.application.reconciliation_workbench_service import (
    ReconciliationWorkbenchResponse,
    list_reconciliation_workbench,
)
from keeya_api.auth import auth_guard
from keeya_api.auth.dependencies import (
    AUTH_CONTEXT_DEPENDENCY,
    authorize_secondary_access,
    resolve_classification_run_policy_target,
    resolve_dashboard_summary_policy_target,
    resolve_reconciliation_match_policy_target,
    resolve_transaction_collection_policy_target,
    resolve_transaction_policy_target,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ClassificationRunResponseContract,
    DashboardSummaryContract,
    ManualClassificationUpsertRequestContract,
    ManualClassificationUpsertResponseContract,
    ManualReconciliationAllocationRequestContract,
    ManualReconciliationAllocationResponseContract,
    ManualReconciliationTransactionAllocationDraftResponseContract,
    ManualReconciliationTransactionAllocationRequestContract,
    MatchInvoiceRequestContract,
    MatchInvoiceResponseContract,
    PcgCategoryListResponseContract,
    RunClassificationRequestContract,
    TransactionListResponseContract,
)
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api", tags=["classification"])


class TransactionDetailItemResponse(BaseModel):
    id: str
    booked_at: str
    amount_minor: int
    currency: str
    counterparty_name: str | None = None
    description: str | None = None
    bank_reference: str | None = None
    reconciliation_status: str
    classification_status: str | None = None
    pcg_code: str | None = None
    source: str | None = None
    confidence: float | None = None
    reasoning: str | None = None
    # 中文注释：交易详情页的人工作业台需要直接消费后端已经确认过的匹配与分摊投影，
    # 不能让前端再根据 reconciliation_status 或候选数二次推理“是否需要人工介入”。
    # 这里把列表页已有的对账诊断字段同步开放给 detail payload，保证
    # Transactions detail、人工分类、人工分摊抽屉读取的是同一套真相字段。
    approval_ticket_id: str | None = None
    match_status: str | None = None
    match_score: float | None = None
    match_confidence: str | None = None
    match_source: str | None = None
    allocation_group_id: str | None = None
    allocation_status: str | None = None
    allocation_confidence: float | None = None
    candidate_count: int | None = None


class TransactionLinkedInvoiceResponse(BaseModel):
    id: str
    supplier_name: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    amount_minor: int | None = None
    currency: str | None = None


class TransactionDetailResponse(BaseModel):
    transaction: TransactionDetailItemResponse
    approval_ticket_id: str | None = None
    linked_invoice: TransactionLinkedInvoiceResponse | None = None

READ_CLASSIFICATION_AUTH = Depends(
    auth_guard(
        required_actions=("classification.run", "classification.reclassify"),
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SUMMARY_ONLY,
        ),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
        ),
        share_mode="deny",
    )
)

TRANSACTION_CLASSIFY_AUTH = Depends(
    auth_guard(
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SHARE_LIMITED,
        ),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
            MaskingPolicy.STRICT_MASK,
        ),
        share_mode="allow",
    )
)

RECONCILIATION_AUTH = Depends(
    auth_guard(
        required_actions=("reconciliation.run",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
        ),
        share_mode="deny",
    )
)

RUN_CLASSIFICATION_AUTH = Depends(
    auth_guard(
        required_actions=("classification.run",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
        ),
        share_mode="deny",
    )
)

SUMMARY_AUTH = Depends(
    auth_guard(
        required_actions=("report.generate",),
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SUMMARY_ONLY,
        ),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
        ),
        share_mode="deny",
    )
)


@router.get("/pcg-categories", response_model=PcgCategoryListResponseContract)
def get_pcg_categories(
    locale: str = "fr-FR",
    auth_context: AuthContext = READ_CLASSIFICATION_AUTH,
) -> PcgCategoryListResponseContract:
    """获取当前企业可见的 PCG 分类目录。"""

    return list_pcg_category_catalog(auth_context=auth_context, locale=locale)


@router.get("/transactions", response_model=TransactionListResponseContract)
def get_transactions(
    http_request: Request,
    period_from: str | None = Query(default=None),
    period_to: str | None = Query(default=None),
    classification_status: str | None = Query(default=None),
    reconciliation_status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    auth_context: AuthContext = READ_CLASSIFICATION_AUTH,
) -> TransactionListResponseContract:
    """获取交易列表视图。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="transaction.list.read",
        required_actions=("classification.run", "classification.reclassify"),
        target=resolve_transaction_collection_policy_target(company_id=auth_context.company_id),
    )
    return list_transactions_view(
        auth_context=guarded_context,
        period_from=period_from,
        period_to=period_to,
        classification_status=classification_status,
        reconciliation_status=reconciliation_status,
        page=page,
        page_size=page_size,
    )


@router.get("/transactions/{transaction_id}", response_model=TransactionDetailResponse)
def get_transaction_detail(
    http_request: Request,
    transaction_id: str,
    auth_context: AuthContext = READ_CLASSIFICATION_AUTH,
) -> TransactionDetailResponse:
    """获取单笔交易详情视图。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="transaction.detail.read",
        required_actions=("classification.run", "classification.reclassify"),
        target=resolve_transaction_policy_target(
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
        ),
    )
    return TransactionDetailResponse.model_validate(
        get_transaction_detail_view(
            auth_context=guarded_context,
            transaction_id=transaction_id,
        )
    )


@router.put(
    "/transactions/{transaction_id}/classify",
    response_model=ManualClassificationUpsertResponseContract,
)
def classify_transaction(
    http_request: Request,
    transaction_id: str,
    request: ManualClassificationUpsertRequestContract,
    auth_context: AuthContext = TRANSACTION_CLASSIFY_AUTH,
) -> ManualClassificationUpsertResponseContract:
    """提交单笔交易的人工分类修正。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="transaction.classify.write",
        required_actions=("classification.reclassify",),
        target=resolve_transaction_policy_target(
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
        ),
    )
    return upsert_manual_classification(
        auth_context=guarded_context,
        transaction_id=transaction_id,
        request=request,
    )


@router.post("/reconciliation/match", response_model=MatchInvoiceResponseContract)
def run_approval_transaction_match(
    http_request: Request,
    request: MatchInvoiceRequestContract,
    auth_context: AuthContext = RECONCILIATION_AUTH,
) -> MatchInvoiceResponseContract:
    """触发审批单与流水自动匹配。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="reconciliation.match.write",
        required_actions=("reconciliation.run",),
        target=resolve_reconciliation_match_policy_target(
            company_id=auth_context.company_id,
            approval_ticket_id=request.approval_ticket_id,
            transaction_id=request.transaction_id,
        ),
    )
    return run_reconciliation_matching(auth_context=guarded_context, request=request)


@router.post(
    "/reconciliation/match/tasks",
    response_model=ClassificationTaskAcceptedResponseContract,
)
def accept_approval_transaction_match_task(
    http_request: Request,
    request: MatchInvoiceRequestContract,
    auth_context: AuthContext = RECONCILIATION_AUTH,
) -> ClassificationTaskAcceptedResponseContract:
    """异步受理审批单与流水自动匹配任务。"""

    # 异步入口只做任务受理，不执行对账算法。非法 scope 先返回 422；
    # 合法 scope 再按 request company_id 和对象 id 做二次鉴权，确保跨 company
    # 请求在 jobs 写入前被拒绝。
    validate_reconciliation_task_scope(request)
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="reconciliation.match.write",
        required_actions=("reconciliation.run",),
        target=resolve_reconciliation_match_policy_target(
            company_id=request.company_id,
            approval_ticket_id=request.approval_ticket_id,
            transaction_id=request.transaction_id,
        ),
    )
    return submit_reconciliation_task(request=request, auth_context=guarded_context)


@router.get(
    "/reconciliation/workbench",
    response_model=ReconciliationWorkbenchResponse,
)
def get_reconciliation_workbench(
    http_request: Request,
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    auth_context: AuthContext = RECONCILIATION_AUTH,
) -> ReconciliationWorkbenchResponse:
    """读取审批单-流水匹配工作台。"""

    # AI 编辑注释：Reconciliation 页面读取的是 `approval_transaction_matches`
    # company-scoped 队列，而不是某一笔 transaction detail。这里仍然走 secondary
    # guard，用 `reconciliation.run` 与 company collection target 限制财务处理权限。
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="reconciliation.workbench.read",
        required_actions=("reconciliation.run",),
        target=resolve_reconciliation_match_policy_target(
            company_id=auth_context.company_id,
            approval_ticket_id=None,
            transaction_id=None,
        ),
    )
    return list_reconciliation_workbench(
        auth_context=guarded_context,
        status=status,
        page=page,
        page_size=page_size,
    )


@router.put(
    "/reconciliation/allocations",
    response_model=ManualReconciliationAllocationResponseContract,
)
def edit_reconciliation_allocations(
    http_request: Request,
    request: ManualReconciliationAllocationRequestContract,
    auth_context: AuthContext = RECONCILIATION_AUTH,
) -> ManualReconciliationAllocationResponseContract:
    """提交人工分摊。"""

    guarded_context = auth_context
    for transaction_id in sorted({line.bank_transaction_id for line in request.lines}):
        # 通用分摊仍允许 N:N / N:1 / 1:N；这里仅对每个被写入的流水目标做 secondary guard，
        # 不改变既有 allocation_group 和多交易分摊语义。
        guarded_context = authorize_secondary_access(
            request=http_request,
            auth_context=guarded_context,
            intent="reconciliation.match.write",
            required_actions=("reconciliation.run",),
            target=resolve_transaction_policy_target(
                company_id=request.company_id,
                transaction_id=transaction_id,
            ),
        )
    return upsert_manual_reconciliation_allocations(
        auth_context=guarded_context,
        request=request,
    )


@router.get(
    "/reconciliation/transactions/{transaction_id}/allocation-draft",
    response_model=ManualReconciliationTransactionAllocationDraftResponseContract,
)
def get_reconciliation_transaction_allocation_draft(
    http_request: Request,
    transaction_id: str,
    auth_context: AuthContext = RECONCILIATION_AUTH,
) -> ManualReconciliationTransactionAllocationDraftResponseContract:
    """读取单笔流水手工对账抽屉草稿。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="reconciliation.match.write",
        required_actions=("reconciliation.run",),
        target=resolve_transaction_policy_target(
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
        ),
    )
    return get_transaction_allocation_draft(
        auth_context=guarded_context,
        transaction_id=transaction_id,
    )


@router.put(
    "/reconciliation/transactions/{transaction_id}/allocations",
    response_model=ManualReconciliationAllocationResponseContract,
)
def edit_reconciliation_transaction_allocations(
    http_request: Request,
    transaction_id: str,
    request: ManualReconciliationTransactionAllocationRequestContract,
    auth_context: AuthContext = RECONCILIATION_AUTH,
) -> ManualReconciliationAllocationResponseContract:
    """提交单笔流水手工对账抽屉分录。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="reconciliation.match.write",
        required_actions=("reconciliation.run",),
        target=resolve_transaction_policy_target(
            company_id=auth_context.company_id,
            transaction_id=transaction_id,
        ),
    )
    return upsert_transaction_reconciliation_allocations(
        auth_context=guarded_context,
        transaction_id=transaction_id,
        request=request,
    )


@router.post("/classifications/run", response_model=ClassificationRunResponseContract)
def classify_transactions(
    http_request: Request,
    request: RunClassificationRequestContract,
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> ClassificationRunResponseContract:
    """按期间批量执行分类。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="classification.batch.write",
        required_actions=("classification.run",),
        target=resolve_classification_run_policy_target(company_id=request.company_id),
    )
    return run_classification_batch(auth_context=guarded_context, request=request)


@router.post(
    "/classifications/run/tasks",
    response_model=ClassificationTaskAcceptedResponseContract,
)
def accept_classify_transactions_task(
    http_request: Request,
    request: RunClassificationRequestContract,
    auth_context: AuthContext = RUN_CLASSIFICATION_AUTH,
) -> ClassificationTaskAcceptedResponseContract:
    """异步受理指定期间的批量分类任务。"""

    # 保留同步 `/classifications/run` 的响应契约不变；新 task endpoint
    # 只返回 accepted envelope。真正分类写库由 worker 通过持久化 dedupe key 重建请求后执行。
    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="classification.batch.write",
        required_actions=("classification.run",),
        target=resolve_classification_run_policy_target(company_id=request.company_id),
    )
    return submit_classification_task(request=request, auth_context=guarded_context)


@router.get("/dashboard/summary", response_model=DashboardSummaryContract)
def get_dashboard_summary(
    http_request: Request,
    auth_context: AuthContext = SUMMARY_AUTH,
) -> DashboardSummaryContract:
    """获取分类/对账 dashboard 摘要。"""

    guarded_context = authorize_secondary_access(
        request=http_request,
        auth_context=auth_context,
        intent="dashboard.summary.read",
        required_actions=("report.generate",),
        target=resolve_dashboard_summary_policy_target(company_id=auth_context.company_id),
    )
    return build_dashboard_summary(auth_context=guarded_context)
