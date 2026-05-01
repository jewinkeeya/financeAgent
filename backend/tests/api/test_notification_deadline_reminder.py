from __future__ import annotations

from datetime import UTC, datetime, timedelta

from keeya_api.application.notification_deadline_reminder import (
    DEADLINE_REMINDER_EVENT_TYPE,
    REMINDER_POINTS,
    build_deadline_reminder_dedupe_key,
    compute_reminder_schedule,
    extract_sent_reminder_points,
    select_due_reminder_point,
)


def test_compute_reminder_schedule_returns_prd_offsets_for_deadline() -> None:
    """
    测试说明：
    测试场景标识：
    test_compute_reminder_schedule_returns_prd_offsets_for_deadline
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    deadline_at = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)

    assert compute_reminder_schedule(deadline_at) == (
        ("24h", datetime(2026, 4, 19, 10, 0, tzinfo=UTC)),
        ("2h", datetime(2026, 4, 20, 8, 0, tzinfo=UTC)),
    )


def test_select_due_reminder_point_returns_none_before_first_trigger() -> None:
    """
    测试说明：
    测试场景标识：
    test_select_due_reminder_point_returns_none_before_first_trigger
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    deadline_at = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)

    assert (
        select_due_reminder_point(
            now=datetime(2026, 4, 19, 9, 59, tzinfo=UTC),
            deadline_at=deadline_at,
            sent_points=(),
        )
        is None
    )


def test_select_due_reminder_point_returns_24h_when_first_point_is_due() -> None:
    """
    测试说明：
    测试场景标识：
    test_select_due_reminder_point_returns_24h_when_first_point_is_due
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    deadline_at = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)

    assert select_due_reminder_point(
        now=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
        deadline_at=deadline_at,
        sent_points=(),
    ) == ("24h", datetime(2026, 4, 19, 10, 0, tzinfo=UTC))


def test_select_due_reminder_point_only_backfills_latest_overdue_unsent_point() -> None:
    """
    测试说明：
    测试场景标识：
    test_select_due_reminder_point_only_backfills_latest_overdue_unsent_point
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    deadline_at = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)

    # worker 如果错过了 24h tick，并且跑到距离截止只剩 1 小时时，
    # 只能补发最晚的未发送点位（这里是 2h），不能把 24h 和 2h 在同一次 tick
    # 全部补出来，否则用户会收到同一轮提醒的“历史债务”洪泛，和 merge-plan
    # 约定的补发策略冲突。
    assert select_due_reminder_point(
        now=datetime(2026, 4, 20, 9, 0, tzinfo=UTC),
        deadline_at=deadline_at,
        sent_points=(),
    ) == ("2h", datetime(2026, 4, 20, 8, 0, tzinfo=UTC))


def test_select_due_reminder_point_does_not_backfill_older_point_after_later_point_sent() -> None:
    """
    测试说明：
    测试场景标识：
    test_select_due_reminder_point_does_not_backfill_older_point_after_later_point_sent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    deadline_at = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)

    # 如果 2h 已经发出，后续 tick 不能再反向补发 24h。
    # 否则同一轮 reminder 会先收到更近的提醒，再收到更早的提醒，直接破坏
    # merge-plan 里“overdue 只补发最晚未发送点”的节奏约束。
    assert (
        select_due_reminder_point(
            now=datetime(2026, 4, 20, 9, 0, tzinfo=UTC),
            deadline_at=deadline_at,
            sent_points=("2h",),
        )
        is None
    )


def test_select_due_reminder_point_returns_none_after_deadline() -> None:
    """
    测试说明：
    测试场景标识：
    test_select_due_reminder_point_returns_none_after_deadline
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    deadline_at = datetime(2026, 4, 20, 10, 0, tzinfo=UTC)

    assert (
        select_due_reminder_point(
            now=deadline_at,
            deadline_at=deadline_at,
            sent_points=(),
        )
        is None
    )


def test_extract_sent_reminder_points_only_keeps_current_round_points() -> None:
    # 同一个 job 可以跨多个 `requires_user_action` 轮次进入 reminder，
    # 因此 sent-point 识别必须同时锚定当前 `job_id + message_version`，否则旧轮次
    # 的 reminder 会错误压制新 deadline 的提醒。
    """
    测试说明：
    测试场景标识：
    test_extract_sent_reminder_points_only_keeps_current_round_points
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert extract_sent_reminder_points(
        job_id="job-1",
        recipient_id="user-1",
        channel="desktop",
        message_version=3,
        dedupe_keys=(
            build_deadline_reminder_dedupe_key(
                job_id="job-1",
                recipient_id="user-1",
                channel="desktop",
                message_version=3,
                reminder_point="24h",
            ),
            build_deadline_reminder_dedupe_key(
                job_id="job-1",
                recipient_id="user-1",
                channel="desktop",
                message_version=2,
                reminder_point="2h",
            ),
            "job-1:deadline_reminder:3:malformed",
            build_deadline_reminder_dedupe_key(
                job_id="job-2",
                recipient_id="user-1",
                channel="desktop",
                message_version=3,
                reminder_point="2h",
            ),
            build_deadline_reminder_dedupe_key(
                job_id="job-1",
                recipient_id="user-2",
                channel="team_bot",
                message_version=3,
                reminder_point="2h",
            ),
        ),
    ) == frozenset({"24h"})


def test_extract_sent_reminder_points_does_not_treat_other_route_as_current_round_sent() -> None:
    """
    测试说明：
    测试场景标识：
    test_extract_sent_reminder_points_does_not_treat_other_route_as_current_round_sent
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert extract_sent_reminder_points(
        job_id="job-1",
        recipient_id="user-1",
        channel="desktop",
        message_version=3,
        dedupe_keys=(
            build_deadline_reminder_dedupe_key(
                job_id="job-1",
                recipient_id="user-2",
                channel="team_bot",
                message_version=3,
                reminder_point="2h",
            ),
        ),
    ) == frozenset()


def test_reminder_point_configuration_matches_prd_contract() -> None:
    """
    测试说明：
    测试场景标识：
    test_reminder_point_configuration_matches_prd_contract
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert DEADLINE_REMINDER_EVENT_TYPE == "deadline_reminder"
    assert tuple((point.key, point.offset) for point in REMINDER_POINTS) == (
        ("24h", timedelta(hours=24)),
        ("2h", timedelta(hours=2)),
    )
