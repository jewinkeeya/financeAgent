from __future__ import annotations

from keeya_api.application.task_action_token_validator import (
    is_action_lifecycle_reason,
    public_action_lifecycle_reason,
)


def test_action_lifecycle_reason_mapping_is_stable_for_router_410() -> None:
    """
    测试说明：
    守护 router 将内部 action-token 生命周期拒绝映射为 HTTP 410 的公共 reason。
    这里不直接 import FastAPI router，避免把测试绑到 handler 细节；公共映射变化
    会影响 OCR、银行流水和 Teams 卡片调用方刷新任务状态的判断。
    """
    assert is_action_lifecycle_reason("action_token_consumed") is True
    assert is_action_lifecycle_reason("payload_mismatch") is True
    assert is_action_lifecycle_reason("stale_submission") is True
    assert is_action_lifecycle_reason("actor_role_forbidden") is True
    assert is_action_lifecycle_reason("required_action_mismatch") is False
    assert public_action_lifecycle_reason("action_token_consumed") == (
        "EXPIRED_OR_CONSUMED_TOKEN"
    )
    assert public_action_lifecycle_reason("expired") == "EXPIRED_OR_CONSUMED_TOKEN"
    assert public_action_lifecycle_reason("superseded") == "SUPERSEDED_ACTION_TOKEN"
    assert public_action_lifecycle_reason("late_action_rejected") == "LATE_ACTION_REJECTED"


def test_action_lifecycle_reason_mapping_covers_public_lifecycle_states() -> None:
    """
    测试说明：
    merge-plan 要求 action token 生命周期 helper 覆盖 issued / consumed / expired /
    superseded / revoked / lock_lost。这里固定公共 reason 映射，避免 audit、card、
    telemetry 对同一生命周期状态输出不一致。
    """

    assert is_action_lifecycle_reason("issued") is True
    assert is_action_lifecycle_reason("revoked") is True
    assert is_action_lifecycle_reason("lock_lost") is True
    assert public_action_lifecycle_reason("issued") == "ACTION_TOKEN_ISSUED"
    assert public_action_lifecycle_reason("revoked") == "REVOKED_ACTION_TOKEN"
    assert public_action_lifecycle_reason("lock_lost") == "ACTION_TOKEN_LOCK_LOST"
