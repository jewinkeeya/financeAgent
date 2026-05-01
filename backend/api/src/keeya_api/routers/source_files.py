from __future__ import annotations

import logging
from dataclasses import asdict
from time import perf_counter
from typing import Literal, TypedDict
from urllib.parse import quote, unquote

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict

from keeya_api.application import source_file_dispatch
from keeya_api.application.approval_intake_routing import (
    AMBIGUOUS_PAYMENT_ROUTE,
    EXPENSE_CLAIM_ROUTE,
    SERVICE_PURCHASE_ROUTE,
)
from keeya_api.application.source_file import (
    SourceFileApplicationError,
    accept_source_file_upload,
    download_source_file,
    get_source_file_metadata,
)
from keeya_api.auth.dependencies import AUTH_CONTEXT_DEPENDENCY
from keeya_api.infra.ingestion_pipeline_telemetry import (
    record_manual_intervention_required,
    record_upload_no_business_result,
    record_upload_received,
    record_upload_route_decided,
)
from keeya_contracts.auth import AuthContext
from keeya_domain import RequestSource

router = APIRouter(prefix="/source-files", tags=["source-files"])
logger = logging.getLogger(__name__)


class AutoDispatchedJobModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    job_type: str
    task_state: str


class AutoDispatchSkippedModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_code: str
    recoverable: bool | None = None
    required_action_type: str | None = None
    blocker_surface: str | None = None
    recommended_action: str | None = None
    message: str | None = None
    details: dict[str, object] | None = None


class SourceFileResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_file_id: str
    company_id: str
    source_channel: str
    mime_type: str
    file_size: int
    checksum: str
    storage_key: str
    original_filename: str | None = None
    download_url: str
    idempotent_reused: bool
    created_at: str
    auto_dispatched_job: AutoDispatchedJobModel | None = None
    auto_dispatch_skipped: AutoDispatchSkippedModel | None = None


class _UploadOutcome(TypedDict):
    # 中文注释：上传链路 outcome 只给 router 内部 telemetry 编排使用；
    # 这里把 reason/action/manual 标成显式字段，避免 `dict[str, object]` 宽类型
    # 继续把 mypy 约束稀释掉。
    primary_reason_code: str
    next_action: str
    manual_intervention: bool
    blocking_item: str


