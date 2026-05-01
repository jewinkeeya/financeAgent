from __future__ import annotations

from datetime import datetime

from keeya_api.application.task_deadline import process_task_deadlines


def process_task_deadline_reminders(*, now: datetime | None = None) -> int:
    """兼容旧 deadline reminder worker 入口。

    中文说明：
    本模块保留给历史调用方使用，但不再拥有 SQL 扫描、通知写入或 telemetry
    编排职责。deadline 的 canonical owner 已收敛为
    `task_deadline_scheduler.py -> application/task_deadline.py -> infra/task_deadline_store.py`；
    因此这里必须只委托 application 服务，并把旧接口返回值保持为“本轮实际新增的
    reminder 通知数”。expired job 数量不计入返回值，避免旧调用方把终态过期误认为
    reminder 发送成功。
    """

    result = process_task_deadlines(now=now)
    return result.reminder_notifications_sent
