from __future__ import annotations

from dataclasses import asdict, dataclass
from hmac import compare_digest
from typing import Any, Literal
from urllib.parse import urlparse


@dataclass(frozen=True, slots=True)
class TeamsIdentityResolution:
    company_id: str
    user_id: str | None
    binding_status: str
    matched_by: str
    actor_id: str
    actor_type: str
    needs_manual_review: bool


@dataclass(frozen=True, slots=True)
class TeamsCallbackAuthResult:
    allowed: bool
    mode: Literal["fake", "real"]
    http_status: int
    reason_code: str | None
    response_headers: dict[str, str]


def normalize_conversation_reference(
    conversation_reference: dict[str, Any],
) -> dict[str, str]:
    conversation = conversation_reference.get("conversation", {})
    bot = conversation_reference.get("bot", {})
    return {
        "service_url": str(conversation_reference.get("serviceUrl", "")),
        "conversation_id": str(conversation.get("id", "")),
        "bot_id": str(bot.get("id", "")),
    }


def build_identity_resolution_card(
    resolution: TeamsIdentityResolution,
) -> dict[str, object]:
    card = asdict(resolution)
    card["type"] = "identity_resolution"
    return card


def verify_teams_callback_auth(
    *,
    authorization_header: str | None,
    expected_bearer_token: str | None,
    real_tenant_enabled: bool,
    service_url: str | None,
    allowed_service_url_hosts: tuple[str, ...],
) -> TeamsCallbackAuthResult:
    """校验真实 Teams callback 的最小 HTTP 身份边界。

    中文说明：
    当前仓库的 Teams bot 仍以 SDK-less facade 为主，真实 HTTP endpoint 可直接复用
    这个结果决定是否继续调用 `handle_teams_action_callback`。fake 模式必须显式打
    `X-Keeya-Teams-Mode: fake`；真实模式必须校验 bearer token 和 serviceUrl host，
    且错误结果不得包含提交的 token 原文。
    """

    if not real_tenant_enabled:
        return TeamsCallbackAuthResult(
            allowed=True,
            mode="fake",
            http_status=200,
            reason_code=None,
            response_headers={"X-Keeya-Teams-Mode": "fake"},
        )

    response_headers = {"X-Keeya-Teams-Mode": "real"}
    submitted_token = _bearer_token(authorization_header)
    expected_token = str(expected_bearer_token or "").strip()
    if not submitted_token or not expected_token or not compare_digest(
        submitted_token,
        expected_token,
    ):
        return TeamsCallbackAuthResult(
            allowed=False,
            mode="real",
            http_status=401,
            reason_code="teams_callback_bearer_invalid",
            response_headers=response_headers,
        )

    service_host = _service_url_host(service_url)
    if allowed_service_url_hosts and service_host not in set(allowed_service_url_hosts):
        return TeamsCallbackAuthResult(
            allowed=False,
            mode="real",
            http_status=403,
            reason_code="teams_service_url_not_allowed",
            response_headers=response_headers,
        )

    return TeamsCallbackAuthResult(
        allowed=True,
        mode="real",
        http_status=200,
        reason_code=None,
        response_headers=response_headers,
    )


def _bearer_token(value: str | None) -> str | None:
    if value is None:
        return None
    prefix = "Bearer "
    if not value.startswith(prefix):
        return None
    token = value.removeprefix(prefix).strip()
    return token or None


def _service_url_host(value: str | None) -> str | None:
    if value is None:
        return None
    parsed = urlparse(value)
    if parsed.scheme != "https":
        return None
    return parsed.hostname
