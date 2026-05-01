from __future__ import annotations

from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from keeya_api.application.export_prepare import (
    ExportPrepareError,
    download_prepared_export,
    prepare_report_export,
    prepare_report_export_now,
)
from keeya_api.auth import auth_guard
from keeya_api.infra.telemetry import record_download_event
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportExportFileContract
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/reports", tags=["export_prepare"])

REPORT_EXPORT_AUTH = Depends(
    auth_guard(
        required_actions=("report.export",),
        allowed_llm_scopes=(
            LlmViewScope.AUTHORIZED_DETAIL,
            LlmViewScope.SUMMARY_ONLY,
        ),
        allowed_masking_policies=(
            MaskingPolicy.NONE,
            MaskingPolicy.PARTIAL_MASK,
        ),
        share_mode="deny",
    )
)


class ExportPrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 这里必须是 str，不能用 Literal。unsupported format 要进入
    # application service 后写 audit/telemetry，再由业务层返回稳定 422。
    export_format: str


class ExportPrepareResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str | None
    task_state: str
    verification_status: str
    artifact_id: str
    export_file: ReportExportFileContract | None
    idempotent_reused: bool
    retry_attempted: bool


@router.post("/{artifact_id}/export/prepare", response_model=ExportPrepareResponse)
def prepare_reporting_export(
    artifact_id: str,
    request: ExportPrepareRequest,
    auth_context: AuthContext = REPORT_EXPORT_AUTH,
) -> ExportPrepareResponse:
    try:
        result = prepare_report_export(
            auth_context=auth_context,
            artifact_id=artifact_id,
            export_format=request.export_format,
        )
    except ExportPrepareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return ExportPrepareResponse(
        job_id=result.job_id,
        task_state=result.task_state,
        verification_status=result.verification_status,
        artifact_id=result.artifact_id,
        export_file=result.export_file,
        idempotent_reused=result.idempotent_reused,
        retry_attempted=result.retry_attempted,
    )


@router.post("/{artifact_id}/export/prepare-now", response_model=ExportPrepareResponse)
def prepare_reporting_export_now(
    artifact_id: str,
    request: ExportPrepareRequest,
    auth_context: AuthContext = REPORT_EXPORT_AUTH,
) -> ExportPrepareResponse:
    """同步准备并返回可下载的报表导出文件。"""

    try:
        result = prepare_report_export_now(
            auth_context=auth_context,
            artifact_id=artifact_id,
            export_format=request.export_format,
        )
    except ExportPrepareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return ExportPrepareResponse(
        job_id=result.job_id,
        task_state=result.task_state,
        verification_status=result.verification_status,
        artifact_id=result.artifact_id,
        export_file=result.export_file,
        idempotent_reused=result.idempotent_reused,
        retry_attempted=result.retry_attempted,
    )


@router.get("/{artifact_id}/export/files/{export_id}")
def download_reporting_export_file(
    artifact_id: str,
    export_id: str,
    auth_context: AuthContext = REPORT_EXPORT_AUTH,
) -> Response:
    started_at = perf_counter()
    try:
        result = download_prepared_export(
            auth_context=auth_context,
            artifact_id=artifact_id,
            export_id=export_id,
        )
    except ExportPrepareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    # 返回 Response 前已经完成文件存在性、size 和 checksum 校验。
    # 这样不会在 FileResponse 异步读文件时才发现损坏，避免把坏文件流给调用方。
    # 下载 telemetry 是观测支路，helper 内部会在外部 telemetry 表不可用时 warning
    # 并返回；这里不能因为监控失败改变已校验文件的下载主路径。
    record_download_event(
        company_id=auth_context.company_id,
        artifact_id=artifact_id,
        file_size=len(result.content),
        mime_type=result.mime_type,
        latency_ms=max(0, int((perf_counter() - started_at) * 1000)),
        role=auth_context.role.value,
        channel=auth_context.channel.value,
    )
    return Response(
        content=result.content,
        media_type=result.mime_type,
        headers={"Content-Disposition": f'attachment; filename="{result.file_name}"'},
    )
