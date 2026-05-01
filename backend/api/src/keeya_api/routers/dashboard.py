"""Unified dashboard release gate API."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from keeya_api.application.dashboard_gate_status import build_dashboard_gate_status
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

DASHBOARD_GATE_READ_AUTH = Depends(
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


@router.get("/gate-status")
def get_dashboard_gate_status(
    auth_context: AuthContext = DASHBOARD_GATE_READ_AUTH,
) -> dict[str, object]:
    """Return the read-only seven-module release gate aggregation."""

    # AI 编辑注释：router 只从 AuthContext 取 company_id，并把聚合委托给
    # application 层；这里不接收 company query 参数，防止跨租户读取 gate 状态。
    return build_dashboard_gate_status(company_id=auth_context.company_id)
