from __future__ import annotations

from typing import Literal

JobState = Literal[
    "pending",
    "queued",
    "running",
    "requires_user_action",
    "succeeded",
    "failed",
    "cancelled",
    "expired",
]

FORBIDDEN_TRANSITIONS: frozenset[tuple[JobState, JobState]] = frozenset(
    {
        ("succeeded", "running"),
        ("cancelled", "running"),
        ("expired", "running"),
        ("requires_user_action", "succeeded"),
    }
)

_FORBIDDEN_REASON_BY_TRANSITION: dict[tuple[JobState, JobState], str] = {
    ("succeeded", "running"): "succeeded jobs cannot re-enter running",
    ("cancelled", "running"): "cancelled jobs cannot resume running",
    ("expired", "running"): "expired jobs cannot resume running",
    (
        "requires_user_action",
        "succeeded",
    ): "requires_user_action cannot transition to succeeded without valid user input",
}


class ForbiddenTransitionError(ValueError):
    def __init__(self, current: JobState, target: JobState, reason: str) -> None:
        self.current = current
        self.target = target
        self.reason = reason
        super().__init__(f"forbidden job transition {current!r} -> {target!r}: {reason}")


def assert_transition(
    current: JobState,
    target: JobState,
    *,
    has_user_input: bool = False,
) -> None:
    if current == "requires_user_action" and target == "succeeded" and has_user_input:
        return

    reason = _FORBIDDEN_REASON_BY_TRANSITION.get((current, target))
    if reason is None:
        return

    raise ForbiddenTransitionError(current, target, reason)


def can_auto_retry(state: JobState, attempt_count: int, max_attempts: int) -> bool:
    return state == "failed" and max_attempts > 0 and attempt_count < max_attempts
