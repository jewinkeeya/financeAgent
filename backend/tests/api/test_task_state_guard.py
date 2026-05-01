from __future__ import annotations

from typing import get_args

import pytest

from keeya_api.application.task_state_guard import (
    FORBIDDEN_TRANSITIONS,
    ForbiddenTransitionError,
    JobState,
    assert_transition,
    can_auto_retry,
)


def test_job_state_literal_defines_all_prd_states() -> None:
    """
    测试说明：
    测试场景标识：
    test_job_state_literal_defines_all_prd_states
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert set(get_args(JobState)) == {
        "pending",
        "queued",
        "running",
        "requires_user_action",
        "succeeded",
        "failed",
        "cancelled",
        "expired",
    }


def test_forbidden_transitions_include_prd_blocked_pairs() -> None:
    """
    测试说明：
    测试场景标识：
    test_forbidden_transitions_include_prd_blocked_pairs
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert {
        ("succeeded", "running"),
        ("cancelled", "running"),
        ("expired", "running"),
        ("requires_user_action", "succeeded"),
    }.issubset(FORBIDDEN_TRANSITIONS)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("succeeded", "running"),
        ("cancelled", "running"),
        ("expired", "running"),
    ],
)
def test_assert_transition_rejects_terminal_states_reentering_running(
    current: JobState,
    target: JobState,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_assert_transition_rejects_terminal_states_reentering_running
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ForbiddenTransitionError) as exc_info:
        assert_transition(current, target)

    error = exc_info.value
    assert error.current == current
    assert error.target == target
    assert error.reason


def test_assert_transition_rejects_requires_user_action_to_succeeded_without_input() -> None:
    """
    测试说明：
    测试场景标识：
    test_assert_transition_rejects_requires_user_action_to_succeeded_without_input
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ForbiddenTransitionError) as exc_info:
        assert_transition("requires_user_action", "succeeded")

    error = exc_info.value
    assert error.current == "requires_user_action"
    assert error.target == "succeeded"
    assert "user input" in error.reason


def test_assert_transition_allows_requires_user_action_to_succeeded_with_input() -> None:
    """
    测试说明：
    测试场景标识：
    test_assert_transition_allows_requires_user_action_to_succeeded_with_input
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert_transition("requires_user_action", "succeeded", has_user_input=True)


def test_assert_transition_allows_non_forbidden_transition() -> None:
    """
    测试说明：
    测试场景标识：
    test_assert_transition_allows_non_forbidden_transition
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert_transition("failed", "queued")


@pytest.mark.parametrize(
    ("state", "attempt_count", "max_attempts", "expected"),
    [
        ("failed", 0, 3, True),
        ("failed", 2, 3, True),
        ("failed", 3, 3, False),
        ("failed", 4, 3, False),
        ("requires_user_action", 0, 3, False),
        ("succeeded", 0, 3, False),
        ("failed", 0, 0, False),
    ],
)
def test_can_auto_retry_respects_failed_state_and_max_attempts(
    state: JobState,
    attempt_count: int,
    max_attempts: int,
    expected: bool,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_can_auto_retry_respects_failed_state_and_max_attempts
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert can_auto_retry(state, attempt_count, max_attempts) is expected