@router.post(
    "",
    response_model=SourceFileResponseModel,
    response_model_exclude_none=True,
    status_code=201,
)
async def upload_source_file(
    request: Request,
    response: Response,
    source_channel: str | None = Query(None),
    actor_id: str | None = Query(None),
    role: str | None = Query(None),
    channel: str | None = Query(None),
    company_id: str | None = Query(None),
    task_kind: str | None = Query(None),
    auto_dispatch: bool = Query(True),
    source_filename: str | None = Header(None, alias="X-Keeya-Source-Filename"),
    declared_checksum: str | None = Header(None, alias="X-Keeya-Content-Sha256"),
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> SourceFileResponseModel:
    # 该入口只受理原始 source_file 留存事实。这里使用 raw request stream，
    # 不声明 File/Form/UploadFile，确保应用启动和测试不隐式依赖 python-multipart。
    upload_started_at = perf_counter()
    try:
        result = await accept_source_file_upload(
            chunks=request.stream(),
            source_channel=source_channel,
            actor_id=actor_id,
            role=role,
            channel=channel,
            company_id=company_id,
            content_type=request.headers.get("content-type"),
            filename=_decode_source_filename_header(source_filename),
            declared_checksum=declared_checksum,
            auth_context=auth_context,
        )
    except SourceFileApplicationError as exc:
        raise _http_error(exc) from exc
    upload_latency_ms = int((perf_counter() - upload_started_at) * 1000)
    record_upload_received(
        auth_context.company_id,
        auth_context.actor_id,
        result.source_file_id,
        result.mime_type,
        result.file_size,
        upload_latency_ms,
        auth_context.channel.value,
        dedup_hit=result.idempotent_reused,
    )
    response.status_code = 200 if result.idempotent_reused else 201
    payload = asdict(result)
    if not auto_dispatch:
        payload["auto_dispatch_skipped"] = AutoDispatchSkippedModel(
            reason_code=source_file_dispatch.AUTO_DISPATCH_DISABLED
        )
        return SourceFileResponseModel(**payload)

    decision = source_file_dispatch.decide_dispatch(result, task_kind)
    route_context = _upload_route_context(
        source_file=result,
        dispatch_kind=decision.dispatch_kind,
        surface=_upload_surface(auth_context=auth_context, source_channel=result.source_channel),
        reason_code=decision.reason_code,
    )
    if route_context is not None:
        # 中文注释：`route_decided` 只记录上传入口已经明确拿到的分流结论。
        # 这里不等待 downstream job，也不从 OCR/worker 结果回填，避免把上传受理和业务真相混写。
        record_upload_route_decided(
            auth_context.company_id,
            auth_context.actor_id,
            result.source_file_id,
            upload_latency_ms,
            surface=route_context["surface"],
            source_file_kind=route_context["source_file_kind"],
            intake_route=route_context["intake_route"],
        )
    try:
        dispatch_result = source_file_dispatch.dispatch(
            decision,
            auth_context=auth_context,
            source_file_id=result.source_file_id,
        )
    except Exception as exc:
        # 自动派单发生在 source_file 上传事务之外。失败不能回滚原始文件
        # 留存事实，也不能把原始文件内容写入日志；只记录可排查的 source_file id
        # 和异常类型，让前端可以根据 reason_code 走手动重试。
        logger.warning(
            "source_file_auto_dispatch_failed source_file_id=%s error_type=%s",
            result.source_file_id,
            type(exc).__name__,
            exc_info=True,
        )
        _record_upload_outcome_events(
            auth_context=auth_context,
            source_file_id=result.source_file_id,
            upload_latency_ms=upload_latency_ms,
            idempotent_reused=result.idempotent_reused,
            skipped_reason_code=source_file_dispatch.DISPATCH_FAILED,
            route_context=route_context,
            dispatch_failed=True,
        )
        payload["auto_dispatch_skipped"] = AutoDispatchSkippedModel(
            reason_code=source_file_dispatch.DISPATCH_FAILED,
            recoverable=True,
            blocker_surface="dispatch",
            recommended_action="retry_after_fix",
            message="auto dispatch failed after source file upload",
        )
        return SourceFileResponseModel(**payload)

    _record_upload_outcome_events(
        auth_context=auth_context,
        source_file_id=result.source_file_id,
        upload_latency_ms=upload_latency_ms,
        idempotent_reused=result.idempotent_reused,
        skipped_reason_code=dispatch_result.skipped_reason_code,
        route_context=route_context,
        dispatch_failed=False,
    )
    if dispatch_result.skipped_reason_code is not None:
        payload["auto_dispatch_skipped"] = AutoDispatchSkippedModel(
            reason_code=dispatch_result.skipped_reason_code
        )
    else:
        assert dispatch_result.job_id is not None
        assert dispatch_result.job_type is not None
        assert dispatch_result.task_state is not None
        payload["auto_dispatched_job"] = AutoDispatchedJobModel(
            job_id=dispatch_result.job_id,
            job_type=dispatch_result.job_type,
            task_state=dispatch_result.task_state,
        )
    return SourceFileResponseModel(**payload)


@router.get("/{source_file_id}", response_model=SourceFileResponseModel)
def get_source_file(
    source_file_id: str,
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> SourceFileResponseModel:
    try:
        result = get_source_file_metadata(
            source_file_id=source_file_id,
            auth_context=auth_context,
        )
    except SourceFileApplicationError as exc:
        raise _http_error(exc) from exc
    return SourceFileResponseModel(**asdict(result))


@router.get("/{source_file_id}/download")
def download_source_file_content(
    source_file_id: str,
    disposition: Literal["attachment", "inline"] = Query("attachment"),
    auth_context: AuthContext = AUTH_CONTEXT_DEPENDENCY,
) -> Response:
    try:
        result = download_source_file(
            source_file_id=source_file_id,
            auth_context=auth_context,
        )
    except SourceFileApplicationError as exc:
        raise _http_error(exc) from exc
    # 中文注释：同一个受权下载入口同时服务“下载原件”和“页面内预览”两种场景。
    # 默认继续保持 attachment，避免影响既有下载语义；只有显式传入 inline 时，
    # 才允许浏览器把图片/PDF 直接渲染在详情页右侧预览区。
    return Response(
        content=result.content,
        media_type=result.mime_type,
        headers={"Content-Disposition": _content_disposition(disposition, result.file_name)},
    )


def _content_disposition(disposition: str, file_name: str) -> str:
    # 中文注释：原始文件名可能包含中文或欧洲字符。这里同时给 ASCII fallback
    # 和 RFC 5987 filename*，避免 header 编码失败，也避免引号破坏 header 结构。
    ascii_fallback = file_name.encode("ascii", "ignore").decode("ascii").strip()
    if not ascii_fallback:
        ascii_fallback = "source-file"
    escaped_fallback = ascii_fallback.replace("\\", "_").replace('"', '\\"')
    return (
        f'{disposition}; filename="{escaped_fallback}"; '
        f"filename*=UTF-8''{quote(file_name)}"
    )


def _http_error(exc: SourceFileApplicationError) -> HTTPException:
    detail: dict[str, object] = {"message": str(exc), "reason_code": exc.reason_code}
    # 中文注释：storage guard 会附带 blocker_surface / recommended_action 等
    # 结构化字段。这里仅透传应用层已经脱敏的字段，不把文件路径或原始内容暴露给客户端。
    detail.update(exc.details)
    return HTTPException(
        status_code=exc.status_code,
        detail=detail,
    )


def _decode_source_filename_header(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.startswith("UTF-8''"):
        return value
    # 前端为规避 Fetch ByteString 限制，会把中文等非 ASCII 文件名按
    # RFC 5987 风格写入 header。这里仅还原文件名 metadata，不把文件名当业务真相。
    try:
        return unquote(value.removeprefix("UTF-8''"), encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return value


def _upload_surface(*, auth_context: AuthContext, source_channel: str) -> str:
    # 中文注释：PRD15.5 的 `surface` 要求区分“聊天上传”“任务入口”“桌面工作台”“其他 API”。
    # 当前 upload router 不能新增前端参数，因此只能用 request_source + source_channel
    # 还原上传入口；这里明确禁止从聊天正文或未持久化上下文推断 surface。
    if auth_context.request_source is RequestSource.CHAT:
        return "main_chat"
    if auth_context.request_source is RequestSource.BOT_CARD:
        return "task_inbox"
    if source_channel == "team_bot":
        return "main_chat"
    if auth_context.request_source is RequestSource.PAGE_ACTION:
        return "ingestion_panel"
    return "api"


def _upload_route_context(
    *,
    source_file: SourceFileResponseModel | object,
    dispatch_kind: str,
    surface: str,
    reason_code: str | None,
) -> dict[str, str] | None:
    intake_route = _intake_route_for_dispatch_kind(dispatch_kind)
    if intake_route is None:
        return None
    return {
        "surface": surface,
        "source_file_kind": _source_file_kind_for_dispatch(
            source_file=source_file,
            dispatch_kind=dispatch_kind,
            reason_code=reason_code,
        ),
        "intake_route": intake_route,
    }


def _intake_route_for_dispatch_kind(dispatch_kind: str) -> str | None:
    if dispatch_kind == source_file_dispatch.BANK_STATEMENT_JOB_TYPE:
        return "bank_statement_intake"
    if dispatch_kind == source_file_dispatch.INVOICE_OCR_JOB_TYPE:
        return "voucher_intake"
    if dispatch_kind in {
        EXPENSE_CLAIM_ROUTE,
        SERVICE_PURCHASE_ROUTE,
        AMBIGUOUS_PAYMENT_ROUTE,
    }:
        return dispatch_kind
    return None


def _source_file_kind_for_dispatch(
    *,
    source_file: object,
    dispatch_kind: str,
    reason_code: str | None,
) -> str:
    normalized_reason = (reason_code or "").strip().casefold()
    if normalized_reason in {"non_voucher_document", "non_formal_document", "non_voucher"}:
        return "non_voucher"
    if dispatch_kind == source_file_dispatch.BANK_STATEMENT_JOB_TYPE:
        return "bank_statement"
    original_filename = str(getattr(source_file, "original_filename", "") or "").casefold()
    storage_key = str(getattr(source_file, "storage_key", "") or "").casefold()
    if "receipt" in original_filename or "receipt" in storage_key:
        return "receipt"
    return "invoice"


def _record_upload_outcome_events(
    *,
    auth_context: AuthContext,
    source_file_id: str,
    upload_latency_ms: int,
    idempotent_reused: bool,
    skipped_reason_code: str | None,
    route_context: dict[str, str] | None,
    dispatch_failed: bool,
) -> None:
    outcome = _upload_outcome(
        idempotent_reused=idempotent_reused,
        skipped_reason_code=skipped_reason_code,
        dispatch_failed=dispatch_failed,
    )
    if outcome is None:
        return
    # 中文注释：`no_business_result` 只在本次上传请求已经明确“没有形成正式业务结果”时记录；
    # 正常进入 OCR/银行流水任务队列的成功链路不会误报为失败。
    record_upload_no_business_result(
        auth_context.company_id,
        auth_context.actor_id,
        source_file_id,
        upload_latency_ms,
        primary_reason_code=outcome["primary_reason_code"],
        next_action=outcome["next_action"],
    )
    if not outcome["manual_intervention"] or route_context is None:
        return
    # 中文注释：当前任务只补 telemetry，不创建 work_item、不改任务状态机；
    # 因此 manual_intervention 仅记录“为什么需要人工接手”和“下一步动作”。
    record_manual_intervention_required(
        auth_context.company_id,
        auth_context.actor_id,
        source_file_id,
        upload_latency_ms,
        intake_route=route_context["intake_route"],
        blocking_item=outcome["blocking_item"],
        next_action=outcome["next_action"],
    )


def _upload_outcome(
    *,
    idempotent_reused: bool,
    skipped_reason_code: str | None,
    dispatch_failed: bool,
) -> _UploadOutcome | None:
    if idempotent_reused:
        return {
            "primary_reason_code": "DUPLICATE",
            "next_action": "user_confirm",
            "manual_intervention": False,
            "blocking_item": "duplicate_source_file",
        }
    normalized_reason = (skipped_reason_code or "").strip().casefold()
    if not normalized_reason:
        return None
    if normalized_reason in {"ocr_failed", "ocr_fail", "ocr_failure"}:
        return {
            "primary_reason_code": "OCR_FAIL",
            "next_action": "retry_ocr",
            "manual_intervention": False,
            "blocking_item": normalized_reason,
        }
    if normalized_reason in {"provider_quota", "quota_exhausted"}:
        return {
            "primary_reason_code": "PROVIDER_QUOTA",
            "next_action": "retry_ocr",
            "manual_intervention": False,
            "blocking_item": normalized_reason,
        }
    if normalized_reason in {
        "missing_core_field",
        "ocr_core_field_partial_missing",
        "ocr_core_fields_insufficient",
    }:
        return {
            "primary_reason_code": "MISSING_CORE_FIELD",
            "next_action": "manual_review",
            "manual_intervention": True,
            "blocking_item": normalized_reason,
        }
    if normalized_reason in {"duplicate", "duplicate_detected"}:
        return {
            "primary_reason_code": "DUPLICATE",
            "next_action": "user_confirm",
            "manual_intervention": False,
            "blocking_item": normalized_reason,
        }
    if normalized_reason in {"non_voucher_document", "non_formal_document", "non_voucher"}:
        return {
            "primary_reason_code": "NON_VOUCHER",
            "next_action": "discard",
            "manual_intervention": False,
            "blocking_item": normalized_reason,
        }
    if normalized_reason in {
        "needs_clarification",
        "manual_review_required",
        "bank_statement_forbidden",
    }:
        return {
            "primary_reason_code": "UNKNOWN",
            "next_action": "manual_review",
            "manual_intervention": True,
            "blocking_item": normalized_reason,
        }
    if dispatch_failed:
        return {
            "primary_reason_code": "UNKNOWN",
            "next_action": "retry_ocr",
            "manual_intervention": False,
            "blocking_item": normalized_reason,
        }
    return {
        "primary_reason_code": "UNKNOWN",
        "next_action": "manual_review",
        "manual_intervention": False,
        "blocking_item": normalized_reason,
    }
