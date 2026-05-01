from __future__ import annotations

from collections.abc import Mapping

from keeya_skills.context import SkillContext
from keeya_skills.ingestion.invoice_service_values import _normalize_text

DEFAULT_OVERRIDE_REASON = "manual_confirmation"
CONFIRMED_STATUS = "confirmed"
NEEDS_MORE_INPUT_STATUS = "needs_more_input"
REJECTED_STATUS = "rejected"
FAIL_STATUS = "FAIL"


def _confirmed_fields(arguments: Mapping[str, object]) -> dict[str, object]:
    confirmed_fields = arguments.get("confirmed_fields")
    if isinstance(confirmed_fields, Mapping):
        return dict(confirmed_fields)

    confirmed_values = arguments.get("confirmed_values")
    if isinstance(confirmed_values, Mapping):
        return dict(confirmed_values)
    return {}


def _resolve_override_by(
    arguments: Mapping[str, object],
    context: SkillContext,
) -> object:
    if "override_by" in arguments:
        return arguments["override_by"]
    if "actor_id" in arguments:
        return arguments["actor_id"]
    if "override_by" in context.metadata:
        return context.metadata["override_by"]
    if "actor_id" in context.metadata:
        return context.metadata["actor_id"]
    return context.role


def _resolve_override_reason(arguments: Mapping[str, object]) -> object:
    if "override_reason" in arguments:
        return arguments["override_reason"]
    return DEFAULT_OVERRIDE_REASON


def _resolve_confirmation_status(
    *,
    arguments: Mapping[str, object],
    confirmed_values: Mapping[str, object],
    verification_status: str,
) -> str:
    explicit_status = _normalize_text(arguments.get("confirmation_status"))
    if explicit_status in {
        CONFIRMED_STATUS,
        NEEDS_MORE_INPUT_STATUS,
        REJECTED_STATUS,
    }:
        return explicit_status

    if not confirmed_values:
        return NEEDS_MORE_INPUT_STATUS
    if verification_status == FAIL_STATUS:
        return NEEDS_MORE_INPUT_STATUS
    return CONFIRMED_STATUS


def _build_confirmation_message(
    *,
    confirmation_status: str,
    verification_status: str,
) -> str:
    return (
        "Finance confirmation recorded with "
        f"confirmation_status={confirmation_status} and "
        f"verification_status={verification_status}."
    )
