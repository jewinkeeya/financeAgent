from __future__ import annotations

from datetime import UTC, datetime
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

NOW = datetime(2026, 4, 18, 12, 0, tzinfo=UTC)


def _result(**overrides: int) -> SimpleNamespace:
    values = {
        "scanned_count": 3,
        "reminders_sent": 1,
        "expired_count": 2,
        "reconciled_count": 0,
        "skipped_count": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_tick_delegates_to_application_service_without_direct_table_writes() -> None:
    from keeya_worker.runtime.task_deadline_scheduler import process_task_deadline_tick

    with patch(
        "keeya_worker.runtime.task_deadline_scheduler.process_task_deadline_scan",
        return_value=_result(),
    ) as scan_mock:
        result = process_task_deadline_tick(now=NOW)

    scan_mock.assert_called_once_with(now=NOW, limit=None)
    assert result.scanned_count == 3
    assert result.reminders_sent == 1
    assert result.expired_count == 2


def test_scheduler_loop_caps_interval_at_sixty_seconds() -> None:
    from keeya_worker.runtime.task_deadline_scheduler import run_task_deadline_scheduler_loop

    sleeps: list[float] = []
    with patch(
        "keeya_worker.runtime.task_deadline_scheduler.process_task_deadline_scan",
        return_value=_result(scanned_count=1, reminders_sent=0, expired_count=1),
    ) as scan_mock:
        loop_result = run_task_deadline_scheduler_loop(
            interval_seconds=120,
            max_cycles=2,
            now_provider=lambda: NOW,
            sleep_fn=sleeps.append,
        )

    assert scan_mock.call_count == 2
    assert sleeps == [60.0]
    assert loop_result.cycles_completed == 2
    assert loop_result.last_tick.expired_count == 1


def test_scheduler_loop_stops_before_sleep_when_stop_event_is_set() -> None:
    from keeya_worker.runtime.task_deadline_scheduler import run_task_deadline_scheduler_loop

    stop_event = Event()
    stop_event.set()

    with patch(
        "keeya_worker.runtime.task_deadline_scheduler.process_task_deadline_scan",
        return_value=_result(scanned_count=0),
    ) as scan_mock:
        loop_result = run_task_deadline_scheduler_loop(
            stop_event=stop_event,
            max_cycles=3,
            now_provider=lambda: NOW,
            sleep_fn=lambda _: pytest.fail("sleep should not run for a pre-set stop_event"),
        )

    scan_mock.assert_not_called()
    assert loop_result.cycles_completed == 0
    assert loop_result.last_tick is None


def test_periodic_scheduler_registry_exposes_deadline_tick_and_preserves_batch_executor() -> None:
    from keeya_worker.runtime import get_periodic_scheduler_executor, get_runtime_executor

    deadline_executor = get_periodic_scheduler_executor("task_deadline_scheduler")
    approval_mail_executor = get_periodic_scheduler_executor("approval_mail_retry_scheduler")
    batch_executor = get_runtime_executor("batch_attachment_process")

    assert deadline_executor.__name__ == "process_task_deadline_tick"
    assert approval_mail_executor.__name__ == "process_approval_mail_retry_tick"
    assert batch_executor.__name__ == "process_queued_batch_attachment_job"


def test_unknown_periodic_scheduler_name_raises_key_error() -> None:
    from keeya_worker.runtime import get_periodic_scheduler_executor

    with pytest.raises(KeyError, match="unsupported periodic scheduler"):
        get_periodic_scheduler_executor("classification")
