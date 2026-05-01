from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from time import perf_counter

from keeya_worker.runtime.ocr import process_queued_ocr_job

BATCH_OCR_TIMEOUT_SECONDS = 60


@dataclass(frozen=True, slots=True)
class BatchOcrRuntimeResult:
    processed_count: int
    timed_out: bool


def process_batch_ocr_jobs(
    job_ids: Sequence[str],
    *,
    timeout_seconds: int = BATCH_OCR_TIMEOUT_SECONDS,
) -> BatchOcrRuntimeResult:
    # 批量 runtime 只在调度层串联既有 invoice_ocr worker，并用
    # batch_attachment_process 的 60 秒上限控制本轮编排；它不解析文件、不改 checker，
    # 也不创建新的 OCR 状态机。
    started_at = perf_counter()
    processed_count = 0
    for job_id in job_ids:
        if perf_counter() - started_at >= timeout_seconds:
            return BatchOcrRuntimeResult(processed_count=processed_count, timed_out=True)
        if process_queued_ocr_job(job_id):
            processed_count += 1
    return BatchOcrRuntimeResult(processed_count=processed_count, timed_out=False)
