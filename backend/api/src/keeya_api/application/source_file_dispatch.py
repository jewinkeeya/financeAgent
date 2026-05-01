from __future__ import annotations

import base64
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from sqlalchemy import select

from keeya_api.application.bank_statement import (
    BankStatementParseRequestContract,
    submit_bank_statement_parse,
)
from keeya_api.application.ingestion_chat_finalizer import finalize_ingestion_chat
from keeya_api.application.ocr import submit_invoice_ocr
from keeya_api.application.source_file import download_source_file
from keeya_api.infra.database import get_engine
from keeya_api.infra.ingestion_pipeline_telemetry import record_dispatch_event
from keeya_api.infra.source_file_store import load_source_file_for_company, resolve_storage_path
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import OcrParseInvoiceRequestContract
from keeya_domain import AppRole, Channel, SourceChannel, TaskState
from keeya_skills.ingestion.bank_statement_pdf_text_extractor import (
    extract_bank_statement_pdf_text,
    fail_closed_pdf_snapshot_text,
)
from migrations.schema import jobs

from .source_file_dispatch_models import DispatchDecision, DispatchResult

logger = logging.getLogger(__name__)

INVOICE_OCR_JOB_TYPE = "invoice_ocr"
BANK_STATEMENT_JOB_TYPE = "bank_statement_parse"
NEEDS_CLARIFICATION = "needs_clarification"
AUTO_DISPATCH_DISABLED = "auto_dispatch_disabled"
DISPATCH_FAILED = "dispatch_failed"
BANK_STATEMENT_FORBIDDEN = "bank_statement_forbidden"
_FINALIZABLE_DISPATCH_FAILURE_REASON_CODES = frozenset(
    {
        DISPATCH_FAILED,
        "terminal_job_reparse_forbidden",
    }
)

_TEXT_STATEMENT_SUFFIXES = frozenset({".csv", ".ofx"})
_EXCEL_STATEMENT_SUFFIXES = frozenset({".xls", ".xlsx"})
_STATEMENT_SUFFIXES = _TEXT_STATEMENT_SUFFIXES | _EXCEL_STATEMENT_SUFFIXES
_TEXT_STATEMENT_MIME_TYPES = frozenset(
    {
        "application/csv",
        "application/ofx",
        "application/x-ofx",
        "text/csv",
        "text/ofx",
    }
)
_EXCEL_STATEMENT_MIME_TYPES = frozenset(
    {
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
)
_EXCEL_STATEMENT_SNAPSHOT_PLACEHOLDER = (
    "EXCEL_WORKBOOK_BYTES_ATTACHED_FOR_BANK_STATEMENT_PARSER_NO_BUSINESS_TEXT"
)
_TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.SUCCEEDED.value,
        TaskState.FAILED.value,
        TaskState.CANCELLED.value,
        TaskState.EXPIRED.value,
    }
)
_PDF_BANK_KEYWORDS = frozenset(
    {
        "bank",
        "statement",
        "releve",
        "relevé",
        "compte",
        "iban",
        "bic",
        "transaction",
        "transactions",
        "solde",
        "debit",
        "débit",
        "credit",
        "crédit",
        "ofx",
    }
)
_PDF_HINT_SAMPLE_BYTES = 4096


class SourceFileDispatchRecord(Protocol):
    # 中文注释：source_file application 返回的是 frozen/read-only 响应对象；
    # dispatch 只读取这些 metadata 做格式和 checksum 派单判断，Protocol 也应建模成
    # 只读属性，避免类型检查误以为 adapter 会回写原始上传事实。
    @property
    def source_file_id(self) -> str: ...

    @property
    def company_id(self) -> str: ...

    @property
    def storage_key(self) -> str: ...

    @property
    def original_filename(self) -> str | None: ...

    @property
    def mime_type(self) -> str: ...

    @property
    def file_size(self) -> int: ...

    @property
    def checksum(self) -> str: ...

    @property
    def source_channel(self) -> str: ...


