"""Application service for company-scoped telemetry cost aggregation."""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, Field

from keeya_api.infra.cost_aggregation_store import (
    TelemetryCostSourceUnavailableError,
    list_company_cost_rows,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole

DEFAULT_COST_AGGREGATION_DAYS: Final[int] = 7
MAX_COST_AGGREGATION_DAYS: Final[int] = 90
ALLOWED_COST_ROLES: Final[frozenset[AppRole]] = frozenset(
    {AppRole.OWNER, AppRole.FINANCE}
)


class CostAggregationForbiddenError(RuntimeError):
    """Raised when the actor role cannot read company-level cost telemetry."""


class CostAggregationWindowError(ValueError):
    """Raised when the requested aggregation window is outside supported bounds."""


class CompanyCostAggregationItem(BaseModel):
    company_id: str
    model: str
    total_token_in: int
    total_token_out: int
    total_cost_usd: str


class CompanyCostAggregationResponse(BaseModel):
    company_id: str
    window_days: int = Field(ge=1, le=MAX_COST_AGGREGATION_DAYS)
    items: list[CompanyCostAggregationItem]


def build_company_cost_aggregation(
    *,
    auth_context: AuthContext,
    days: int = DEFAULT_COST_AGGREGATION_DAYS,
) -> CompanyCostAggregationResponse:
    """Return token/cost aggregation for the current authenticated company."""

    if auth_context.role not in ALLOWED_COST_ROLES:
        # 成本面板是 company-level 观测面，不能只靠 allowed_actions
        # 间接授权；这里显式限制 owner/finance，避免未来策略调整时 employee
        # 意外获得同公司整体模型成本。
        raise CostAggregationForbiddenError("telemetry cost aggregation is owner/finance only")
    if days < 1 or days > MAX_COST_AGGREGATION_DAYS:
        raise CostAggregationWindowError("days must be between 1 and 90")

    rows = list_company_cost_rows(company_id=auth_context.company_id, days=days)
    return CompanyCostAggregationResponse(
        company_id=auth_context.company_id,
        window_days=days,
        items=[
            CompanyCostAggregationItem(
                company_id=row.company_id,
                model=row.model,
                total_token_in=row.total_token_in,
                total_token_out=row.total_token_out,
                total_cost_usd=format(row.total_cost_usd, "f"),
            )
            for row in rows
        ],
    )


__all__ = [
    "CompanyCostAggregationResponse",
    "CostAggregationForbiddenError",
    "CostAggregationWindowError",
    "TelemetryCostSourceUnavailableError",
    "build_company_cost_aggregation",
]
