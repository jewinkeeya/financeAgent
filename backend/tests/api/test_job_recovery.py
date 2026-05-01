from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from keeya_api.application.job_recovery import JobRecoveryInput, recover_job
from keeya_api.application.task_state_guard import JobState

NOW = datetime(2026, 4, 15, 12, 0, tzinfo=UTC)


def _make_input(
    *,
    state: JobState,
    lease_expires_at: datetime | None = None,
    heartbeat_at: datetime | None = None,
    business_result_written: bool = False,
    user_action_materialized: bool = False,
    blocked_item_is_current: bool = False,
) -> JobRecoveryInput:
    return JobRecoveryInput(
        job_id="job_123",
        job_version=7,
        dedupe_key="job:job_123:v7",
        state=state,
        lease_expires_at=lease_expires_at,
        heartbeat_at=heartbeat_at,
        business_result_written=business_result_written,
        user_action_materialized=user_action_materialized,
        blocked_item_is_current=blocked_item_is_current,
    )


def _assert_identity_preserved(
    outcome_job_id: str,
    outcome_job_version: int,
    outcome_dedupe_key: str,
    job_input: JobRecoveryInput,
) -> None:
    assert outcome_job_id == job_input.job_id
    assert outcome_job_version == job_input.job_version
    assert outcome_dedupe_key == job_input.dedupe_key
    assert outcome_dedupe_key != ""


def test_running_job_with_active_lease_resumes_running() -> None:
    """
    测试说明：
    测试场景标识：
    test_running_job_with_active_lease_resumes_running
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="running",
        lease_expires_at=NOW + timedelta(minutes=1),
        heartbeat_at=NOW - timedelta(minutes=1),
    )

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "resume_running"
    assert outcome.new_state == "running"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_running_job_with_expired_lease_requeues_when_business_result_not_written() -> None:
    """
    测试说明：
    测试场景标识：
    test_running_job_with_expired_lease_requeues_when_business_result_not_written
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="running",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
        business_result_written=False,
    )

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "requeue_keep_identity"
    assert outcome.new_state == "queued"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_running_job_with_expired_lease_converges_when_business_result_already_written() -> None:
    """
    测试说明：
    测试场景标识：
    test_running_job_with_expired_lease_converges_when_business_result_already_written
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="running",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
        business_result_written=True,
    )

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "converge_succeeded"
    assert outcome.new_state == "succeeded"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


@pytest.mark.parametrize(
    "lease_expires_at",
    [
        None,
        NOW - timedelta(minutes=1),
        NOW + timedelta(minutes=1),
    ],
)
def test_queued_job_requeues_with_same_identity_regardless_of_lease(
    lease_expires_at: datetime | None,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_queued_job_requeues_with_same_identity_regardless_of_lease
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="queued",
        lease_expires_at=lease_expires_at,
        heartbeat_at=NOW - timedelta(minutes=2),
    )

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "requeue_keep_identity"
    assert outcome.new_state == "queued"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_queued_job_with_persisted_business_result_converges_to_succeeded() -> None:
    """
    测试说明：
    测试场景标识：
    test_queued_job_with_persisted_business_result_converges_to_succeeded
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="queued",
        lease_expires_at=NOW - timedelta(minutes=1),
        heartbeat_at=NOW - timedelta(minutes=2),
        business_result_written=True,
    )

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "converge_succeeded"
    assert outcome.new_state == "succeeded"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


@pytest.mark.parametrize("terminal_state", ["succeeded", "failed", "cancelled", "expired"])
def test_terminal_jobs_are_left_as_is(terminal_state: JobState) -> None:
    """
    测试说明：
    测试场景标识：
    test_terminal_jobs_are_left_as_is
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(state=terminal_state)

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "leave_as_is"
    assert outcome.new_state == terminal_state
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_pending_job_is_left_as_is() -> None:
    """
    测试说明：
    测试场景标识：
    test_pending_job_is_left_as_is
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(state="pending")

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "leave_as_is"
    assert outcome.new_state == "pending"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_requires_user_action_job_is_left_as_is() -> None:
    """
    测试说明：
    测试场景标识：
    test_requires_user_action_job_is_left_as_is
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(state="requires_user_action")

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "leave_as_is"
    assert outcome.new_state == "requires_user_action"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_requires_user_action_job_requeues_when_materialized_input_matches_current_blocker(
) -> None:
    """
    测试说明：
    测试场景标识：
    test_requires_user_action_job_requeues_when_materialized_input_matches_current_blocker
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="requires_user_action",
        user_action_materialized=True,
        blocked_item_is_current=True,
    )

    outcome = recover_job(job_input, now=NOW)

    assert outcome.decision == "requeue_keep_identity"
    assert outcome.new_state == "queued"
    _assert_identity_preserved(
        outcome.kept_job_id,
        outcome.kept_job_version,
        outcome.kept_dedupe_key,
        job_input,
    )


def test_converged_succeeded_job_is_idempotent_on_recovery() -> None:
    """
    测试说明：
    测试场景标识：
    test_converged_succeeded_job_is_idempotent_on_recovery
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    job_input = _make_input(
        state="running",
        lease_expires_at=NOW - timedelta(seconds=1),
        heartbeat_at=NOW - timedelta(minutes=10),
        business_result_written=True,
    )

    first_outcome = recover_job(job_input, now=NOW)
    recovered_input = replace(job_input, state=first_outcome.new_state)

    second_outcome = recover_job(recovered_input, now=NOW)

    assert first_outcome.decision == "converge_succeeded"
    assert second_outcome.decision == "leave_as_is"
    assert second_outcome.new_state == "succeeded"
    _assert_identity_preserved(
        second_outcome.kept_job_id,
        second_outcome.kept_job_version,
        second_outcome.kept_dedupe_key,
        recovered_input,
    )
