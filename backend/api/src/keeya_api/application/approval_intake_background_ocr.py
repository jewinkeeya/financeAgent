"""审批入口后台 OCR 推进 helper。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from threading import Thread

from keeya_api.application import chat_attachment_context as _attachment_context
from keeya_api.infra.ingestion_pipeline_telemetry import record_chat_link_event as _cl
from keeya_contracts.auth import AuthContext

logger = logging.getLogger(__name__)


def schedule_approval_intake_auto_dispatched_jobs(
    auth_context: AuthContext,
    *,
    fallback_source_file_id: str | None,
    fallback_job: dict[str, str] | None,
    request_source_file_ids: Sequence[str],
    process_auto_dispatched_ocr_job_once: Callable[
        [AuthContext, dict[str, str]],
        object | None,
    ],
) -> None:
    """审批卡先返回后，后台继续推进本轮 invoice OCR job。"""

    source_file_ids = _dedupe_strings(
        [*request_source_file_ids, *_optional_singleton(fallback_source_file_id)]
    )
    if not source_file_ids:
        return

    active_jobs = _attachment_context.load_active_auto_dispatched_jobs(
        company_id=auth_context.company_id,
        source_file_ids=source_file_ids,
    )
    if not active_jobs and fallback_source_file_id is not None and fallback_job is not None:
        active_jobs = [(fallback_source_file_id, fallback_job)]

    invoice_jobs = _dedupe_invoice_ocr_jobs(active_jobs)
    if not invoice_jobs:
        return
    _start_approval_intake_background_ocr_processing(
        auth_context,
        invoice_jobs,
        process_auto_dispatched_ocr_job_once=process_auto_dispatched_ocr_job_once,
    )


def _start_approval_intake_background_ocr_processing(
    auth_context: AuthContext,
    jobs: list[tuple[str, dict[str, str]]],
    *,
    process_auto_dispatched_ocr_job_once: Callable[[AuthContext, dict[str, str]], object | None],
) -> None:
    # AI 编辑注释：本地 demo 没有常驻 worker 时，审批卡如果只返回 processing，
    # queued OCR job 就不会自然推进。这里用 daemon thread 复用正式 worker runtime，
    # 不把结果写入聊天响应，也不触碰银行流水链路；前端仍通过 canonical detail 轮询取数。
    thread = Thread(
        target=_process_approval_intake_background_ocr_jobs,
        args=(
            auth_context,
            tuple((source_file_id, dict(job)) for source_file_id, job in jobs),
            process_auto_dispatched_ocr_job_once,
        ),
        daemon=True,
        name="approval-intake-invoice-ocr",
    )
    thread.start()


def _process_approval_intake_background_ocr_jobs(
    auth_context: AuthContext,
    jobs: Sequence[tuple[str, dict[str, str]]],
    process_auto_dispatched_ocr_job_once: Callable[[AuthContext, dict[str, str]], object | None],
) -> None:
    for source_file_id, job in jobs:
        job_id = job.get("job_id")
        job_type = job.get("job_type")
        if not job_id or job_type != "invoice_ocr":
            continue
        _cl(auth_context.company_id, auth_context.session_id.raw, source_file_id, job_id, job_type)
        try:
            process_auto_dispatched_ocr_job_once(auth_context, job)
        except Exception:
            logger.exception(
                "approval intake background invoice OCR processing failed job_id=%s",
                job_id,
            )


def _dedupe_invoice_ocr_jobs(
    active_jobs: Sequence[tuple[str, dict[str, str]]],
) -> list[tuple[str, dict[str, str]]]:
    seen_job_ids: set[str] = set()
    result: list[tuple[str, dict[str, str]]] = []
    for source_file_id, job in active_jobs:
        if job.get("job_type") != "invoice_ocr":
            continue
        job_id = job.get("job_id")
        if not job_id or job_id in seen_job_ids:
            continue
        seen_job_ids.add(job_id)
        result.append((source_file_id, job))
    return result


def _optional_singleton(value: str | None) -> list[str]:
    if value is None or not value.strip():
        return []
    return [value.strip()]


def _dedupe_strings(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result
