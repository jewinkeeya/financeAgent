from __future__ import annotations

from typing import Any

from keeya_worker.runtime.registry import get_runtime_executor


def process_queued_persisted_job(job_type: str, job_id: str | None = None) -> Any:
    """按持久化 job_type 分发到对应 worker runtime。

    中文说明：
    该模块是调度器面向 `jobs.job_type` 的薄分发层，只负责从 registry 解析 executor
    并透传 `job_id`。它不读取或修改任务状态、不实现业务 fallback，也不把周期能力
    当作持久化任务执行；未知 job_type 与 `payment_execution` 保留类型必须沿用
    registry 的 fail closed 行为向上抛出，避免误执行未规划链路。
    """

    executor = get_runtime_executor(job_type)
    return executor(job_id)
