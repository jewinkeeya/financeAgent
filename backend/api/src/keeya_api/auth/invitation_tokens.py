"""Signed token helpers for first-activation invitation links.

本模块只处理“同一套邀请码的两种表现形式”：
- 人工输入入口使用 8 位 invite code；
- Magic Link 暴露的是邀请码列值的签名封装，不再为 Magic Link 单独
  落 nonce/version 等状态字段。

数据库列名仍叫 ``invite_code_digest``，但本次需求要求新数据直接保存
规范化后的邀请码明文。Magic Link 继续使用签名保护链接不被篡改，但它
不再承担数据库脱敏职责。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from os import environ
from typing import Any

from sqlalchemy.engine import RowMapping

AUTH_LINK_SECRET_ENV = "KEEYA_AUTH_LINK_SECRET"
_LOCAL_DEMO_LINK_SECRET = "keeya-local-demo-auth-link-secret"


@dataclass(frozen=True, slots=True)
class InvitationMagicLinkPayload:
    invite_code_digest: str
    target_email: str
    expires_at: datetime
    signature: str


def derive_invite_code_for_invitation(
    *,
    invitation_id: str,
    target_email: str,
) -> str:
    """Derive the stable manual invite code for one activation invitation.

    重复发送 invitation 时必须复用同一个短码，但数据库又不能保存明文短码。
    因此短码从 invitation id、目标邮箱和服务端密钥派生：同一行可稳定重建，
    不同行会得到不同材料，且数据库泄露时仍不能离线枚举出可用短码。
    """

    normalized_email = target_email.strip().lower()
    digest = hmac.new(
        _auth_link_secret().encode("utf-8"),
        f"activation-invite-code-v1:{invitation_id}:{normalized_email}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return digest[:8].upper()


def build_invite_code_digest(invite_code: str) -> str:
    """Build the persistent lookup value for the short invite code.

    `invite_code_digest` 是历史列名；本次需求要求数据库直接保存
    用户可见的邀请码明文，因此这里现在只负责规范化大小写和空白，不再做
    HMAC 摘要。下游查询、Magic Link 封装和重发复用都继续复用这个历史
    列名，避免把范围扩大到 schema / migration。
    """

    return _normalize_invite_code(invite_code)


def build_invitation_magic_link_token(
    *,
    invite_code_digest: str,
    target_email: str,
    expires_at: datetime,
) -> str:
    """Build a signed Magic Link token without exposing the raw invite code."""

    normalized_email = target_email.strip().lower()
    signature = _build_signature(
        invite_code_digest=invite_code_digest,
        target_email=normalized_email,
        expires_at=expires_at,
    )
    envelope = {
        "invite_code_digest": invite_code_digest,
        "target_email": normalized_email,
        "expires_at": _canonical_datetime_text(expires_at),
        "signature": signature,
    }
    raw = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def parse_invitation_magic_link_token(token: str) -> InvitationMagicLinkPayload | None:
    """Parse and verify a signed invitation token envelope."""

    try:
        raw = base64.urlsafe_b64decode(_restore_base64_padding(token.strip()))
        payload: dict[str, Any] = json.loads(raw.decode("utf-8"))
        invite_code_digest = payload["invite_code_digest"]
        target_email = payload["target_email"]
        expires_at = datetime.fromisoformat(payload["expires_at"])
        signature = payload["signature"]
    except (
        binascii.Error,
        KeyError,
        TypeError,
        UnicodeError,
        ValueError,
        json.JSONDecodeError,
    ):
        return None
    if not all(isinstance(value, str) for value in (invite_code_digest, target_email, signature)):
        return None
    if not invite_code_digest or not target_email or not signature:
        return None
    expected = _build_signature(
        invite_code_digest=invite_code_digest,
        target_email=target_email,
        expires_at=expires_at,
    )
    if not hmac.compare_digest(signature, expected):
        return None
    return InvitationMagicLinkPayload(
        invite_code_digest=invite_code_digest,
        target_email=target_email,
        expires_at=expires_at,
        signature=signature,
    )


def magic_link_token_matches_invitation(*, token: str, invitation: RowMapping) -> bool:
    """Return whether a signed token still matches the current pending row.

    未过期 invitation 的重发会复用同一套邀请码列值/expires_at，因此早先
    邮件中的 Magic Link 仍然有效；只有过期后重新签发的新行才会产生新 token。
    """

    payload = parse_invitation_magic_link_token(token)
    if payload is None:
        return False
    invite_code_digest = invitation["invite_code_digest"]
    target_email = invitation["target_email"]
    expires_at = invitation["expires_at"]
    if not isinstance(invite_code_digest, str) or not isinstance(target_email, str):
        return False
    if not isinstance(expires_at, datetime):
        return False
    return (
        hmac.compare_digest(payload.invite_code_digest, invite_code_digest)
        and payload.target_email == target_email
        and _canonical_datetime_text(payload.expires_at) == _canonical_datetime_text(expires_at)
    )


def _build_signature(
    *,
    invite_code_digest: str,
    target_email: str,
    expires_at: datetime,
) -> str:
    signing_text = "|".join(
        (
            "invitation-magic-link-v1",
            invite_code_digest,
            target_email.strip().lower(),
            _canonical_datetime_text(expires_at),
        )
    )
    return hmac.new(
        _auth_link_secret().encode("utf-8"),
        signing_text.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _auth_link_secret() -> str:
    """Return the HMAC secret used for invite code derivation and signed links.

    本地 demo 默认值只用于无配置开发环境；生产部署应通过
    ``KEEYA_AUTH_LINK_SECRET`` 设置稳定密钥，避免部署重启导致链接失效。
    """

    return environ.get(AUTH_LINK_SECRET_ENV, _LOCAL_DEMO_LINK_SECRET)


def _normalize_invite_code(invite_code: str) -> str:
    return invite_code.strip().upper()


def _canonical_datetime_text(value: datetime) -> str:
    """Return stable datetime text for DB round-trips that may drop tzinfo."""

    if value.tzinfo is None:
        return value.replace(microsecond=value.microsecond).isoformat()
    return value.astimezone(UTC).replace(tzinfo=None).isoformat()


def _restore_base64_padding(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return f"{raw}{padding}".encode("ascii")
