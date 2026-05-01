from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import smtplib
from collections.abc import Mapping
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Protocol
from urllib.parse import quote
from uuid import uuid4

import httpx

from keeya_api.application.approval_mail_delivery_config import (
    AliyunMailConfig,
    SmtpMailConfig,
    load_aliyun_mail_config,
    load_smtp_mail_config,
    normalize_provider,
    nullable_str,
    resolve_mail_provider,
)

logger = logging.getLogger(__name__)


class MailSenderService(Protocol):
    """邮件发送接口。"""

    def send(self, to_address: str, subject: str, html_body: str) -> bool:
        """发送 HTML 邮件。"""


class AliyunDmMailSenderService:
    """阿里云 DirectMail 邮件发送实现。"""

    def __init__(self, config: AliyunMailConfig | None = None) -> None:
        self._config = config or load_aliyun_mail_config()

    def send(self, to_address: str, subject: str, html_body: str) -> bool:
        if not to_address.strip():
            logger.warning("审批邮件发送跳过：收件地址为空，subject=%s", subject)
            return False
        if not self._config.is_available:
            logger.warning(
                "阿里云邮件通道不可用，检查开关和配置：enabled=%s, regionId=%s, accountName=%s",
                self._config.enabled,
                self._config.region_id,
                self._config.account_name,
            )
            return False

        parameters = build_aliyun_rpc_parameters(
            config=self._config,
            to_address=to_address,
            subject=subject,
            html_body=html_body,
        )
        # 中文注释：阿里云 RPC 签名必须在未包含 Signature 的参数集合上计算，
        # 因此签名生成和 HTTP 发送保持在 sender 层，避免 facade 误传 secret。
        parameters["Signature"] = build_aliyun_signature(
            parameters=parameters,
            access_key_secret=self._config.access_key_secret,
        )

        try:
            response = httpx.post(
                self._config.endpoint,
                data=parameters,
                timeout=10.0,
            )
        except httpx.HTTPError as exc:
            logger.error(
                "阿里云邮件发送失败，to=%s, subject=%s, error=%s",
                to_address,
                subject,
                exc,
            )
            return False

        if response.status_code >= 400:
            logger.error(
                "阿里云邮件发送失败，to=%s, subject=%s, status=%s, body=%s",
                to_address,
                subject,
                response.status_code,
                response.text,
            )
            return False

        payload = safe_json_mapping(response)
        if payload is None:
            logger.error(
                "阿里云邮件发送失败，to=%s, subject=%s, body is not JSON",
                to_address,
                subject,
            )
            return False

        error_code = nullable_str(payload.get("Code"))
        if error_code is not None:
            logger.error(
                "阿里云邮件发送失败，to=%s, subject=%s, errCode=%s, errMsg=%s",
                to_address,
                subject,
                error_code,
                nullable_str(payload.get("Message")) or "unknown",
            )
            return False

        logger.info(
            "阿里云邮件发送成功，to=%s, requestId=%s",
            to_address,
            nullable_str(payload.get("RequestId")) or "unknown",
        )
        return True


class SmtpMailSenderService:
    """基于 SMTP 的邮件发送实现。"""

    def __init__(self, config: SmtpMailConfig | None = None) -> None:
        self._config = config or load_smtp_mail_config()

    def send(self, to_address: str, subject: str, html_body: str) -> bool:
        if not to_address.strip():
            logger.warning("SMTP 邮件发送跳过：收件地址为空，subject=%s", subject)
            return False
        if not self._config.is_available:
            logger.warning(
                "SMTP 邮件通道不可用，检查开关和配置：enabled=%s, host=%s, sender=%s",
                self._config.enabled,
                self._config.host,
                self._config.sender,
            )
            return False

        message = EmailMessage()
        message["From"] = self._config.sender
        message["To"] = to_address
        message["Subject"] = subject
        message.set_content(html_body, subtype="html")

        try:
            if self._config.use_ssl:
                with smtplib.SMTP_SSL(
                    self._config.host,
                    self._config.port,
                    timeout=10,
                ) as smtp:
                    self._login_if_needed(smtp)
                    smtp.send_message(message)
            else:
                with smtplib.SMTP(
                    self._config.host,
                    self._config.port,
                    timeout=10,
                ) as smtp:
                    if self._config.use_starttls:
                        smtp.starttls()
                    self._login_if_needed(smtp)
                    smtp.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            logger.error(
                "SMTP 邮件发送失败，to=%s, subject=%s, error=%s",
                to_address,
                subject,
                exc,
            )
            return False

        logger.info("SMTP 邮件发送成功，to=%s, subject=%s", to_address, subject)
        return True

    def _login_if_needed(self, smtp: smtplib.SMTP) -> None:
        # 若未配置用户名，表示服务器允许匿名或 IP 白名单发信，不强制登录。
        if not self._config.username:
            return
        smtp.login(self._config.username, self._config.password)


