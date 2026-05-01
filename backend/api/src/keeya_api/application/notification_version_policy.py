from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

VersionChangeReason = Literal[
    "state_change",
    "next_action_change",
    "deadline_change",
    "requires_user_action_round",
    "result_reference_change",
]


@dataclass(frozen=True, slots=True)
class NotificationVersionBump:
    old_version: int
    new_version: int
    applied_reasons: tuple[VersionChangeReason, ...]


def next_message_version(current: int, *, reasons: Iterable[VersionChangeReason]) -> int:
    return compute_bump(current, reasons).new_version


def compute_bump(
    current: int,
    reasons: Iterable[VersionChangeReason],
) -> NotificationVersionBump:
    if current < 1:
        raise ValueError("current must be >= 1")

    applied_reasons = _unique_reasons(reasons)
    new_version = current + 1 if applied_reasons else current
    return NotificationVersionBump(
        old_version=current,
        new_version=new_version,
        applied_reasons=applied_reasons,
    )


def _unique_reasons(
    reasons: Iterable[VersionChangeReason],
) -> tuple[VersionChangeReason, ...]:
    seen: set[VersionChangeReason] = set()
    ordered_reasons: list[VersionChangeReason] = []

    for reason in reasons:
        if reason in seen:
            continue
        seen.add(reason)
        ordered_reasons.append(reason)

    return tuple(ordered_reasons)
