from __future__ import annotations

from collections.abc import Callable, Iterable
from importlib import import_module
from typing import Any, Final, cast

RuntimeExecutor = Callable[[str | None], Any]
RuntimeCapability = Callable[..., Any]
_ExecutorPath = tuple[str, str]

# 中文说明：
# 这里是持久化 `jobs.job_type` 到 worker runtime 函数的唯一注册表。注册表只保存
# 模块路径和函数名，`get_runtime_executor()` 被调用时才 lazy import 具体 runtime，
# 避免 worker 包初始化阶段把 OCR、报表、benchmark 等重依赖全部拉起并形成循环导入。
# `payment_execution` 虽在 PRD 词汇表中保留，但当前发布没有 executor，因此不进入该表。
_PERSISTED_JOB_EXECUTOR_PATHS: Final[dict[str, _ExecutorPath]] = {
    "bank_statement_parse": (
        "keeya_worker.runtime.bank_statement",
        "process_queued_bank_statement_job",
    ),
    "invoice_ocr": ("keeya_worker.runtime.ocr", "process_queued_ocr_job"),
    "batch_attachment_process": (
        "keeya_worker.runtime.batch_attachment",
        "process_queued_batch_attachment_job",
    ),
    "classification": (
        "keeya_worker.runtime.classification",
        "process_queued_classification_job",
    ),
    "reconciliation": (
        "keeya_worker.runtime.classification",
        "process_queued_classification_job",
    ),
    "report_generation": (
        "keeya_worker.runtime.report_generation",
        "process_queued_report_generation_job",
    ),
    "analysis_query": (
        "keeya_worker.runtime.analysis_query",
        "process_queued_analysis_query_job",
    ),
    "export_prepare": (
        "keeya_worker.runtime.export_prepare",
        "process_queued_export_prepare_job",
    ),
    "benchmark_eval": (
        "keeya_worker.runtime.benchmark_eval",
        "process_queued_benchmark_eval_job",
    ),
}
_RESERVED_PERSISTED_JOB_TYPES: Final[frozenset[str]] = frozenset({"payment_execution"})


def validate_persisted_job_types(job_types: Iterable[str]) -> None:
    """校验启动配置中的持久化 job_type 是否全部可执行。

    中文说明：
    该函数用于 worker 启动或队列配置加载阶段提前 fail closed。它只验证 job_type
    是否属于当前发布允许执行的集合，不 import 具体 runtime，避免“校验配置”意外
    触发外部 provider、数据库或 benchmark 依赖初始化。`payment_execution` 与未知
    类型都会被判定为 unsupported，必须等后续 planner 明确启用后才能加入 executor 表。
    """

    unsupported = sorted(
        job_type
        for job_type in job_types
        if job_type not in _PERSISTED_JOB_EXECUTOR_PATHS
    )
    if unsupported:
        raise ValueError(
            "unsupported persisted job_type(s): " + ", ".join(unsupported)
        )


def get_runtime_executor(task_type: str) -> RuntimeExecutor:
    """返回持久化 job_type executor。

    中文说明：
    deadline scheduler 不是新的 job_type，不能从这里暴露；该入口只服务已经落到
    `jobs.job_type` 的业务任务。保留 fail closed 语义：保留类型、未知类型和周期
    capability 名称都不做 fallback，也不静默返回 noop。
    """

    if task_type in _RESERVED_PERSISTED_JOB_TYPES:
        raise KeyError(f"reserved persisted job_type has no executor: {task_type}")
    executor_path = _PERSISTED_JOB_EXECUTOR_PATHS.get(task_type)
    if executor_path is None:
        raise KeyError(f"unsupported persisted job_type={task_type}")
    module_name, function_name = executor_path
    module = import_module(module_name)
    return cast(RuntimeExecutor, getattr(module, function_name))


def get_periodic_scheduler_executor(name: str) -> RuntimeCapability:
    """返回非持久化周期 scheduler。

    中文说明：
    周期 scheduler 是 worker 能力，不写入 jobs.job_type。单独注册表能避免
    调度能力和业务任务类型混用。
    """

    if name == "task_deadline_scheduler":
        from keeya_worker.runtime.task_deadline_scheduler import process_task_deadline_tick

        return process_task_deadline_tick
    if name == "approval_mail_retry_scheduler":
        from keeya_worker.runtime.approval_mail_retry import process_approval_mail_retry_tick

        return process_approval_mail_retry_tick
    raise KeyError(f"unsupported periodic scheduler={name}")


def get_runtime_capability(name: str) -> RuntimeCapability:
    """兼容能力查询入口。

    中文说明：
    该入口供新调用方按 capability 名称获取 tick 函数；内部仍委托周期 scheduler
    注册表，保持“非持久化能力”边界。
    """

    return get_periodic_scheduler_executor(name)
