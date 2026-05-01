from __future__ import annotations

import logging

from keeya_api.application.prompt_dispatch import AutoProcessedOcrTask
from keeya_contracts.auth import AuthContext
from keeya_domain import VerificationStatus

logger = logging.getLogger(__name__)


def process_auto_dispatched_ocr_job_once(
    auth_context: AuthContext,
    job: dict[str, str],
) -> AutoProcessedOcrTask | None:
    # 中文注释：主聊天 demo 的同步推进只复用正式 worker runtime，并且
    # 只回显低敏任务状态；这里不解析文件、不写 confirmed value。
    if job["job_type"] == "bank_statement_parse":
        return process_auto_dispatched_bank_statement_job_once(auth_context, job)
    if job["job_type"] != "invoice_ocr":
        return None
    job_id = job["job_id"]
    try:
        from keeya_worker.runtime.ocr import process_queued_ocr_job

        auto_processed = process_queued_ocr_job(job_id)
    except Exception as exc:
        logger.exception("main chat inline OCR processing failed for job %s", job_id)
        fallback_summary = load_current_ocr_task_summary(auth_context, job_id)
        if fallback_summary is not None:
            return auto_processed_task_from_summary(
                fallback_summary,
                auto_processing_status="failed",
                auto_processed=False,
                error_code=exc.__class__.__name__,
            )
        return fallback_auto_processed_task(job, error_code=exc.__class__.__name__)
    current_summary = load_current_ocr_task_summary(auth_context, job_id)
    if current_summary is None:
        return fallback_auto_processed_task(job, error_code="summary_unavailable")
    return auto_processed_task_from_summary(
        current_summary,
        auto_processing_status="processed" if auto_processed else "not_queued",
        auto_processed=auto_processed,
        error_code=None,
    )


def process_auto_dispatched_bank_statement_job_once(
    auth_context: AuthContext,
    job: dict[str, str],
) -> AutoProcessedOcrTask:
    # 中文注释：银行流水同步推进同样只复用正式 worker runtime 和 task
    # store；chat 层不读取流水明细，不把状态回显提升为业务可信结论。
    job_id = job["job_id"]
    try:
        from keeya_worker.runtime.bank_statement import process_queued_bank_statement_job

        auto_processed = process_queued_bank_statement_job(job_id)
    except Exception as exc:
        logger.exception("main chat inline bank statement processing failed for job %s", job_id)
        fallback_summary = load_current_bank_statement_task_summary(auth_context, job_id)
        if fallback_summary is not None:
            return auto_processed_task_from_summary(
                fallback_summary,
                auto_processing_status="failed",
                auto_processed=False,
                error_code=exc.__class__.__name__,
            )
        return fallback_auto_processed_task(job, error_code=exc.__class__.__name__)
    current_summary = load_current_bank_statement_task_summary(auth_context, job_id)
    if current_summary is None:
        return fallback_auto_processed_task(job, error_code="summary_unavailable")
    return auto_processed_task_from_summary(
        current_summary,
        auto_processing_status="processed" if auto_processed else "not_queued",
        auto_processed=auto_processed,
        error_code=None,
    )


def load_current_ocr_task_summary(auth_context: AuthContext, job_id: str) -> object | None:
    try:
        from keeya_api.application.ocr import get_ocr_task

        return get_ocr_task(auth_context=auth_context, job_id=job_id)
    except Exception:
        logger.exception("main chat failed to load OCR task summary for job %s", job_id)
        return None


def load_current_bank_statement_task_summary(
    auth_context: AuthContext,
    job_id: str,
) -> object | None:
    try:
        from keeya_api.application.bank_statement import get_bank_statement_task

        return get_bank_statement_task(auth_context=auth_context, job_id=job_id)
    except Exception:
        logger.exception("main chat failed to load bank statement task summary for job %s", job_id)
        return None


def auto_processed_task_from_summary(
    summary: object,
    *,
    auto_processing_status: str,
    auto_processed: bool,
    error_code: str | None,
) -> AutoProcessedOcrTask:
    # 中文注释：只投影正式 task summary 的低敏状态字段，聊天层不得读取 OCR
    # 字段值或银行流水明细，也不得把这些状态当作业务可信结论。
    return AutoProcessedOcrTask(
        auto_processing_status=auto_processing_status,
        auto_processed=auto_processed,
        task_state=_enum_value(getattr(summary, "task_state", None)) or "unknown",
        verification_status=(
            _enum_value(getattr(summary, "verification_status", None))
            or VerificationStatus.PENDING.value
        ),
        required_action_type=_enum_value(getattr(summary, "required_action_type", None)),
        business_ref_type=_string_value(getattr(summary, "business_ref_type", None)),
        business_ref_id=_string_value(getattr(summary, "business_ref_id", None)),
        current_job_item_id=_string_value(getattr(summary, "current_job_item_id", None)),
        action_token=_string_value(getattr(summary, "action_token", None)),
        action_expires_at=_string_value(getattr(summary, "action_expires_at", None)),
        object_version=_string_value(getattr(summary, "object_version", None)),
        required_actor_role=_string_value(getattr(summary, "required_actor_role", None)),
        error_code=error_code,
    )


def fallback_auto_processed_task(
    job: dict[str, str],
    *,
    error_code: str,
) -> AutoProcessedOcrTask:
    return AutoProcessedOcrTask(
        auto_processing_status=(
            "summary_unavailable" if error_code == "summary_unavailable" else "failed"
        ),
        auto_processed=False,
        task_state=job["task_state"],
        verification_status=VerificationStatus.PENDING.value,
        required_action_type=None,
        business_ref_type="source_file",
        business_ref_id=None,
        current_job_item_id=None,
        action_token=None,
        action_expires_at=None,
        object_version=None,
        required_actor_role=None,
        error_code=error_code,
    )


def _enum_value(value: object) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _string_value(value: object) -> str | None:
    if value is None:
        return None
    return str(value)