class _SubmitResponse(Protocol):
    @property
    def job_id(self) -> str: ...

    @property
    def job_type(self) -> str: ...

    @property
    def task_state(self) -> TaskState: ...


def decide_dispatch(
    source_file_record: SourceFileDispatchRecord,
    task_kind_hint: str | None,
) -> DispatchDecision:
    """决定 source_file 上传后应提交哪类解析任务。

    中文注释：决策层只使用上传入口已经确认的 metadata 和受控小样本 hint。
    这里不会调用 LLM，也不会改变 source_file intake 的格式白名单；
    QIF/TSV/TXT/text/plain 不属于 PRD08 银行流水主链成功入口。
    """

    normalized_hint = (task_kind_hint or "").strip().casefold()
    mime_type = _normalized_mime_type(source_file_record.mime_type)
    suffix = Path(source_file_record.storage_key).suffix.casefold()
    is_excel_statement_file = (
        suffix in _EXCEL_STATEMENT_SUFFIXES or mime_type in _EXCEL_STATEMENT_MIME_TYPES
    )
    if normalized_hint == "voucher":
        return DispatchDecision(dispatch_kind=INVOICE_OCR_JOB_TYPE, job_type=INVOICE_OCR_JOB_TYPE)
    if normalized_hint == "bank_statement":
        return DispatchDecision(
            dispatch_kind=BANK_STATEMENT_JOB_TYPE,
            job_type=BANK_STATEMENT_JOB_TYPE,
        )
    if is_excel_statement_file:
        # 中文注释：Excel 同时可能是流水或结构化凭证。银行流水入口必须带
        # bank_statement hint；其余 voucher/无 hint/未知 hint 均进入 invoice_ocr，
        # 由 service 的 deterministic parser 收口，且不调用视觉 provider。
        return DispatchDecision(dispatch_kind=INVOICE_OCR_JOB_TYPE, job_type=INVOICE_OCR_JOB_TYPE)
    if normalized_hint:
        return _needs_clarification()

    if _is_rejected_bank_statement_text_wrapper(suffix=suffix, mime_type=mime_type):
        # 中文注释：PRD08 的银行流水入口只接受 CSV/OFX/Excel/电子 PDF。
        # 即使上传端把 `.txt` 包装标成 `text/csv`，这里也必须先按文件形态拒绝，
        # 避免任意文本包装绕过白名单进入 parser/checker 后生成候选交易。
        return _needs_clarification()
    if (
        suffix in _TEXT_STATEMENT_SUFFIXES
        or mime_type in _TEXT_STATEMENT_MIME_TYPES
    ):
        return DispatchDecision(
            dispatch_kind=BANK_STATEMENT_JOB_TYPE,
            job_type=BANK_STATEMENT_JOB_TYPE,
        )
    if mime_type.startswith("image/"):
        return DispatchDecision(dispatch_kind=INVOICE_OCR_JOB_TYPE, job_type=INVOICE_OCR_JOB_TYPE)
    if mime_type == "application/pdf" or suffix == ".pdf":
        if _has_pdf_bank_keyword_hint(source_file_record):
            return DispatchDecision(
                dispatch_kind=BANK_STATEMENT_JOB_TYPE,
                job_type=BANK_STATEMENT_JOB_TYPE,
            )
        return DispatchDecision(dispatch_kind=INVOICE_OCR_JOB_TYPE, job_type=INVOICE_OCR_JOB_TYPE)
    return _needs_clarification()


