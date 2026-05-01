"""Runtime primitives for job execution."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from keeya_worker.runtime.batch_attachment import (
        BatchAttachmentRuntime,
        BatchAttachmentRuntimeResult,
    )
    from keeya_worker.runtime.memory import (
        MemorySchedulerLoopResult,
        MemorySchedulerResult,
        MemorySchedulerSweepResult,
    )
    from keeya_worker.runtime.task_deadline_scheduler import (
        TaskDeadlineSchedulerLoopResult,
    )

RuntimeExecutor = Callable[[str | None], Any]

__all__ = [
    "BatchAttachmentRuntime",
    "BatchAttachmentRuntimeResult",
    "MemorySchedulerLoopResult",
    "MemorySchedulerResult",
    "MemorySchedulerSweepResult",
    "TaskDeadlineSchedulerLoopResult",
    "discover_active_company_ids",
    "get_periodic_scheduler_executor",
    "get_runtime_capability",
    "get_runtime_executor",
    "process_approval_mail_retry_tick",
    "process_task_deadline_tick",
    "process_queued_batch_attachment_job",
    "run_task_deadline_scheduler_loop",
    "run_memory_scheduler_loop",
    "run_memory_scheduler_sweep",
    "tick_task_deadline_scheduler",
    "tick_memory_scheduler",
]


def get_runtime_executor(task_type: str) -> RuntimeExecutor:
    # 中文说明：
    # 包入口只委托 registry，避免在 `__init__` 里新增分支时误把 scheduler 暴露成
    # 持久化 job_type。registry 内部保持 lazy import，继续规避 runtime 循环导入。
    from keeya_worker.runtime.registry import get_runtime_executor as registry_get_runtime_executor

    return registry_get_runtime_executor(task_type)


def get_runtime_capability(name: str) -> Callable[..., Any]:
    # 中文说明：
    # deadline scheduler 是非持久化 runtime capability；单独导出能力入口可让
    # worker 进程按名称取用，同时不影响 `get_runtime_executor(job_type)` 的旧契约。
    from keeya_worker.runtime.registry import (
        get_runtime_capability as registry_get_runtime_capability,
    )

    return registry_get_runtime_capability(name)


def get_periodic_scheduler_executor(name: str) -> Callable[..., Any]:
    # 中文说明：
    # 周期 scheduler 与持久化 job executor 分开注册，确保 deadline scheduler 不会
    # 被误写成新的 jobs.job_type，同时兼容当前 worker 测试的旧入口名。
    from keeya_worker.runtime.registry import (
        get_periodic_scheduler_executor as registry_get_periodic_scheduler_executor,
    )

    return registry_get_periodic_scheduler_executor(name)


def __getattr__(name: str) -> Any:
    if name in {
        "BatchAttachmentRuntime",
        "BatchAttachmentRuntimeResult",
        "process_queued_batch_attachment_job",
    }:
        from keeya_worker.runtime import batch_attachment as batch_attachment_runtime

        return getattr(batch_attachment_runtime, name)

    if name in {
        "process_approval_mail_retry_tick",
    }:
        from keeya_worker.runtime import approval_mail_retry

        return getattr(approval_mail_retry, name)

    if name in {
        "TaskDeadlineSchedulerLoopResult",
        "process_task_deadline_tick",
        "run_task_deadline_scheduler_loop",
        "tick_task_deadline_scheduler",
    }:
        from keeya_worker.runtime import task_deadline_scheduler

        return getattr(task_deadline_scheduler, name)

    # `keeya_worker.runtime` 既被 OCR / statement runtime 作为包入口导入，
    # 也被 memory runtime 反向引用。这里不能在包初始化阶段就 eager import `memory`，
    # 否则 benchmark 只想拿 `runtime.jobs` 或 `runtime.benchmark` 时，也会把
    # `keeya_api.memory.runtime -> keeya_worker.runtime.memory` 这条链提前拉起，
    # 形成循环导入并让离线 runner 在 import 阶段直接崩溃。改成按需导出后，
    # 只有显式访问 memory scheduler 能力时才加载对应模块，其余 runtime 子模块可独立导入。
    if name in __all__:
        from keeya_worker.runtime import memory as memory_runtime

        return getattr(memory_runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
