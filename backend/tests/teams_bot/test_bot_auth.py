from __future__ import annotations

from keeya_teams_bot.auth import (
    TeamsIdentityResolution,
    build_identity_resolution_card,
    normalize_conversation_reference,
    verify_teams_callback_auth,
)


def test_normalize_conversation_reference_keeps_required_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_normalize_conversation_reference_keeps_required_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    normalized = normalize_conversation_reference(
        {
            "serviceUrl": "https://service.example.com",
            "conversation": {"id": "conversation-123"},
            "bot": {"id": "bot-1"},
        }
    )

    assert normalized == {
        "service_url": "https://service.example.com",
        "conversation_id": "conversation-123",
        "bot_id": "bot-1",
    }


def test_build_identity_resolution_card_for_temporary_email_match() -> None:
    """
    测试说明：
    测试场景标识：
    test_build_identity_resolution_card_for_temporary_email_match
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    resolution = TeamsIdentityResolution(
        company_id="company_demo",
        user_id="user_employee_1",
        binding_status="temporary_email_match",
        matched_by="email",
        actor_id="teams-user-1",
        actor_type="user",
        needs_manual_review=False,
    )

    card = build_identity_resolution_card(resolution)

    assert card["type"] == "identity_resolution"
    assert card["binding_status"] == "temporary_email_match"
    assert card["matched_by"] == "email"
    assert card["actor_id"] == "teams-user-1"


def test_callback_auth_marks_disabled_real_tenant_as_fake_mode() -> None:
    """
    测试说明：
    未启用真实 Teams 租户时仍允许本地 fake callback，但响应头必须明确标识 fake，
    防止排障时把 fake 模式误认为真实 Teams 推送或回调。
    """

    result = verify_teams_callback_auth(
        authorization_header=None,
        expected_bearer_token=None,
        real_tenant_enabled=False,
        service_url=None,
        allowed_service_url_hosts=(),
    )

    assert result.allowed is True
    assert result.mode == "fake"
    assert result.http_status == 200
    assert result.reason_code is None
    assert result.response_headers == {"X-Keeya-Teams-Mode": "fake"}


def test_callback_auth_rejects_real_tenant_invalid_bearer_without_leaking_token() -> None:
    """
    测试说明：
    真实租户模式必须校验 bearer token。失败 reason 可审计，但不能把提交 token
    原文写入结果对象或响应头。
    """

    result = verify_teams_callback_auth(
        authorization_header="Bearer submitted-secret-token",
        expected_bearer_token="expected-secret-token",
        real_tenant_enabled=True,
        service_url="https://smba.trafficmanager.net/emea/",
        allowed_service_url_hosts=("smba.trafficmanager.net",),
    )

    assert result.allowed is False
    assert result.mode == "real"
    assert result.http_status == 401
    assert result.reason_code == "teams_callback_bearer_invalid"
    assert result.response_headers == {"X-Keeya-Teams-Mode": "real"}
    assert "submitted-secret-token" not in repr(result)


def test_callback_auth_rejects_real_tenant_untrusted_service_url() -> None:
    """
    测试说明：
    真实 Teams 回调的 serviceUrl 必须在 allowlist 中，否则 callback 入口 fail closed。
    """

    result = verify_teams_callback_auth(
        authorization_header="Bearer expected-secret-token",
        expected_bearer_token="expected-secret-token",
        real_tenant_enabled=True,
        service_url="https://evil.example.test/emea/",
        allowed_service_url_hosts=("smba.trafficmanager.net",),
    )

    assert result.allowed is False
    assert result.mode == "real"
    assert result.http_status == 403
    assert result.reason_code == "teams_service_url_not_allowed"
