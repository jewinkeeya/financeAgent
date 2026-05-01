from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

_CONSUMED_ACTION_TOKENS_INPUT_KEY = "_consumed_action_tokens"
ACTION_TOKEN_PAYLOAD_SCHEMA = "task_action_payload_v1"
ACTION_TOKEN_LIFECYCLE_AUDIT_SCHEMA = "task_action_lifecycle_audit_v1"
ACTION_TOKEN_PAYLOAD_REQUIRED_FIELDS = (
    "schema",
    "job_id",
    "job_item_id",
    "job_version",
    "object_version",
    "action_type",
    "action_token",
    "actor_id",
    "actor_role",
    "expires_at",
    "resume_target",
    "resolution_payload",
)

_LIFECYCLE_REASON_CODES = frozenset(
    {
        "issued",
        "action_token_consumed",
        "expired",
        "superseded",
        "revoked",
        "lock_lost",
        "job_version_mismatch",
        "message_version_mismatch",
        "action_token_mismatch",
        "actor_mismatch",
        "object_version_mismatch",
        "job_item_mismatch",
        "action_type_mismatch",
        "resume_target_mismatch",
        "source_channel_mismatch",
        "source_file_mismatch",
        "payload_mismatch",
        "stale_submission",
        "actor_role_forbidden",
        "late_action_rejected",
    }
)


@dataclass(frozen=True, slots=True)
class ActionTokenContext:
    action_token: str
    job_version: int
    object_version: int | str
    actor_role: str | frozenset[str]
    expires_at: datetime
    required_fields: tuple[str, ...]


class ValidationError(str, Enum):
    MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
    STALE_JOB_VERSION = "STALE_JOB_VERSION"
    ACTION_TOKEN_MISMATCH = "ACTION_TOKEN_MISMATCH"
    ACTION_TOKEN_CONSUMED = "ACTION_TOKEN_CONSUMED"
    ACTION_EXPIRED = "ACTION_EXPIRED"
    ACTOR_ROLE_FORBIDDEN = "ACTOR_ROLE_FORBIDDEN"


@dataclass(frozen=True, slots=True)
class ValidationOutcome:
    is_valid: bool
    error: ValidationError | None = None


