from fastapi import APIRouter

from keeya_api.application.health import build_health_response
from keeya_api.application.verifier.config_validation import (
    build_verifier_config_diagnostics,
    verifier_config_diagnostics_to_dict,
)
from keeya_contracts.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return build_health_response()


@router.get("/healthz/verifier-config")
def verifier_config_healthz() -> dict[str, object]:
    """读取 verifier 配置解析结果，不暴露 secret。"""

    import os

    # AI 编辑注释：healthz 只复用配置诊断的低敏投影；这里不返回 `.env`
    # 原文、API key、DB URL 或 provider base secret，前端/运维只能看到 mode、
    # enabled 和修复建议，不能借诊断端点读取运行时密钥。
    diagnostics = build_verifier_config_diagnostics(os.environ)
    return verifier_config_diagnostics_to_dict(diagnostics)
