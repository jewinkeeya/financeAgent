from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from keeya_contracts.auth import AuthContext
from keeya_domain import AppRole, Channel

logger = logging.getLogger(__name__)

ALLOWED_UI_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "ui.action",
        "artifact_export_clicked",
        "notification_opened",
        "open_desktop_from_bot",
        "handoff_to_finance_desktop",
    }
)
ALLOWED_UI_ROLES: frozenset[str] = frozenset(
    {"employee", "department_head", "finance", "owner"}
)
ALLOWED_UI_CHANNELS: frozenset[str] = frozenset(
    {Channel.DESKTOP.value, Channel.TEAM_BOT.value}
)
ALLOWED_UI_MODULES: frozenset[str] = frozenset(
    {"ocr", "classification", "approval", "reporting", "analysis"}
)

SAFE_CONTEXT_KEYS: frozenset[str] = frozenset(
    {
        "action_name",
        "artifact_id",
        "artifact_type",
        "destination_channel",
        "entrypoint",
        "error_code",
        "handoff_target",
        "job_version",
        "latency_ms",
        "message_version",
        "notification_type",
        "reason_code",
        "source_channel",
        "surface",
        "target",
        "target_type",
        "task_state",
        "trace_id",
        "verification_status",
    }
)
SENSITIVE_CONTEXT_KEY_FRAGMENTS: tuple[str, ...] = (
    "amount",
    "client",
    "content",
    "counterparty",
    "customer",
    "description",
    "file",
    "price",
    "raw",
    "supplier",
    "text",
    "total",
    "vendor",
)
SAFE_CONTEXT_STRING_PATTERN = re.compile(r"^[A-Za-z0-9_.:/@-]{1,128}$")


class UiTelemetryTrackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=128)
    event_type: str = Field(min_length=1, max_length=80)
    occurred_at: datetime
    company_ref: str = Field(min_length=1, max_length=128)
    role: str = Field(min_length=1, max_length=32)
    channel: str = Field(min_length=1, max_length=32)
    module: str = Field(min_length=1, max_length=32)
    task_id: str | None = Field(default=None, max_length=128)
    business_ref_type: str | None = Field(default=None, max_length=80)
    business_ref_id: str | None = Field(default=None, max_length=128)
    context: dict[str, object] = Field(default_factory=dict)

    @field_validator("event_id", "company_ref")
    @classmethod
    def _strip_required_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("field must not be blank")
        return normalized

    @field_validator("task_id", "business_ref_type", "business_ref_id")
    @classmethod
    def _strip_optional_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("event_type")
    @classmethod
    def _validate_event_type(cls, value: str) -> str:
        return _validate_allowed_value(
            value,
            allowed_values=ALLOWED_UI_EVENT_TYPES,
            field_name="event_type",
        )

    @field_validator("role")
    @classmethod
    def _validate_role(cls, value: str) -> str:
        return _validate_allowed_value(
            value,
            allowed_values=ALLOWED_UI_ROLES,
            field_name="role",
        )

    @field_validator("channel")
    @classmethod
    def _validate_channel(cls, value: str) -> str:
        return _validate_allowed_value(
            value,
            allowed_values=ALLOWED_UI_CHANNELS,
            field_name="channel",
        )

    @field_validator("module")
    @classmethod
    def _validate_module(cls, value: str) -> str:
        return _validate_allowed_value(
            value,
            allowed_values=ALLOWED_UI_MODULES,
            field_name="module",
        )

    @field_validator("occurred_at")
    @classmethod
    def _validate_occurred_at_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include timezone")
        return value


class UiTelemetryTrackResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool = True
    event_id: str


@dataclass(frozen=True, slots=True)
class UiTelemetryAuthMismatchError(Exception):
    detail: str


