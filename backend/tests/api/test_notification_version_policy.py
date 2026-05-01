from __future__ import annotations

import pytest

from keeya_api.application.notification_version_policy import (
    compute_bump,
    next_message_version,
)


def test_next_message_version_increments_on_state_change() -> None:
    """
    测试说明：
    测试场景标识：
    test_next_message_version_increments_on_state_change
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert next_message_version(3, reasons=("state_change",)) == 4


def test_next_message_version_increments_on_next_action_change() -> None:
    """
    测试说明：
    测试场景标识：
    test_next_message_version_increments_on_next_action_change
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert next_message_version(3, reasons=("next_action_change",)) == 4


def test_next_message_version_only_increments_once_for_multiple_reasons() -> None:
    """
    测试说明：
    测试场景标识：
    test_next_message_version_only_increments_once_for_multiple_reasons
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert next_message_version(
        3,
        reasons=("state_change", "deadline_change", "next_action_change"),
    ) == 4


def test_next_message_version_keeps_current_version_when_reasons_empty() -> None:
    """
    测试说明：
    测试场景标识：
    test_next_message_version_keeps_current_version_when_reasons_empty
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    assert next_message_version(3, reasons=()) == 3


def test_next_message_version_rejects_non_positive_current_version() -> None:
    """
    测试说明：
    测试场景标识：
    test_next_message_version_rejects_non_positive_current_version
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    with pytest.raises(ValueError, match="current"):
        next_message_version(0, reasons=("state_change",))


def test_compute_bump_deduplicates_reasons_while_preserving_order() -> None:
    """
    测试说明：
    测试场景标识：
    test_compute_bump_deduplicates_reasons_while_preserving_order
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    bump = compute_bump(
        5,
        reasons=(
            "deadline_change",
            "state_change",
            "deadline_change",
            "result_reference_change",
            "state_change",
        ),
    )

    assert bump.old_version == 5
    assert bump.new_version == 6
    assert bump.applied_reasons == (
        "deadline_change",
        "state_change",
        "result_reference_change",
    )
