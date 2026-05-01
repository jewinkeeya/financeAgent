from __future__ import annotations

from datetime import UTC, datetime

from keeya_api.infra.structured_logging import structured_log_payload
from keeya_domain import TaskState


def test_structured_log_payload_keeps_mapping_access_and_stable_json_text() -> None:
    payload = structured_log_payload(
        {
            "z_field": 1,
            "task_state": TaskState.QUEUED,
            "occurred_at": datetime(2026, 4, 24, 9, 30, tzinfo=UTC),
            "nested": {
                "b": 2,
                "a": 1,
            },
        }
    )

    # 中文注释：大量既有测试会直接检查 `record.args[0]["event_type"]` 这类行为，
    # 因此共享 wrapper 不能只优化字符串输出，还必须保持 Mapping 访问语义不变。
    assert payload["task_state"] is TaskState.QUEUED
    assert str(payload) == (
        '{"nested": {"a": 1, "b": 2}, "occurred_at": "2026-04-24T09:30:00+00:00", '
        '"task_state": "queued", "z_field": 1}'
    )
