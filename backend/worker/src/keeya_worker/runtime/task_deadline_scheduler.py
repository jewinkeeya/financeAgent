from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Event

from keeya_api.application.task_deadline import (
    DeadlineProcessResult,
    TaskDeadlineScanResult,
    process_task_deadline_scan,
    process_task_deadlines,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TaskDeadlineSchedulerLoopResult:
    """deadline scheduler loop 的兼容执行摘要。

    中文说明：
    `last_tick` 使用旧 scan result 结构以兼容当前 worker 测试；这只是 runtime
    调度摘要，不代表任何财务业务结果可信。
    """

    cycles_completed: int
    last_tick: TaskDeadlineScanResult | None


def process_task_deadline_tick(
    *,
    now: datetime | None = None,
    limit: int | None = None,
) -> TaskDeadlineScanResult:
    """执行一轮兼容 tick。

    中文说明：
    worker 只调用 application 服务，不 import schema、不写 SQL 表；limit 只控制
    application scan 的 batch 大小，状态机和 CAS 仍由 application/infra 负责。
    """

    return process_task_deadline_scan(now=now, limit=limit)


def tick_task_deadline_scheduler(
    *,
    now: datetime | None = None,
    batch_size: int = 100,
) -> DeadlineProcessResult:
    """执行一轮 deadline scheduler 新入口。

    中文说明：
    该入口供 registry capability 使用；它透传时间和 batch_size 给 application，
    worker 层不持有任何 DB 表引用，避免绕过 CAS 与 audit 幂等。
    """

    effective_now = now or datetime.now(UTC)
    result = process_task_deadlines(now=effective_now, batch_size=batch_size)
    logger.info(
        "task_deadline_scheduler_tick scanned=%s reminders=%s expired=%s skips=%s",
        result.scanned_jobs,
        result.reminder_notifications_sent,
        result.expired_jobs,
        result.notification_skips,
    )
    return result


def run_task_deadline_scheduler_loop(
    *,
    interval_seconds: float = 60.0,
    max_cycles: int | None = None,
    stop_event: Event | None = None,
    now_provider: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> TaskDeadlineSchedulerLoopResult:
    """运行可控 deadline scheduler loop。

    中文说明：
    interval 被限制在 60 秒以内，避免误配置导致 reminder/expired 收敛过慢；
    stop_event 在每轮前检查，已置位时不执行 tick、不 sleep，便于 worker 停机。
    """

    interval = min(float(interval_seconds), 60.0)
    cycles_completed = 0
    last_tick: TaskDeadlineScanResult | None = None
    while max_cycles is None or cycles_completed < max_cycles:
        if stop_event is not None and stop_event.is_set():
            break
        effective_now = now_provider() if now_provider is not None else datetime.now(UTC)
        last_tick = process_task_deadline_tick(now=effective_now)
        cycles_completed += 1
        if max_cycles is not None and cycles_completed >= max_cycles:
            break
        if stop_event is not None and stop_event.is_set():
            break
        sleep_fn(interval)
    return TaskDeadlineSchedulerLoopResult(
        cycles_completed=cycles_completed,
        last_tick=last_tick,
    )