def dispatch(
    decision: DispatchDecision,
    auth_context: AuthContext,
    source_file_id: str,
) -> DispatchResult:
    """按派单决策调用既有任务 submit 入口。

    中文注释：这里先做“同 source_file active job”的只读复用，避免重复点击/重复
    checksum 上传导致同一文件重复提交。checksum 级幂等、terminal job 冲突和任务状态
    仍交给既有 submit API，不能在这个 upload adapter 中重新实现状态机。
    """

    try:
        result = _dispatch_without_telemetry(
            decision,
            auth_context=auth_context,
            source_file_id=source_file_id,
        )
    except Exception as exc:
        # 中文注释：派单失败 telemetry 只记录受控 ID 和原因码，随后继续抛出异常，
        # 让 router 沿用既有 `auto_dispatch_skipped=dispatch_failed` 降级响应。
        record_dispatch_event(
            auth_context.company_id,
            source_file_id,
            DISPATCH_FAILED,
            reason_code=DISPATCH_FAILED,
        )
        _finalize_job_aware_dispatch_failure(
            decision=decision,
            source_file_id=source_file_id,
            exc=exc,
        )
        raise

    if result.skipped_reason_code is not None:
        record_dispatch_event(
            auth_context.company_id,
            source_file_id,
            result.skipped_reason_code,
            reason_code=result.skipped_reason_code,
        )
        return result

    assert result.job_id is not None
    record_dispatch_event(
        auth_context.company_id,
        source_file_id,
        result.job_type or decision.dispatch_kind,
        job_id=result.job_id,
    )
    return result


def _dispatch_without_telemetry(
    decision: DispatchDecision,
    *,
    auth_context: AuthContext,
    source_file_id: str,
) -> DispatchResult:
    if decision.dispatch_kind == NEEDS_CLARIFICATION or decision.job_type is None:
        return DispatchResult(skipped_reason_code=decision.reason_code or NEEDS_CLARIFICATION)

    if decision.dispatch_kind == BANK_STATEMENT_JOB_TYPE and not _can_dispatch_bank_statement(
        auth_context
    ):
        # 中文注释：银行流水权限在 dispatch 边界先收口，确保 employee /
        # department_head 上传 CSV、OFX 或银行 PDF 时只保存 source_file，不创建流水任务，
        # 也不会继续回退到凭证 OCR。
        return DispatchResult(skipped_reason_code=BANK_STATEMENT_FORBIDDEN)

    existing_job = _load_active_job_for_source_file(
        company_id=auth_context.company_id,
        source_file_id=source_file_id,
        job_type=decision.job_type,
    )
    if existing_job is not None:
        return existing_job

    if decision.dispatch_kind == INVOICE_OCR_JOB_TYPE:
        invoice_response = submit_invoice_ocr(
            OcrParseInvoiceRequestContract(
                source_file_id=source_file_id,
                source_channel=SourceChannel(auth_context.channel.value),
                actor_id=auth_context.actor_id,
                role=auth_context.role.value,
                channel=auth_context.channel,
                company_id=auth_context.company_id,
            ),
            auth_context=auth_context,
        )
        return _result_from_submit_response(invoice_response)

    if decision.dispatch_kind == BANK_STATEMENT_JOB_TYPE:
        bank_statement_response = submit_bank_statement_parse(
            _build_bank_statement_request(source_file_id=source_file_id, auth_context=auth_context),
            auth_context=auth_context,
        )
        return _result_from_submit_response(bank_statement_response)

    return DispatchResult(skipped_reason_code=NEEDS_CLARIFICATION)


def _can_dispatch_bank_statement(auth_context: AuthContext) -> bool:
    return auth_context.role in {AppRole.FINANCE, AppRole.OWNER}


def _finalize_job_aware_dispatch_failure(
    *,
    decision: DispatchDecision,
    source_file_id: str,
    exc: Exception,
) -> None:
    detail = getattr(exc, "detail", None)
    if not isinstance(detail, Mapping):
        return
    raw_job_id = detail.get("job_id")
    if not isinstance(raw_job_id, str) or not raw_job_id.strip():
        return
    reason_code = detail.get("reason_code")
    normalized_reason_code = (
        reason_code.strip()
        if isinstance(reason_code, str) and reason_code.strip()
        else DISPATCH_FAILED
    )
    if normalized_reason_code not in _FINALIZABLE_DISPATCH_FAILURE_REASON_CODES:
        return
    # 中文注释：dispatch 阶段只处理已经能定位到既有 job 的终态失败，例如同一
    # checksum 命中 terminal job reparse forbidden。没有 job_id 的普通派单异常仍
    # 只走 telemetry/router 降级，避免在 upload adapter 中补造任务状态或聊天线程。
    try:
        finalize_ingestion_chat(
            job_id=raw_job_id,
            job_type=decision.job_type or decision.dispatch_kind,
            source_file_id=source_file_id,
            terminal_state=DISPATCH_FAILED,
            checker_payload={
                "verification_status": "FAIL",
                "reason_codes": [normalized_reason_code],
                "checker_message": str(exc),
            },
            latest_message=str(exc),
        )
    except Exception:
        logger.warning(
            "source file dispatch chat finalizer hook failed",
            extra={"job_id": raw_job_id, "source_file_id": source_file_id},
            exc_info=True,
        )


