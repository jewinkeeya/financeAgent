"""核心 AI 效能指标 API。

该 router 只做 HTTP 与鉴权上下文适配，所有指标口径都在 application 层。
这样 API handler 不会堆叠 SQL 或业务聚合逻辑，也不会绕过 company scope。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from keeya_api.application.metrics_aggregation import (
    build_metrics_dashboard,
    build_nl2sql_metrics,
    build_quality_metrics,
)
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/metrics", tags=["metrics"])

METRICS_READ_AUTH = Depends(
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


@router.get("/quality")
def get_quality_metrics(
    auth_context: AuthContext = METRICS_READ_AUTH,
) -> dict[str, object]:
    """读取当前企业的 FCA/HCR/OCR-CR/RGR 指标。"""

    # company_id 只来自 AuthContext，不接受 query/body 传入，
    # 避免 dashboard 调用方通过参数把其他企业数据混入当前租户视图。
    return build_quality_metrics(company_id=auth_context.company_id)


@router.get("/nl2sql")
def get_nl2sql_metrics(
    auth_context: AuthContext = METRICS_READ_AUTH,
) -> dict[str, object]:
    """读取当前企业的 NL2SQL FSR/GIR/RR/T6-Lat 指标。"""

    # NL2SQL 指标同样只能使用鉴权上下文里的 company_id；router
    # 不接触 SQL 或聚合口径，避免把租户边界和指标规则散落到 handler 中。
    return build_nl2sql_metrics(company_id=auth_context.company_id)


@router.get("/dashboard")
def get_metrics_dashboard(
    auth_context: AuthContext = METRICS_READ_AUTH,
) -> dict[str, object]:
    """读取 PRD 15.7 定义的四板块最小 Dashboard。"""

    # Dashboard 只是聚合正式表中的当前观测值；deferred 字段明确表示
    # 后续任务，不代表指标为 0、通过或已具备业务发布可信度。
    return build_metrics_dashboard(company_id=auth_context.company_id)
