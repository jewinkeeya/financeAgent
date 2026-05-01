"""邀请邮件投递适配层。

该模块隔离邮件投递细节，auth real-flow 只依赖稳定函数边界：
本地/测试默认走 preview no-op；生产可复用 workflow provider（aliyun/smtp）
或显式走 SMTP fallback。
"""

from __future__ import annotations

import html
import smtplib
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from os import environ
from urllib.parse import urlencode, urlparse, urlunsplit

from keeya_api.application.approval_mail_delivery_sender import SwitchableMailSenderService
from keeya_api.auth.config import get_auth_mail_mode


class InvitationDeliveryError(RuntimeError):
    """表示邀请邮件适配层无法完成投递。"""


@dataclass(frozen=True, slots=True)
class InvitationEmail:
    """邀请邮件投递所需的最小只读载荷。"""

    target_email: str
    invite_code: str
    magic_link_url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class LoginChallengeEmail:
    """登录挑战邮件投递所需的最小只读载荷。"""

    target_email: str
    challenge_type: str
    expires_at: datetime
    code: str | None = None
    magic_link_url: str | None = None


def build_magic_link_url(
    *,
    magic_link_token: str,
    public_web_base_url: str | None = None,
) -> str:
    """构造写入邀请邮件的公开激活 Magic Link URL。"""

    path = f"/activate?{urlencode({'token': magic_link_token})}"
    base_url = _resolve_public_web_base_url(public_web_base_url)
    if not base_url:
        return path
    return f"{base_url}{path}"


def build_login_magic_link_url(
    *,
    email: str,
    magic_link_token: str,
    public_web_base_url: str | None = None,
) -> str:
    """构造已有用户登录挑战使用的公开 Magic Link URL。"""

    path = f"/login?{urlencode({'email': email, 'token': magic_link_token})}"
    base_url = _resolve_public_web_base_url(public_web_base_url)
    if not base_url:
        return path
    return f"{base_url}{path}"


def _resolve_public_web_base_url(preferred_base_url: str | None) -> str:
    """解析本次邮件链接应该使用的 Web base URL。"""

    # AI 编辑注释：Magic Link 是用户从当前 Web 页面触发的跨邮件跳转。
    # 因此请求携带的当前 Origin 必须优先于环境变量，避免本地/隧道轮换后
    # `KEEYA_PUBLIC_WEB_BASE_URL` 仍指向旧 devtunnel；环境变量只保留给脚本、
    # 定时任务或无浏览器请求来源的调用链作为部署兜底。
    for raw_base_url in (preferred_base_url, environ.get("KEEYA_PUBLIC_WEB_BASE_URL", "")):
        normalized_base_url = _normalize_public_web_base_url(raw_base_url)
        if normalized_base_url:
            return normalized_base_url
    return ""


def _normalize_public_web_base_url(raw_base_url: str | None) -> str:
    """把可配置或请求派生的 Web base URL 收敛成 scheme://host[/base-path]。"""

    raw_value = (raw_base_url or "").strip().rstrip("/")
    if not raw_value or raw_value.casefold() == "null":
        return ""
    parsed_url = urlparse(raw_value if "://" in raw_value else f"https://{raw_value}")
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return ""
    base_path = parsed_url.path.rstrip("/")
    return urlunsplit((parsed_url.scheme, parsed_url.netloc, base_path, "", ""))


def send_invitation_email(
    *,
    target_email: str,
    invite_code: str,
    magic_link_url: str,
    expires_at: datetime,
) -> None:
    """通过当前配置的适配器发送邀请邮件。

    本函数默认不做外部网络投递，避免本地测试误发邮件；若未显式配置 mode，
    会优先复用 workflow.mail.provider 对应的真实发送通道（配置就绪时）。
    """

    email = InvitationEmail(
        target_email=target_email,
        invite_code=invite_code,
        magic_link_url=magic_link_url,
        expires_at=expires_at,
    )
    mode = get_auth_mail_mode()
    if mode in {"preview", "disabled", "noop"}:
        return
    if mode in {"provider", "aliyun"}:
        # 登录验证码和邀请邮件都改为复用现有阿里云/SMTP 可切换发送器：
        # 1. provider: 复用 workflow.mail.provider，让 auth 与审批共用同一配置源；
        # 2. aliyun: 显式指定阿里云通道，便于本地快速联调；
        # 3. adapter 返回 False 一律视为投递失败，real_flow 会按既有语义记录错误。
        provider_override = None if mode == "provider" else mode
        _send_switchable_invitation(
            email=email,
            provider_override=provider_override,
        )
        return
    if mode != "smtp":
        raise InvitationDeliveryError(f"unsupported invitation mail mode: {mode}")
    _send_smtp_invitation(email)