class SwitchableMailSenderService:
    """可切换邮件发送服务，支持 `aliyun / smtp / noop`。"""

    def __init__(
        self,
        *,
        provider: str | None = None,
        aliyun_sender: MailSenderService | None = None,
        smtp_sender: MailSenderService | None = None,
    ) -> None:
        self._provider = normalize_provider(resolve_mail_provider(provider))
        self._aliyun_sender = aliyun_sender or AliyunDmMailSenderService()
        self._smtp_sender = smtp_sender or SmtpMailSenderService()

    def send(self, to_address: str, subject: str, html_body: str) -> bool:
        if not to_address.strip():
            logger.warning("审批邮件发送跳过：收件地址为空，subject=%s", subject)
            return False

        success = self._do_send(
            channel=self._provider,
            to_address=to_address,
            subject=subject,
            html_body=html_body,
        )
        if not success:
            logger.error(
                "审批邮件发送失败，当前通道=%s, to=%s, subject=%s",
                self._provider,
                to_address,
                subject,
            )
        return success

    def _do_send(self, *, channel: str, to_address: str, subject: str, html_body: str) -> bool:
        if channel == "aliyun":
            return self._aliyun_sender.send(to_address, subject, html_body)
        if channel == "smtp":
            return self._smtp_sender.send(to_address, subject, html_body)
        if channel == "noop":
            logger.info(
                "审批邮件发送通道为 noop，跳过实际发送，to=%s, subject=%s",
                to_address,
                subject,
            )
            return True
        logger.warning("未知审批邮件通道配置：%s，仅支持 aliyun / smtp / noop", channel)
        return False


def build_aliyun_rpc_parameters(
    *,
    config: AliyunMailConfig,
    to_address: str,
    subject: str,
    html_body: str,
) -> dict[str, str]:
    return {
        "Action": "SingleSendMail",
        "Format": "JSON",
        "Version": "2015-11-23",
        "AccessKeyId": config.access_key_id,
        "SignatureMethod": "HMAC-SHA1",
        "Timestamp": aliyun_timestamp(),
        "SignatureVersion": "1.0",
        "SignatureNonce": str(uuid4()),
        "RegionId": config.region_id,
        "AccountName": config.account_name,
        "ReplyToAddress": str(config.reply_to_address).lower(),
        "AddressType": str(config.address_type),
        "ToAddress": to_address,
        "Subject": subject,
        "HtmlBody": html_body,
        "FromAlias": config.from_alias,
    }


def build_aliyun_signature(*, parameters: Mapping[str, str], access_key_secret: str) -> str:
    sorted_items = sorted(parameters.items(), key=lambda item: item[0])
    canonicalized_query = "&".join(
        f"{aliyun_percent_encode(key)}={aliyun_percent_encode(value)}"
        for key, value in sorted_items
    )
    encoded_query = aliyun_percent_encode(canonicalized_query)
    string_to_sign = f"POST&{aliyun_percent_encode('/')}&{encoded_query}"
    digest = hmac.new(
        f"{access_key_secret}&".encode(),
        string_to_sign.encode(),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def safe_json_mapping(response: httpx.Response) -> Mapping[str, object] | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, Mapping):
        return None
    return payload


def aliyun_timestamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def aliyun_percent_encode(value: str) -> str:
    return quote(value, safe="-_.~")
