"""Analysis API 路由层。

本文件负责第13章 NL2SQL 的 HTTP 协议适配：
1. 暴露同步查询接口 `/api/analysis/query`；
2. 暴露审计详情接口 `/api/analysis/logs/{query_id}`；
3. 统一使用鉴权守卫，避免把高风险查询能力暴露给 share 会话。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from keeya_api.application.analysis_query import (
    AnalysisQueryLogDetailResponse,
    AnalysisQueryRequest,
    AnalysisQueryResponse,
    AnalysisQueryService,
)
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/analysis", tags=["analysis"])

ANALYSIS_QUERY_AUTH = Depends(
    auth_guard(
        required_actions=("analysis.query",),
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


@router.post("/query", response_model=AnalysisQueryResponse)
def query_analysis_data(
    request: AnalysisQueryRequest,
    auth_context: AuthContext = ANALYSIS_QUERY_AUTH,
) -> AnalysisQueryResponse:
    """执行一次受控 NL2SQL 查询。"""

    return AnalysisQueryService().execute(request=request, auth_context=auth_context)


@router.get("/logs/{query_id}", response_model=AnalysisQueryLogDetailResponse)
def get_analysis_query_log_detail(
    query_id: str,
    auth_context: AuthContext = ANALYSIS_QUERY_AUTH,
) -> AnalysisQueryLogDetailResponse:
    """读取单条查询审计日志。

    该接口只返回“同公司”日志，且依赖统一 auth guard；这样即使知道 query_id，
    也不能越租户读取其它公司的审计信息。
    """

    detail = AnalysisQueryService().get_log_detail(
        company_id=auth_context.company_id,
        query_id=query_id,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="analysis_query_log_not_found")
    return detail
