from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

TASK_ACTION_PAYLOAD_SCHEMA = "task_action_payload_v1"
TASK_ACTION_PAYLOAD_REQUIRED_FIELDS = (
    "schema",
    "job_id",
    "job_item_id",
    "job_version",
    "message_version",
    "object_version",
    "action_type",
    "action_token",
    "actor_id",
    "actor_role",
    "expires_at",
    "resume_target",
    "resolution_payload",
)

ACTIVE_BINDING_STATUS = "active"
EMPLOYEE_TEAMS_ACTIONS = frozenset({"replacement", "handoff", "ack", "acknowledgment"})
DESKTOP_HANDOFF_ACTIONS = frozenset(
    {
        "confirm_fields",
        "mark_invalid",
        "ocr.confirm",
        "ocr.confirm_fields",
        "ocr.mark_invalid",
        "classification.manual_fix",
        "manual_fix",
        "report.finalize",
        "report_finalize",
    }
)
APPROVAL_ACTIONS = frozenset(
    {
        "approval.approve",
        "approval.reject",
        "approval.return",
        "approval.request_more_info",
        "owner.approval",
        "owner_approval",
    }
)

ACTION_PERMISSION_ALIASES: dict[str, frozenset[str]] = {
    "replacement": frozenset({"replacement", "teams.employee.replacement", "expense.supplement"}),
    "handoff": frozenset({"handoff", "teams.employee.handoff", "expense.supplement"}),
    "ack": frozenset({"ack", "acknowledgment", "teams.employee.ack"}),
    "acknowledgment": frozenset({"ack", "acknowledgment", "teams.employee.ack"}),
    "confirm_fields": frozenset({"confirm_fields", "ocr.confirm", "ocr.confirm_fields"}),
    "mark_invalid": frozenset({"mark_invalid", "ocr.mark_invalid"}),
    "ocr.confirm": frozenset({"confirm_fields", "ocr.confirm", "ocr.confirm_fields"}),
    "ocr.confirm_fields": frozenset({"confirm_fields", "ocr.confirm", "ocr.confirm_fields"}),
    "ocr.mark_invalid": frozenset({"mark_invalid", "ocr.mark_invalid"}),
    "classification.manual_fix": frozenset({"classification.manual_fix", "manual_fix"}),
    "manual_fix": frozenset({"classification.manual_fix", "manual_fix"}),
    "report.finalize": frozenset({"report.finalize", "report_finalize"}),
    "report_finalize": frozenset({"report.finalize", "report_finalize"}),
    "approval.approve": frozenset({"approval.approve"}),
    "approval.reject": frozenset({"approval.reject"}),
    "approval.return": frozenset({"approval.return"}),
    "approval.request_more_info": frozenset({"approval.request_more_info", "approval.return"}),
    "owner.approval": frozenset({"owner.approval"}),
    "owner_approval": frozenset({"owner_approval"}),
}


@dataclass(frozen=True, slots=True)
class TaskActionPayloadValidation:
    reason_code: str
    details: dict[str, object]


def validate_task_action_payload(
    payload: Mapping[str, object],
) -> TaskActionPayloadValidation | None:
    """校验 Teams card `task_action_payload_v1`。

    中文说明：
    这里返回具体字段级 details，避免正式动作失败时被折叠成笼统
    invalid payload，便于前端、Teams 和审计统一定位问题。
    """

    missing_fields = [
        field_name
        for field_name in TASK_ACTION_PAYLOAD_REQUIRED_FIELDS
        if field_name not in payload or payload[field_name] is None
    ]
    schema_valid = payload.get("schema") == TASK_ACTION_PAYLOAD_SCHEMA
    action_type = payload.get("action_type")
    resolution_payload = payload.get("resolution_payload")
    invalid_fields: list[str] = []
    if not isinstance(action_type, str) or not action_type.strip():
        invalid_fields.append("action_type")
    if not isinstance(resolution_payload, Mapping):
        invalid_fields.append("resolution_payload")
    elif isinstance(action_type, str) and action_type in APPROVAL_ACTIONS:
        invalid_fields.extend(
            invalid_approval_resolution_fields(
                action_type=action_type,
                resolution_payload=resolution_payload,
            )
        )

    if schema_valid and not missing_fields and not invalid_fields:
        return None

    details: dict[str, object] = {
        "schema_valid": schema_valid,
        "missing_fields": missing_fields,
    }
    if invalid_fields:
        details["invalid_fields"] = invalid_fields
    return TaskActionPayloadValidation(
        reason_code="invalid_action_payload",
        details=details,
    )


def invalid_approval_resolution_fields(
    *,
    action_type: str,
    resolution_payload: Mapping[str, object],
) -> list[str]:
    invalid_fields: list[str] = []
    if string_value(
        resolution_payload.get("ticket_id") or resolution_payload.get("approval_ticket_id")
    ) is None:
        invalid_fields.append("resolution_payload.ticket_id")
    if action_type == "approval.request_more_info" and not string_list(
        resolution_payload.get("missing_fields")
    ):
        invalid_fields.append("resolution_payload.missing_fields")
    return invalid_fields


def string_value(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        normalized = value.strip()
        return [normalized] if normalized else []
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def action_is_allowed(*, action_type: str, allowed_actions: frozenset[str]) -> bool:
    """按服务端恢复的 allowed_actions 判断动作权限，不读取 payload permissions。"""

    allowed_aliases = ACTION_PERMISSION_ALIASES.get(action_type, frozenset({action_type}))
    return bool(allowed_actions.intersection(allowed_aliases))
