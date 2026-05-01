"""auth 邮件发送配置与阿里云适配回归测试。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from keeya_api.auth.config import get_auth_mail_mode
from keeya_api.auth.delivery import InvitationDeliveryError, send_login_challenge_email


def test_get_auth_mail_mode_uses_available_workflow_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未显式配置 auth mode 时，若 workflow provider 可用应自动切到该通道。"""

    monkeypatch.delenv("KEEYA_AUTH_MAIL_MODE", raising=False)
    # 这里显式模拟“审批邮件通道配置为 aliyun 且密钥已就绪”的场景，
    # 确保登录验证码链路会和审批链路共用同一条通道，不再默认停留 preview。
    monkeypatch.setattr(
        "keeya_api.auth.config.resolve_mail_provider",
        lambda _override: "aliyun",
    )
    monkeypatch.setattr(
        "keeya_api.auth.config.load_aliyun_mail_config",
        lambda: type("_AliyunConfig", (), {"is_available": True})(),
    )

    assert get_auth_mail_mode() == "aliyun"


def test_get_auth_mail_mode_falls_back_preview_when_provider_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """workflow provider 配置不完整时必须回落 preview，避免直接触发投递失败。"""

    monkeypatch.delenv("KEEYA_AUTH_MAIL_MODE", raising=False)
    monkeypatch.setattr(
        "keeya_api.auth.config.resolve_mail_provider",
        lambda _override: "aliyun",
    )
    # 这里故意返回 `is_available=False`，模拟阿里云密钥缺失或账号名未配置；
    # 预期 auth 配置必须回退 preview，而不是继续走真实外部发送。
    monkeypatch.setattr(
        "keeya_api.auth.config.load_aliyun_mail_config",
        lambda: type("_AliyunConfig", (), {"is_available": False})(),
    )

    assert get_auth_mail_mode() == "preview"


def test_send_login_challenge_email_uses_switchable_sender_for_aliyun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """auth mode=aliyun 时，应通过现有可切换发送器调用阿里云通道。"""

    captured: dict[str, object] = {}

    class FakeSwitchableSender:
        def __init__(self, *, provider: str | None = None) -> None:
            captured["provider"] = provider

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            captured["to_address"] = to_address
            captured["subject"] = subject
            captured["html_body"] = html_body
            return True

    # 这里固定 auth mode=aliyun，验证 delivery 层会把 provider override 透传给
    # SwitchableMailSenderService，而不是继续走旧的 SMTP-only 分支。
    monkeypatch.setattr("keeya_api.auth.delivery.get_auth_mail_mode", lambda: "aliyun")
    monkeypatch.setattr(
        "keeya_api.auth.delivery.SwitchableMailSenderService",
        FakeSwitchableSender,
    )

    send_login_challenge_email(
        target_email="finance@example.com",
        challenge_type="email_code",
        expires_at=datetime(2026, 4, 23, 12, 0, tzinfo=UTC),
        code="123456",
    )

    assert captured["provider"] == "aliyun"
    assert captured["to_address"] == "finance@example.com"
    assert captured["subject"] == "Your Keeya sign-in challenge"
    assert "123456" in str(captured["html_body"])


def test_send_login_challenge_email_raises_when_switchable_sender_returns_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发送器返回失败时应抛出 InvitationDeliveryError，交给 real-flow 统一处理。"""

    class FakeSwitchableSender:
        def __init__(self, *, provider: str | None = None) -> None:
            _ = provider

        def send(self, to_address: str, subject: str, html_body: str) -> bool:
            _ = (to_address, subject, html_body)
            return False

    monkeypatch.setattr("keeya_api.auth.delivery.get_auth_mail_mode", lambda: "provider")
    monkeypatch.setattr(
        "keeya_api.auth.delivery.SwitchableMailSenderService",
        FakeSwitchableSender,
    )

    with pytest.raises(InvitationDeliveryError, match="auth login challenge delivery failed"):
        send_login_challenge_email(
            target_email="finance@example.com",
            challenge_type="email_code",
            expires_at=datetime(2026, 4, 23, 12, 0, tzinfo=UTC),
            code="123456",
        )
