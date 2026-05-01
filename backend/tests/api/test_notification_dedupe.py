from __future__ import annotations

from keeya_api.application.notification_dedupe import (
    NotificationDedupeKey,
    NotificationDedupeStore,
)


def _build_key(
    *,
    job_id: str = "job-1",
    event_type: str = "job_completed",
    recipient_id: str = "user-1",
    channel: str = "teams",
    message_version: int = 1,
) -> NotificationDedupeKey:
    return NotificationDedupeKey(
        job_id=job_id,
        event_type=event_type,
        recipient_id=recipient_id,
        channel=channel,
        message_version=message_version,
    )


def test_try_claim_returns_true_then_false_for_same_five_tuple() -> None:
    """
    测试说明：
    测试场景标识：
    test_try_claim_returns_true_then_false_for_same_five_tuple
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    store = NotificationDedupeStore()
    key = _build_key()

    assert store.try_claim(key) is True
    assert store.try_claim(key) is False


def test_different_message_version_is_treated_as_distinct_key() -> None:
    """
    测试说明：
    测试场景标识：
    test_different_message_version_is_treated_as_distinct_key
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    store = NotificationDedupeStore()

    assert store.try_claim(_build_key(message_version=1)) is True
    assert store.try_claim(_build_key(message_version=2)) is True


def test_different_channel_is_treated_as_distinct_key() -> None:
    """
    测试说明：
    测试场景标识：
    test_different_channel_is_treated_as_distinct_key
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    store = NotificationDedupeStore()

    assert store.try_claim(_build_key(channel="teams")) is True
    assert store.try_claim(_build_key(channel="email")) is True


def test_known_keys_returns_all_claimed_keys() -> None:
    """
    测试说明：
    测试场景标识：
    test_known_keys_returns_all_claimed_keys
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    store = NotificationDedupeStore()
    claimed_keys = {
        _build_key(channel="teams", message_version=1),
        _build_key(channel="email", message_version=1),
        _build_key(channel="teams", message_version=2),
    }

    for key in claimed_keys:
        assert store.try_claim(key) is True

    assert store.known_keys() == frozenset(claimed_keys)