def track_ui_telemetry_event(
    *,
    request: UiTelemetryTrackRequest,
    auth_context: AuthContext,
    telemetry_logger: logging.Logger | None = None,
) -> UiTelemetryTrackResponse:
    # 前端埋点 payload 可以被浏览器或 Bot 客户端伪造，所以这里
    # 必须用服务端恢复出的 AuthContext 做二次比对；该函数只写脱敏日志，
    # 不触碰任务表、业务结果表或任何可被下游当作正式真相的数据源。
    _assert_request_matches_auth_context(request=request, auth_context=auth_context)

    log_payload = build_ui_telemetry_log_payload(request)
    (telemetry_logger or logger).info("ui_telemetry %s", log_payload)
    return UiTelemetryTrackResponse(event_id=request.event_id)


def build_ui_telemetry_log_payload(
    request: UiTelemetryTrackRequest,
) -> dict[str, object]:
    # 日志 payload 只保留 PRD 要求的归因字段和安全引用字段；
    # context 使用 allowlist 过滤，避免金额、客户名、原始文本或文件内容以
    # “调试上下文”的名义进入长期日志。
    payload: dict[str, object] = {
        "event_id": request.event_id,
        "event_type": request.event_type,
        "occurred_at": _format_utc_timestamp(request.occurred_at),
        "company_ref": request.company_ref,
        "role": request.role,
        "channel": request.channel,
        "module": request.module,
    }
    _set_if_present(payload, "task_id", request.task_id)
    _set_if_present(payload, "business_ref_type", request.business_ref_type)
    _set_if_present(payload, "business_ref_id", request.business_ref_id)

    sanitized_context = _sanitize_context(request.context)
    if sanitized_context:
        payload["context"] = sanitized_context
    return payload


def _assert_request_matches_auth_context(
    *,
    request: UiTelemetryTrackRequest,
    auth_context: AuthContext,
) -> None:
    if request.company_ref != auth_context.company_id:
        raise UiTelemetryAuthMismatchError(
            "request company_ref does not match auth context"
        )
    if request.role != _normalize_auth_role(auth_context.role):
        raise UiTelemetryAuthMismatchError("request role does not match auth context")
    if request.channel != auth_context.channel.value:
        raise UiTelemetryAuthMismatchError("request channel does not match auth context")


def _normalize_auth_role(role: AppRole) -> str:
    if role is AppRole.EMPLOYEE:
        return "employee"
    if role is AppRole.DEPARTMENT_HEAD:
        return "department_head"
    if role is AppRole.FINANCE:
        return "finance"
    if role is AppRole.OWNER:
        return "owner"
    raise UiTelemetryAuthMismatchError("auth role cannot submit ui telemetry")


def _validate_allowed_value(
    value: str,
    *,
    allowed_values: frozenset[str],
    field_name: str,
) -> str:
    normalized = value.strip()
    if normalized not in allowed_values:
        raise ValueError(f"{field_name} is not supported")
    return normalized


def _format_utc_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _set_if_present(payload: dict[str, object], key: str, value: str | None) -> None:
    if value is not None:
        payload[key] = value


def _sanitize_context(context: Mapping[str, object]) -> dict[str, object]:
    sanitized: dict[str, object] = {}
    for key, raw_value in context.items():
        normalized_key = key.strip()
        if normalized_key not in SAFE_CONTEXT_KEYS:
            continue
        if _is_sensitive_context_key(normalized_key):
            continue
        sanitized_value = _sanitize_context_value(raw_value)
        if sanitized_value is not None:
            sanitized[normalized_key] = sanitized_value
    return sanitized


def _is_sensitive_context_key(key: str) -> bool:
    lowered_key = key.lower()
    return any(fragment in lowered_key for fragment in SENSITIVE_CONTEXT_KEY_FRAGMENTS)


def _sanitize_context_value(value: object) -> object | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        return None
    if isinstance(value, str):
        normalized = value.strip()
        if SAFE_CONTEXT_STRING_PATTERN.fullmatch(normalized):
            return normalized
    return None
