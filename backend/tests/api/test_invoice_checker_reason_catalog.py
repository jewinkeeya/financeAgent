from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from keeya_api.application.invoice_checker_reason_catalog import (
    list_invoice_checker_reason_catalog,
)
from keeya_api.auth import get_auth_context
from keeya_api.auth.policy import parse_session_identifier
from keeya_api.routers.invoices import router as invoices_router
from keeya_contracts.auth import AuthContext
from keeya_domain import (
    ActorType,
    AppRole,
    Channel,
    DataScope,
    LlmViewScope,
    MaskingPolicy,
    RequestSource,
)
from keeya_skills.ingestion.invoice_ocr_checker import list_invoice_checker_reason_codes


def _build_auth_context() -> AuthContext:
    """构造只读 catalog 路由需要的最小登录态。"""

    return AuthContext(
        user_id="user_finance_1",
        actor_id="user_finance_1",
        actor_type=ActorType.USER,
        company_id="company_demo",
        role=AppRole.FINANCE,
        data_scope=DataScope.COMPANY_ALL,
        allowed_actions=["task.view_self"],
        llm_view_scope=LlmViewScope.AUTHORIZED_DETAIL,
        masking_policy=MaskingPolicy.NONE,
        channel=Channel.DESKTOP,
        session_id=parse_session_identifier("web:desktop:finance-session", Channel.DESKTOP),
        request_source=RequestSource.PAGE_ACTION,
        share_scope=None,
    )


def _build_app(*, authenticated: bool) -> FastAPI:
    """为 catalog endpoint 构造隔离 FastAPI app，避免依赖全局 app 注册。"""

    app = FastAPI()
    if authenticated:
        # AI 编辑注释：catalog 虽然是静态元数据，但仍挂在凭证 API 命名空间下。
        # 测试通过覆写基础 auth context 验证它复用 invoice router 的鉴权依赖，
        # 而不是在本任务里新增一个匿名可访问的旁路接口。
        app.dependency_overrides[get_auth_context] = _build_auth_context
    app.include_router(invoices_router)
    return app


def test_invoice_checker_reason_catalog_matches_checker_metadata() -> None:
    """应用层 catalog 必须覆盖 skills 暴露的 checker/provider reason metadata。"""

    catalog = list_invoice_checker_reason_catalog()
    checker_codes = {item.reason_code for item in list_invoice_checker_reason_codes()}
    catalog_codes = {item["reason_code"] for item in catalog}

    assert catalog_codes == checker_codes
    for item in catalog:
        assert set(item) == {
            "reason_code",
            "severity",
            "category",
            "suggested_action_key",
            "i18n_key",
        }
        assert (
            item["i18n_key"]
            == f"invoice_checker_reason.reasons.{item['reason_code']}.display_text"
        )


def test_get_invoice_checker_reason_catalog_requires_invoice_auth() -> None:
    """catalog endpoint 不应绕过现有 invoice router 鉴权。"""

    response = TestClient(_build_app(authenticated=False)).get(
        "/api/invoices/checker/reason-catalog"
    )

    assert response.status_code in {401, 403}


def test_get_invoice_checker_reason_catalog_returns_stable_json_shape() -> None:
    """catalog endpoint 返回前端 warm-up 与离线校验都能使用的稳定 JSON shape。"""

    response = TestClient(_build_app(authenticated=True)).get(
        "/api/invoices/checker/reason-catalog"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["namespace"] == "invoice_checker_reason"
    assert payload["items"][0] == {
        "reason_code": "FILE_CORRUPTED",
        "severity": "FAIL",
        "category": "legal",
        "suggested_action_key": "resubmit",
        "i18n_key": "invoice_checker_reason.reasons.FILE_CORRUPTED.display_text",
    }
    assert {item["reason_code"] for item in payload["items"]} >= {
        "AMOUNT_INCONSISTENCY_FAIL",
        "LEGAL_ELEMENT_RISK",
        "PROVIDER_NETWORK_ERROR",
    }
