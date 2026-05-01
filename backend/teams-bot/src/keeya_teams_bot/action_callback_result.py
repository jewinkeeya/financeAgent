from __future__ import annotations

from keeya_api.application.task_action_token_validator import is_action_lifecycle_reason

TOKEN_TERMINAL_REASON_CODES = frozenset(
    {
        "action_token_consumed",
        "expired",
        "superseded",
        "revoked",
        "lock_lost",
        "late_action_rejected",
        "replay_rejected",
    }
)
TOKEN_CONFLICT_REASON_CODES = frozenset(
    {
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
        "version_mismatch_rejected",
    }
)
UNAUTHORIZED_REASON_CODES = frozenset(
    {
        "teams_binding_missing",
        "teams_binding_inactive",
        "teams_identity_mismatch",
        "teams_actor_mismatch",
    }
)
FORBIDDEN_REASON_CODES = frozenset(
    {
        "teams_action_permission_denied",
        "actor_role_forbidden",
        "wrong_actor_rejected",
    }
)


def http_status_for_reason(reason_code: str | None) -> int:
    """将结构化失败原因映射为 HTTP facade 状态。

    中文说明：
    映射遵循 fail closed：身份缺失为 401、权限不足为 403、请求结构错误为
    422、action token 终态/过期为 410、版本或对象冲突为 409；未知失败默认 409。
    """

    if reason_code is None:
        return 409
    if reason_code in UNAUTHORIZED_REASON_CODES:
        return 401
    if reason_code in FORBIDDEN_REASON_CODES:
        return 403
    if reason_code == "invalid_action_payload":
        return 422
    if reason_code in TOKEN_TERMINAL_REASON_CODES:
        return 410
    if reason_code in TOKEN_CONFLICT_REASON_CODES or is_action_lifecycle_reason(reason_code):
        return 409
    if reason_code in {"teams_action_unsupported", "unsupported_formal_action"}:
        return 422
    if reason_code == "teams_action_handler_missing":
        return 503
    if reason_code == "desktop_handoff":
        return 409
    return 409
