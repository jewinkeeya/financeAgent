"""调试用 transaction pipeline 路由。

该路由只提供本地联调/专项回归需要的批量编排入口：
在一批指定 transactions 上串联自动对账、自动分类和 posting prepare/run。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator

from keeya_api.application.debug_transaction_pipeline_service import (
    run_debug_approval_posting,
    run_debug_transaction_pipeline,
)
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/debug/transactions", tags=["debug"])

DEBUG_PIPELINE_AUTH = Depends(
    auth_guard(
        required_actions=("classification.run", "reconciliation.run", "posting.run"),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)

DEBUG_APPROVAL_POSTING_AUTH = Depends(
    auth_guard(
        required_actions=("posting.run",),
        allowed_llm_scopes=(LlmViewScope.AUTHORIZED_DETAIL,),
        allowed_masking_policies=(MaskingPolicy.NONE, MaskingPolicy.PARTIAL_MASK),
        share_mode="deny",
    )
)


class DebugPipelineMatchItemResponse(BaseModel):
    approval_ticket_id: str | None = None
    invoice_id: str | None = None
    transaction_id: str | None = None
    allocation_group_id: str | None = None
    match_status: str
    reconciliation_status: str
    score: float | None = None
    allocation_status: str | None = None
    policy_warning: str | None = None


class DebugPipelineReconciliationStageResponse(BaseModel):
    attempted: bool
    stage_status: str
    transaction_reconciliation_status: str
    confirmed_allocation_count: int
    matched_count: int
    unmatched_count: int
    items: list[DebugPipelineMatchItemResponse]
    reason_codes: list[str] = []


class DebugPipelineClassificationStageResponse(BaseModel):
    attempted: bool
    stage_status: str
    classification_status: str | None = None
    pcg_code: str | None = None
    confidence: float | None = None
    source: str | None = None
    reasoning: str | None = None
    accounting_event_readiness_status: str | None = None
    reason_codes: list[str] = []
    preserved_manual_result: bool = False


class DebugPipelinePostingPrepareStageResponse(BaseModel):
    attempted: bool
    stage_status: str
    posting_status: str | None = None
    posting_link_id: str | None = None
    prepared_event_ids: list[str] = []
    skipped_reason_codes: list[str] = []


class DebugPipelinePostingRunStageResponse(BaseModel):
    attempted: bool
    stage_status: str
    posting_status: str | None = None
    event_ids: list[str] = []
    posted_entry_ids: list[str] = []
    skipped_reason_codes: list[str] = []


class DebugTransactionPipelineItemResponse(BaseModel):
    transaction_id: str
    booked_at: str
    amount_minor: int
    currency: str
    counterparty_name: str | None = None
    description: str | None = None
    source_file_id: str | None = None
    pipeline_status: str
    reconciliation: DebugPipelineReconciliationStageResponse
    classification: DebugPipelineClassificationStageResponse
    posting_prepare: DebugPipelinePostingPrepareStageResponse
    posting_run: DebugPipelinePostingRunStageResponse | None = None


class DebugTransactionPipelineRequest(BaseModel):
    """调试入口请求体。

    这里强制“只允许一种选中范围”，避免同时传入 source_file、transaction_ids、
    period 后出现隐式优先级，让调试结果变得不可解释。
    """

    company_id: str
    source_file_id: str | None = None
    transaction_ids: list[str] = Field(default_factory=list)
    period_from: str | None = None
    period_to: str | None = None
    posting_mode: Literal["prepare", "run"] = "prepare"
    force_rebuild: bool = False

    @model_validator(mode="after")
    def validate_selection_scope(self) -> DebugTransactionPipelineRequest:
        has_source_scope = self.source_file_id is not None
        has_id_scope = bool(self.transaction_ids)
        has_period_scope = self.period_from is not None or self.period_to is not None
        if (1 if has_source_scope else 0) + (1 if has_id_scope else 0) + (
            1 if has_period_scope else 0
        ) != 1:
            raise ValueError(
                "exactly one of source_file_id, transaction_ids, "
                "or period_from/period_to is required"
            )
        if (self.period_from is None) != (self.period_to is None):
            raise ValueError("period_from and period_to must be provided together")
        # 中文注释：这里顺手做一次去重，保证调用方即使传入重复 transaction_id，
        # 后端也只执行一次，避免调试接口自己制造重复副作用。
        self.transaction_ids = list(dict.fromkeys(self.transaction_ids))
        return self


class DebugApprovalPostingRequest(BaseModel):
    """审批单确认过账调试请求。

    中文说明：
    该入口用于本地逐条模拟“审批端已确认审批单后触发过账”的动作。
    `prepare` 只生成/复用会计事件草稿并返回阻断原因；`run` 会进一步写正式分录，
    用于观察应收、应付或员工往来未清项如何被后续银行流水清账。
    """

    company_id: str
    approval_ticket_id: str
    posting_mode: Literal["prepare", "run"] = "run"
    force_rebuild: bool = False


class DebugTransactionPipelineResponse(BaseModel):
    company_id: str
    selection_mode: str
    selected_transaction_ids: list[str]
    posting_mode: Literal["prepare", "run"]
    total_transactions: int
    prepared_count: int
    posted_count: int
    blocked_count: int
    items: list[DebugTransactionPipelineItemResponse]


class DebugApprovalPostingResponse(BaseModel):
    company_id: str
    approval_ticket_id: str
    posting_mode: Literal["prepare", "run"]
    pipeline_status: str
    posting_prepare: DebugPipelinePostingPrepareStageResponse
    posting_run: DebugPipelinePostingRunStageResponse | None = None


@router.post("/pipeline", response_model=DebugTransactionPipelineResponse)
def debug_transaction_pipeline(
    request: DebugTransactionPipelineRequest,
    auth_context: AuthContext = DEBUG_PIPELINE_AUTH,
) -> DebugTransactionPipelineResponse:
    """按 transaction 粒度批量触发下游调试链路。

    导入测试 SQL 后，可用这个接口在指定 transactions 上串联执行：
    1. 自动对账与 allocation 命中；
    2. 自动分类、PCG 科目建议与置信度生成；
    3. posting prepare 或 posting run；
    4. 按 transaction 返回成功、阻断与跳过原因，便于专项联调与回归。
    """

    return DebugTransactionPipelineResponse.model_validate(
        run_debug_transaction_pipeline(
            auth_context=auth_context,
            company_id=request.company_id,
            source_file_id=request.source_file_id,
            transaction_ids=request.transaction_ids,
            period_from=request.period_from,
            period_to=request.period_to,
            posting_mode=request.posting_mode,
            force_rebuild=request.force_rebuild,
        )
    )


@router.post("/approval-posting", response_model=DebugApprovalPostingResponse)
def debug_approval_posting(
    request: DebugApprovalPostingRequest,
    auth_context: AuthContext = DEBUG_APPROVAL_POSTING_AUTH,
) -> DebugApprovalPostingResponse:
    """逐条触发审批单确认过账调试链路。

    典型用法是先导入带 confirmed voucher PCG 的审批单测试数据，再逐张调用该接口：
    - 未匹配银行流水时生成 recognition 分录，形成应付/应收/员工往来未清项；
    - 后续导入 transactions 后，再调用 `/api/debug/transactions/pipeline`
      完成自动对账、清账分录和 posting link 状态刷新。
    """

    return DebugApprovalPostingResponse.model_validate(
        run_debug_approval_posting(
            auth_context=auth_context,
            company_id=request.company_id,
            approval_ticket_id=request.approval_ticket_id,
            posting_mode=request.posting_mode,
            force_rebuild=request.force_rebuild,
        )
    )