def _load_active_job_for_source_file(
    *,
    company_id: str,
    source_file_id: str,
    job_type: str,
) -> DispatchResult | None:
    engine = get_engine()
    with engine.begin() as connection:
        row = (
            connection.execute(
                select(jobs.c.id, jobs.c.job_type, jobs.c.task_state)
                .where(
                    jobs.c.company_id == company_id,
                    jobs.c.business_ref_id == source_file_id,
                    jobs.c.job_type == job_type,
                    jobs.c.task_state.not_in(_TERMINAL_TASK_STATES),
                )
                .order_by(jobs.c.created_at.asc(), jobs.c.id.asc())
            )
            .mappings()
            .first()
        )
    if row is None:
        return None
    return DispatchResult(
        job_id=str(row["id"]),
        job_type=str(row["job_type"]),
        task_state=str(row["task_state"]),
    )


def _build_bank_statement_request(
    *,
    source_file_id: str,
    auth_context: AuthContext,
) -> BankStatementParseRequestContract:
    snapshot = _derive_bank_statement_snapshot(
        source_file_id=source_file_id,
        auth_context=auth_context,
    )
    return BankStatementParseRequestContract(
        source_file_id=source_file_id,
        bank_account_id=None,
        source_channel=SourceChannel(auth_context.channel.value),
        actor_id=auth_context.actor_id,
        role=auth_context.role.value,
        channel=Channel(auth_context.channel.value),
        file_text=snapshot.file_text,
        file_name=snapshot.file_name,
        mime_type=snapshot.mime_type,
        file_bytes_base64=snapshot.file_bytes_base64,
        company_id=auth_context.company_id,
    )


class _BankStatementSnapshot(Protocol):
    file_text: str
    file_name: str
    mime_type: str
    file_bytes_base64: str | None


class _Snapshot:
    def __init__(
        self,
        *,
        file_text: str,
        file_name: str,
        mime_type: str,
        file_bytes_base64: str | None = None,
    ) -> None:
        self.file_text = file_text
        self.file_name = file_name
        self.mime_type = mime_type
        self.file_bytes_base64 = file_bytes_base64


def _derive_bank_statement_snapshot(
    *,
    source_file_id: str,
    auth_context: AuthContext,
) -> _BankStatementSnapshot:
    source_file = download_source_file(source_file_id=source_file_id, auth_context=auth_context)
    mime_type = source_file.mime_type
    file_name = _source_file_storage_leaf_name(
        source_file_id=source_file_id,
        auth_context=auth_context,
        fallback=source_file.file_name,
    )
    normalized_mime = _normalized_mime_type(mime_type)
    suffix = Path(file_name).suffix.casefold()

    # 中文注释：银行流水 submit 现有契约需要 snapshot。文本类流水只接受
    # CSV/OFX 白名单并做 UTF-8 解码；Excel 只透传原始 bytes 和受控占位文本，
    # 不在 dispatch 层解析 workbook 或合成交易行；PDF 只从已持久化原始字节
    # 提取 text layer，扫描/损坏/依赖缺失时写入受控标记并保留原始 PDF bytes。
    if _is_rejected_bank_statement_text_wrapper(suffix=suffix, mime_type=normalized_mime):
        raise ValueError("source file format is not supported for bank statement dispatch")
    if normalized_mime in _TEXT_STATEMENT_MIME_TYPES or suffix in _TEXT_STATEMENT_SUFFIXES:
        return _Snapshot(
            file_text=_decode_text_statement(source_file.content),
            file_name=file_name,
            mime_type=mime_type,
        )
    if normalized_mime in _EXCEL_STATEMENT_MIME_TYPES or suffix in _EXCEL_STATEMENT_SUFFIXES:
        return _Snapshot(
            file_text=_EXCEL_STATEMENT_SNAPSHOT_PLACEHOLDER,
            file_name=file_name,
            mime_type=mime_type,
            file_bytes_base64=base64.b64encode(source_file.content).decode("ascii"),
        )
    if normalized_mime == "application/pdf" or suffix == ".pdf":
        return _Snapshot(
            file_text=_extract_pdf_statement_text(source_file.content),
            file_name=file_name,
            mime_type=mime_type,
            file_bytes_base64=base64.b64encode(source_file.content).decode("ascii"),
        )
    raise ValueError("source file format is not supported for bank statement dispatch")