def safe_action_token_id(action_token: str | None) -> str | None:
    """把 raw action_token 转成可记录的稳定安全标识。

    中文说明：
    action token 是一次性动作凭证，不能出现在 telemetry、audit reason 或日志字段里。
    这里只返回带算法前缀的 SHA-256 摘要，调用方可用它关联同一次 token 生命周期，
    但无法从日志反推出原始凭证。
    """

    if action_token is None:
        return None
    digest = hashlib.sha256(action_token.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def build_action_token_lifecycle_audit_reason(
    *,
    company_id: str,
    job_id: str,
    job_item_id: str | None,
    job_version: int | None,
    message_version: int | None,
    object_version: int | str | None,
    action_type: str | None,
    action_token: str | None,
    actor_id: str,
    actor_role: str | None,
    resume_target: str | None,
    reason_code: str,
    job_type: str | None,
    occurred_at: datetime,
    expires_at: datetime | None = None,
    resolution_payload: Mapping[str, object] | None = None,
) -> str:
    """构造 action token 生命周期 audit reason。

    中文说明：
    该 reason 会进入 audit/telemetry 检索路径，因此必须稳定保留 job/item/version
    等定位字段；同时不能保存 raw action_token 或 resolution_payload 原文。调用方若
    需要排查 payload 差异，只能使用稳定 hash 做同一性比较。
    """

    payload: dict[str, object | None] = {
        "schema": ACTION_TOKEN_LIFECYCLE_AUDIT_SCHEMA,
        "version": 1,
        "reason_code": reason_code,
        "lifecycle_reason_code": reason_code,
        "safe_action_token_id": safe_action_token_id(action_token),
        "company_id": company_id,
        "job_id": job_id,
        "job_item_id": job_item_id,
        "job_version": job_version,
        "message_version": message_version,
        "object_version": object_version,
        "action_type": action_type,
        "actor_id": actor_id,
        "actor_role": actor_role,
        "resume_target": resume_target,
        "job_type": job_type,
        "occurred_at": _isoformat_utc(occurred_at),
        "expires_at": _isoformat_utc(expires_at) if expires_at is not None else None,
    }
    if resolution_payload is not None:
        payload["resolution_payload_hash"] = _mapping_hash(resolution_payload)
    return json.dumps(payload, ensure_ascii=True, sort_keys=True)


def action_token_lifecycle_reason_matches(
    reason: str | Mapping[str, object],
    *,
    company_id: str,
    job_id: str,
    job_item_id: str | None,
    job_version: int | None,
    message_version: int | None,
    action_type: str | None,
    action_token: str | None,
    actor_id: str,
) -> bool:
    """判断 audit reason 是否匹配一次 action token replay 身份。

    中文说明：
    replay 匹配必须限定到同一 job_item、同一版本、同一动作、同一 actor 和同一
    token 安全摘要，避免只按 job_id 命中后把不同动作的失败/成功记录混淆。
    """

    payload = _load_lifecycle_reason(reason)
    if payload.get("schema") != ACTION_TOKEN_LIFECYCLE_AUDIT_SCHEMA:
        return False
    return (
        payload.get("company_id") == company_id
        and payload.get("job_id") == job_id
        and payload.get("job_item_id") == job_item_id
        and payload.get("job_version") == job_version
        and payload.get("message_version") == message_version
        and payload.get("action_type") == action_type
        and payload.get("safe_action_token_id") == safe_action_token_id(action_token)
        and payload.get("actor_id") == actor_id
    )


def is_action_lifecycle_reason(reason_code: str | None) -> bool:
    """判断内部 reason 是否属于 action token 生命周期拒绝。

    中文说明：
    router 需要保持很薄，只根据 store/application 抛出的结构化 reason 决定
    HTTP 410 还是既有 409/422。缺字段、required_action_mismatch 等请求构造错误
    不在此集合内，避免把普通表单错误误报为 token 生命周期失效。
    """

    return reason_code in _LIFECYCLE_REASON_CODES


def public_action_lifecycle_reason(reason_code: str | None) -> str:
    """把内部生命周期原因归一成对外稳定 reason_code。

    中文说明：
    audit / telemetry / Teams card 可能来自不同调用路径，因此这里集中维护公共
    reason_code。`issued` 是非失败生命周期状态，其余终态或拒绝状态必须稳定映射，
    调用方不能把未知内部 reason 当成成功。
    """

    if reason_code == "issued":
        return "ACTION_TOKEN_ISSUED"
    if reason_code == "superseded":
        return "SUPERSEDED_ACTION_TOKEN"
    if reason_code == "revoked":
        return "REVOKED_ACTION_TOKEN"
    if reason_code == "lock_lost":
        return "ACTION_TOKEN_LOCK_LOST"
    if reason_code == "late_action_rejected":
        return "LATE_ACTION_REJECTED"
    return "EXPIRED_OR_CONSUMED_TOKEN"


def validate_action_token(
    submitted: ActionTokenContext,
    current: ActionTokenContext,
    now: datetime,
    actual_input: Mapping[str, object],
) -> ValidationOutcome:
    if _missing_required_fields(
        required_fields=submitted.required_fields,
        actual_input=actual_input,
    ):
        return ValidationOutcome(False, ValidationError.MISSING_REQUIRED_FIELD)

    if (
        submitted.job_version != current.job_version
        or submitted.object_version != current.object_version
    ):
        return ValidationOutcome(False, ValidationError.STALE_JOB_VERSION)

    if submitted.action_token != current.action_token:
        return ValidationOutcome(False, ValidationError.ACTION_TOKEN_MISMATCH)

    if submitted.action_token in _consumed_action_tokens(actual_input):
        return ValidationOutcome(False, ValidationError.ACTION_TOKEN_CONSUMED)

    if submitted.expires_at <= now or current.expires_at <= now:
        return ValidationOutcome(False, ValidationError.ACTION_EXPIRED)

    if not _is_actor_role_allowed(
        submitted_actor_role=submitted.actor_role,
        allowed_actor_roles=current.actor_role,
    ):
        return ValidationOutcome(False, ValidationError.ACTOR_ROLE_FORBIDDEN)

    return ValidationOutcome(True, None)


def _missing_required_fields(
    *,
    required_fields: tuple[str, ...],
    actual_input: Mapping[str, object],
) -> list[str]:
    return [field_name for field_name in required_fields if field_name not in actual_input]


def _consumed_action_tokens(actual_input: Mapping[str, object]) -> frozenset[str]:
    raw_tokens = actual_input.get(_CONSUMED_ACTION_TOKENS_INPUT_KEY)
    if raw_tokens is None or isinstance(raw_tokens, str):
        return frozenset()
    if not isinstance(raw_tokens, Iterable):
        return frozenset()
    return frozenset(str(token) for token in raw_tokens)


def _is_actor_role_allowed(
    *,
    submitted_actor_role: str | frozenset[str],
    allowed_actor_roles: str | frozenset[str],
) -> bool:
    if isinstance(submitted_actor_role, str):
        submitted_roles = frozenset({submitted_actor_role})
    else:
        submitted_roles = frozenset(submitted_actor_role)

    if isinstance(allowed_actor_roles, str):
        allowed_roles = frozenset({allowed_actor_roles})
    else:
        allowed_roles = frozenset(allowed_actor_roles)

    return bool(submitted_roles) and submitted_roles.issubset(allowed_roles)


def _mapping_hash(payload: Mapping[str, object]) -> str:
    serialized = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"


def _isoformat_utc(value: datetime) -> str:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _load_lifecycle_reason(reason: str | Mapping[str, object]) -> Mapping[str, object]:
    if isinstance(reason, Mapping):
        return reason
    try:
        loaded = json.loads(reason)
    except json.JSONDecodeError:
        return {}
    if not isinstance(loaded, Mapping):
        return {}
    return loaded
