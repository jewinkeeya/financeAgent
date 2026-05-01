from __future__ import annotations

import pytest

EXPECTED_EXECUTORS = {
    "bank_statement_parse": "process_queued_bank_statement_job",
    "invoice_ocr": "process_queued_ocr_job",
    "batch_attachment_process": "process_queued_batch_attachment_job",
    "classification": "process_queued_classification_job",
    "reconciliation": "process_queued_classification_job",
    "report_generation": "process_queued_report_generation_job",
    "analysis_query": "process_queued_analysis_query_job",
    "export_prepare": "process_queued_export_prepare_job",
    "benchmark_eval": "process_queued_benchmark_eval_job",
}


@pytest.mark.parametrize(("job_type", "executor_name"), EXPECTED_EXECUTORS.items())
def test_persisted_job_type_registry_resolves_expected_executor(
    job_type: str,
    executor_name: str,
) -> None:
    """
    测试说明：
    验证 PRD 4.4.3 与 merge-plan 中允许进入持久化 jobs 的 job_type 都能解析到
    对应 worker runtime 函数；失败通常表示 registry 映射缺项或误指向。
    """
    from keeya_worker.runtime.registry import get_runtime_executor

    executor = get_runtime_executor(job_type)

    assert executor.__name__ == executor_name


def test_reconciliation_reuses_classification_runtime_executor() -> None:
    """
    测试说明：
    reconciliation 当前复用分类任务底座，registry 必须保持同一个 runtime 函数，
    避免未来误建未规划的对账 executor。
    """
    from keeya_worker.runtime.registry import get_runtime_executor

    classification_executor = get_runtime_executor("classification")
    reconciliation_executor = get_runtime_executor("reconciliation")

    assert reconciliation_executor is classification_executor


@pytest.mark.parametrize(
    "unsupported_job_type",
    [
        "payment_execution",
        "unknown_type",
        "task_deadline_scheduler",
        "approval_mail_retry_scheduler",
    ],
)
def test_persisted_registry_fails_closed_for_reserved_unknown_and_periodic_names(
    unsupported_job_type: str,
) -> None:
    """
    测试说明：
    payment_execution 是保留类型，unknown job_type 和周期 scheduler 名称都不能被当作
    persisted job executor 执行，必须在 registry lookup 阶段 fail closed。
    """
    from keeya_worker.runtime.registry import get_runtime_executor

    with pytest.raises(KeyError, match=unsupported_job_type):
        get_runtime_executor(unsupported_job_type)


def test_registry_validation_rejects_unknown_persisted_job_type() -> None:
    """
    测试说明：
    startup/registry validation 需要在队列配置或启动配置出现未知 job_type 时提前失败，
    不能等到运行期误执行或静默跳过。
    """
    from keeya_worker.runtime.registry import validate_persisted_job_types

    with pytest.raises(ValueError, match="unsupported persisted job_type"):
        validate_persisted_job_types(["invoice_ocr", "payment_execution"])


def test_registry_validation_accepts_all_supported_persisted_job_types() -> None:
    """
    测试说明：
    验证当前允许执行的 persisted job_type 全量集合能通过启动期校验；该断言守护
    registry 元数据与实际 lazy import 分支保持一致。
    """
    from keeya_worker.runtime.registry import validate_persisted_job_types

    validate_persisted_job_types(EXPECTED_EXECUTORS)


def test_job_executor_dispatches_by_persisted_job_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    测试说明：
    job_executor 是 runtime lookup 的唯一薄封装，测试通过 monkeypatch registry lookup
    验证它将 persisted job_type 与 job_id 原样传给具体 executor，不承担业务逻辑。
    """
    from keeya_worker.runtime import job_executor

    calls: list[tuple[str, str | None]] = []

    def fake_get_runtime_executor(job_type: str):
        def fake_executor(job_id: str | None = None) -> str:
            calls.append((job_type, job_id))
            return f"processed:{job_type}:{job_id}"

        return fake_executor

    monkeypatch.setattr(job_executor, "get_runtime_executor", fake_get_runtime_executor)

    result = job_executor.process_queued_persisted_job(
        "invoice_ocr",
        job_id="job_123",
    )

    assert result == "processed:invoice_ocr:job_123"
    assert calls == [("invoice_ocr", "job_123")]


def test_job_executor_fails_closed_for_unknown_job_type() -> None:
    """
    测试说明：
    runtime dispatcher 对未知 persisted job_type 不做 fallback、不吞错，必须复用 registry
    fail closed 行为向上层调度器暴露错误。
    """
    from keeya_worker.runtime.job_executor import process_queued_persisted_job

    with pytest.raises(KeyError, match="unknown_type"):
        process_queued_persisted_job("unknown_type", job_id="job_123")