def _decode_text_statement(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("source file text cannot be decoded as UTF-8") from exc


def _extract_pdf_statement_text(content: bytes) -> str:
    extraction = extract_bank_statement_pdf_text(content)
    if extraction is not None and extraction.text is not None:
        return extraction.text
    return fail_closed_pdf_snapshot_text()


def _source_file_storage_leaf_name(
    *,
    source_file_id: str,
    auth_context: AuthContext,
    fallback: str,
) -> str:
    record = load_source_file_for_company(
        company_id=auth_context.company_id,
        source_file_id=source_file_id,
    )
    if record is None:
        return fallback
    # 中文注释：`download_source_file()` 为兼容旧契约会按 MIME 合成文件名，
    # 这会把 `storage_key` 中真实的 `.txt`/`.tsv` 包装伪装成 `.csv`。
    # 自动派单已按 storage_key 判定格式；submit snapshot 也必须使用同一事实源。
    return Path(record.storage_key).name or fallback


def _result_from_submit_response(response: _SubmitResponse) -> DispatchResult:
    task_state = response.task_state
    task_state_value = getattr(task_state, "value", task_state)
    return DispatchResult(
        job_id=str(response.job_id),
        job_type=str(response.job_type),
        task_state=str(task_state_value),
    )


def _has_pdf_bank_keyword_hint(source_file_record: SourceFileDispatchRecord) -> bool:
    original_filename = getattr(source_file_record, "original_filename", None)
    hint_text = (
        f"{source_file_record.storage_key}\n"
        f"{original_filename or ''}\n"
        f"{_read_storage_sample(source_file_record.storage_key)}"
    )
    normalized = hint_text.casefold()
    return any(keyword.casefold() in normalized for keyword in _PDF_BANK_KEYWORDS)


def _read_storage_sample(storage_key: str) -> str:
    try:
        path = resolve_storage_path(storage_key)
        with path.open("rb") as handle:
            return handle.read(_PDF_HINT_SAMPLE_BYTES).decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _normalized_mime_type(mime_type: str | None) -> str:
    return (mime_type or "").split(";", 1)[0].strip().casefold()


def _is_rejected_bank_statement_text_wrapper(*, suffix: str, mime_type: str) -> bool:
    return suffix in {".qif", ".tsv", ".txt"} or mime_type in {
        "application/qif",
        "application/x-qif",
        "text/qif",
        "text/plain",
        "text/tab-separated-values",
    }


def _needs_clarification() -> DispatchDecision:
    return DispatchDecision(
        dispatch_kind=NEEDS_CLARIFICATION,
        job_type=None,
        reason_code=NEEDS_CLARIFICATION,
    )


__all__ = [
    "AUTO_DISPATCH_DISABLED",
    "BANK_STATEMENT_JOB_TYPE",
    "BANK_STATEMENT_FORBIDDEN",
    "DISPATCH_FAILED",
    "INVOICE_OCR_JOB_TYPE",
    "NEEDS_CLARIFICATION",
    "decide_dispatch",
    "dispatch",
]
