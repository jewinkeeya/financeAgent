"""Reporting API 路由层。

该文件只承担报表相关 HTTP 协议适配：
1. 暴露 generate、artifact list/detail、export metadata 接口；
2. 通过鉴权依赖限制 `report.generate / report.export` 权限；
3. 把 application 层抛出的 `ReportingError` 统一映射成 `HTTPException`。
"""

from __future__ import annotations

from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict

from keeya_api.application.reporting import (
    ReportingError,
    archive_report_artifact,
    download_report_preview_export,
    generate_report_artifact,
    get_report_artifact_detail,
    get_report_artifact_trace_view,
    get_report_export_metadata,
    list_report_artifacts_view,
)
from keeya_api.application.reporting_engine_owner_review import (
    get_report_owner_review_checklist,
)
from keeya_api.auth import auth_guard
from keeya_api.infra.telemetry import record_download_event
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ReportArtifactContract,
    ReportArtifactDetailResponseContract,
    ReportArtifactExportMetadataResponseContract,
    ReportArtifactListResponseContract,
    ReportGenerateRequestContract,
    ReportGenerateResponseContract,
)
from keeya_domain import LlmViewScope, MaskingPolicy

router = APIRouter(prefix="/api/reports", tags=["reporting"])


class ReportTraceVersionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    artifact_id: str
    version_no: int
    snapshot_id: str
    rule_version: str
    engine_version: str
    status: str
    created_at: str | None = None
    created_by: str


class ReportTraceSnapshotPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    company_id: str
    period_start: str
    period_end: str
    report_family: str
    input_digest: str
    tx_count: int
    created_at: str | None = None


class ReportTraceFilePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_type: str
    file_path: str
    file_hash: str | None = None
    file_size: int | None = None
    materialized: bool


class ReportArtifactTraceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact: ReportArtifactContract
    trace_complete: bool
    missing_parts: list[str]
    version: ReportTraceVersionPayload | None = None
    snapshot: ReportTraceSnapshotPayload | None = None
    files: list[ReportTraceFilePayload]


class ReportArtifactArchiveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    status: str


REPORT_READ_AUTH = Depends(
    auth_guard(
        required_actions=("report.generate",),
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


@router.post("/generate", response_model=ReportGenerateResponseContract)
def generate_reporting_artifact(
    request: ReportGenerateRequestContract,
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> ReportGenerateResponseContract:
    """生成报表 artifact。"""

    try:
        return generate_report_artifact(auth_context=auth_context, request=request)
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("", response_model=ReportArtifactListResponseContract)
def list_reporting_artifacts(
    report_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=15, ge=1, le=100),
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> ReportArtifactListResponseContract:
    """列出当前公司的报表 artifact 历史。"""

    try:
        # 查询参数只表达列表视图的筛选和分页，不改变报表生成、版本或导出口径。
        return list_report_artifacts_view(
            auth_context=auth_context,
            page=page,
            page_size=page_size,
            report_type=report_type,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/preview/{artifact_id}/export/files/{export_id}")
def download_reporting_preview_export_file(
    artifact_id: str,
    export_id: str,
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> Response:
    """下载预览模式导出文件。"""

    started_at = perf_counter()
    try:
        result = download_report_preview_export(
            auth_context=auth_context,
            artifact_id=artifact_id,
            export_id=export_id,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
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


@router.get("/{artifact_id}", response_model=ReportArtifactDetailResponseContract)
def get_reporting_artifact(
    artifact_id: str,
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> ReportArtifactDetailResponseContract:
    """读取单个报表 artifact 详情。"""

    try:
        return get_report_artifact_detail(
            auth_context=auth_context,
            artifact_id=artifact_id,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.delete("/{artifact_id}", response_model=ReportArtifactArchiveResponse)
def archive_reporting_artifact(
    artifact_id: str,
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> ReportArtifactArchiveResponse:
    """将报表 artifact 从普通 Reports 列表归档隐藏。"""

    try:
        payload = archive_report_artifact(
            auth_context=auth_context,
            artifact_id=artifact_id,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return ReportArtifactArchiveResponse.model_validate(payload)


@router.get("/{artifact_id}/trace", response_model=ReportArtifactTraceResponse)
def get_reporting_artifact_trace(
    artifact_id: str,
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> ReportArtifactTraceResponse:
    """读取单个报表 artifact 的版本-快照-文件追溯视图。"""

    try:
        payload = get_report_artifact_trace_view(
            auth_context=auth_context,
            artifact_id=artifact_id,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return ReportArtifactTraceResponse.model_validate(payload)


@router.get("/{artifact_id}/export", response_model=ReportArtifactExportMetadataResponseContract)
def get_reporting_export_metadata(
    artifact_id: str,
    auth_context: AuthContext = REPORT_EXPORT_AUTH,
) -> ReportArtifactExportMetadataResponseContract:
    """读取报表 artifact 的导出元数据。"""

    try:
        return get_report_export_metadata(
            auth_context=auth_context,
            artifact_id=artifact_id,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/{artifact_id}/owner-review-checklist")
def get_reporting_owner_review_checklist(
    artifact_id: str,
    auth_context: AuthContext = REPORT_READ_AUTH,
) -> dict[str, object]:
    """读取老板端只读复核 checklist。"""

    try:
        return get_report_owner_review_checklist(
            auth_context=auth_context,
            artifact_id=artifact_id,
        )
    except ReportingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