def send_login_challenge_email(
    *,
    target_email: str,
    challenge_type: str,
    expires_at: datetime,
    code: str | None = None,
    magic_link_url: str | None = None,
) -> None:
    """发送登录挑战邮件，但不把原始凭证直接回传给 API 调用方。

    登录和邀请一样按正式语义处理：验证码或登录 Magic Link 只经过邮件投递
    边界，API 调用方只拿到 accepted 状态。默认 preview/noop 模式避免本地误发。
    """

    email = LoginChallengeEmail(
        target_email=target_email,
        challenge_type=challenge_type,
        expires_at=expires_at,
        code=code,
        magic_link_url=magic_link_url,
    )
    mode = get_auth_mail_mode()
    if mode in {"preview", "disabled", "noop"}:
        return
    if mode in {"provider", "aliyun"}:
        # 登录挑战邮件沿用同一发送器选择策略，避免验证码和审批通知走两套
        # 阿里云签名实现，导致一个通道可用另一个通道不可用。
        provider_override = None if mode == "provider" else mode
        _send_switchable_login_challenge(
            email=email,
            provider_override=provider_override,
        )
        return
    if mode != "smtp":
        raise InvitationDeliveryError(f"unsupported auth mail mode: {mode}")
    _send_smtp_login_challenge(email)


def _send_switchable_invitation(
    *,
    email: InvitationEmail,
    provider_override: str | None,
) -> None:
    """使用可切换发送器发送邀请邮件。"""

    sender = SwitchableMailSenderService(provider=provider_override)
    subject = "Your Keeya activation link"
    html_body = _build_invitation_html_body(email)
    if not sender.send(email.target_email, subject, html_body):
        resolved_provider = provider_override or "workflow.mail.provider"
        raise InvitationDeliveryError(
            f"auth invitation delivery failed via provider={resolved_provider}"
        )


def _send_switchable_login_challenge(
    *,
    email: LoginChallengeEmail,
    provider_override: str | None,
) -> None:
    """使用可切换发送器发送登录挑战邮件。"""

    sender = SwitchableMailSenderService(provider=provider_override)
    subject = "Your Keeya sign-in challenge"
    html_body = _build_login_challenge_html_body(email)
    if not sender.send(email.target_email, subject, html_body):
        resolved_provider = provider_override or "workflow.mail.provider"
        raise InvitationDeliveryError(
            f"auth login challenge delivery failed via provider={resolved_provider}"
        )


def _build_invitation_html_body(email_payload: InvitationEmail) -> str:
    """构造邀请邮件 HTML 正文，文本内容与 SMTP fallback 保持一致。"""

    return "<br/>".join(
        [
            html.escape("Welcome to Keeya."),
            "",
            html.escape(
                f"Open this link to activate your company: {email_payload.magic_link_url}"
            ),
            html.escape(f"Manual invitation code: {email_payload.invite_code}"),
            html.escape(
                f"This invitation expires at: {email_payload.expires_at.isoformat()}"
            ),
        ]
    )


def _build_login_challenge_html_body(email_payload: LoginChallengeEmail) -> str:
    """构造登录挑战邮件 HTML 正文。"""

    lines = ["Welcome back to Keeya.", ""]
    if email_payload.challenge_type == "email_code":
        lines.append(f"Your verification code: {email_payload.code}")
    else:
        lines.append(f"Open this link to sign in: {email_payload.magic_link_url}")
    lines.append(
        f"This challenge expires at: {email_payload.expires_at.isoformat()}"
    )
    return "<br/>".join(html.escape(line) for line in lines)


def _send_smtp_invitation(email: InvitationEmail) -> None:
    """使用环境变量中的 SMTP 配置发送单封邀请邮件。"""

    host = environ.get("KEEYA_SMTP_HOST", "").strip()
    port = int(environ.get("KEEYA_SMTP_PORT", "587"))
    username = environ.get("KEEYA_SMTP_USERNAME", "").strip()
    password = environ.get("KEEYA_SMTP_PASSWORD", "")
    sender = environ.get("KEEYA_SMTP_FROM", username).strip()
    if not host or not sender:
        raise InvitationDeliveryError("smtp host/from is not configured")

    message = EmailMessage()
    message["From"] = sender
    message["To"] = email.target_email
    message["Subject"] = "Your Keeya activation link"
    message.set_content(
        "\n".join(
            [
                "Welcome to Keeya.",
                "",
                f"Open this link to activate your company: {email.magic_link_url}",
                f"Manual invitation code: {email.invite_code}",
                f"This invitation expires at: {email.expires_at.isoformat()}",
            ]
        )
    )

    try:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.starttls()
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    except OSError as exc:
        raise InvitationDeliveryError(str(exc)) from exc


def _send_smtp_login_challenge(email: LoginChallengeEmail) -> None:
    """使用环境变量中的 SMTP 配置发送单封登录挑战邮件。"""

    host = environ.get("KEEYA_SMTP_HOST", "").strip()
    port = int(environ.get("KEEYA_SMTP_PORT", "587"))
    username = environ.get("KEEYA_SMTP_USERNAME", "").strip()
    password = environ.get("KEEYA_SMTP_PASSWORD", "")
    sender = environ.get("KEEYA_SMTP_FROM", username).strip()
    if not host or not sender:
        raise InvitationDeliveryError("smtp host/from is not configured")

    message = EmailMessage()
    message["From"] = sender
    message["To"] = email.target_email
    message["Subject"] = "Your Keeya sign-in challenge"
    body = ["Welcome back to Keeya.", ""]
    if email.challenge_type == "email_code":
        body.append(f"Your verification code: {email.code}")
    else:
        body.append(f"Open this link to sign in: {email.magic_link_url}")
    body.append(f"This challenge expires at: {email.expires_at.isoformat()}")
    message.set_content("\n".join(body))

    try:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.starttls()
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    except OSError as exc:
        raise InvitationDeliveryError(str(exc)) from exc
