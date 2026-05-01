from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from keeya_api.application.cost_aggregation import (
    CompanyCostAggregationResponse,
    CostAggregationForbiddenError,
    TelemetryCostSourceUnavailableError,
    build_company_cost_aggregation,
)
from keeya_api.application.ui_telemetry import (
    UiTelemetryAuthMismatchError,
    UiTelemetryTrackRequest,
    UiTelemetryTrackResponse,
    track_ui_telemetry_event,
)
from keeya_api.auth import auth_guard
from keeya_contracts.auth import AuthContext

router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])
TELEMETRY_TRACK_AUTH = Depends(auth_guard(share_mode="deny"))
TELEMETRY_COST_AUTH = Depends(auth_guard(share_mode="deny"))


@router.post(
    "/track",
    response_model=UiTelemetryTrackResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def track_ui_telemetry(
    request: UiTelemetryTrackRequest,
    auth_context: AuthContext = TELEMETRY_TRACK_AUTH,
) -> UiTelemetryTrackResponse:
    # router 层只负责 HTTP 适配和错误码映射，埋点校验、脱敏和
    # 日志结构由 application 层统一处理，避免 API handler 堆业务逻辑。
    try:
        return track_ui_telemetry_event(request=request, auth_context=auth_context)
    except UiTelemetryAuthMismatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=exc.detail,
        ) from exc


@router.get("/cost/by-company", response_model=CompanyCostAggregationResponse)
def get_telemetry_cost_by_company(
    days: int = Query(default=7, ge=1, le=90),
    auth_context: AuthContext = TELEMETRY_COST_AUTH,
) -> CompanyCostAggregationResponse:
    """Read model token cost aggregation for the current company."""

    # company scope 只来自 AuthContext；即使调用方传入 company_id
    # query，FastAPI 也不会把它传给 application，避免成本面板被参数越权。
    try:
        return build_company_cost_aggregation(auth_context=auth_context, days=days)
    except CostAggregationForbiddenError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="telemetry cost aggregation is owner/finance only",
        ) from exc
    except TelemetryCostSourceUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="telemetry cost source is unavailable",
        ) from exc
