"""Reporting read-model and export metadata service.

列表、详情、导出 metadata 与 trace 读取从 facade 中拆出；这里仍只读正式
artifact 真相源，不引入新的聊天旁路或报表计算逻辑。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from keeya_api.application.reporting_checker_adapter import (
    evaluate_report_verifier_gate,
    raise_if_report_gate_blocked,
)
from keeya_api.application.reporting_engine import ReportingError, _datetime_to_iso
from keeya_api.application.reporting_preview_export_service import (
    PreviewReportExportDownloadResult,
    download_preview_export,
)
from keeya_api.application.reporting_version_service import (
    _row_to_report_artifact,
    _sanitize_legacy_exports,
)
from keeya_api.infra.database import get_engine
from keeya_api.infra.export_store import (
    export_file_row_to_contract,
    list_export_file_rows_for_artifact,
)
from keeya_api.infra.reporting_store import (
    archive_report_artifact_row,
    get_active_report_artifact_row,
    get_report_artifact_row,
    get_report_snapshot_row_by_snapshot_id,
    get_report_version_row_by_artifact_id,
    list_report_artifact_rows,
    list_report_file_rows_by_version_id,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ReportArtifactDetailResponseContract,
    ReportArtifactExportMetadataResponseContract,
    ReportArtifactListItemContract,
    ReportArtifactListResponseContract,
)

REPORT_LIST_FILTER_TYPES = frozenset({"pnl", "bilan", "cash_flow"})


def download_report_preview_export(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    export_id: str,
) -> PreviewReportExportDownloadResult:
    """下载预览模式导出文件。"""

    return download_preview_export(
        auth_context=auth_context,
        artifact_id=artifact_id,
        export_id=export_id,
    )


def list_report_artifacts_view(
    *,
    auth_context: AuthContext,
    page: int = 1,
    page_size: int = 15,
    report_type: str | None = None,
) -> ReportArtifactListResponseContract:
    """返回公司级 artifact 历史列表。"""

    normalized_report_type = _normalize_report_list_filter(report_type)
    with get_engine().begin() as connection:
        # 列表筛选和分页必须在 SQL 层完成，避免前端只拿到第一页后再本地筛选，
        # 导致 Cash Flow 等分类在后续页上被错误隐藏。
        rows, total = list_report_artifact_rows(
            connection,
            auth_context.company_id,
            report_type=normalized_report_type,
            offset=(page - 1) * page_size,
            limit=page_size,
        )
    items = [
        ReportArtifactListItemContract(
            artifact=_row_to_report_artifact(row),
            title=f"{str(row['report_type']).upper()} {str(row['period_key'])}",
            subtitle=f"v{int(row['version_no'])}",
        )
        for row in rows
    ]
    return ReportArtifactListResponseContract(items=items, total=total)


def _normalize_report_list_filter(report_type: str | None) -> str | None:
    """规范化 Reports 列表筛选值。"""

    if report_type is None or report_type == "all":
        return None
    if report_type not in REPORT_LIST_FILTER_TYPES:
        raise ReportingError(
            status_code=422,
            detail="invalid report_type filter",
        )
    return report_type


def get_report_artifact_detail(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> ReportArtifactDetailResponseContract:
    """读取单个 artifact 快照详情。"""

    with get_engine().begin() as connection:
        # 详情页首屏只需要“当前公司可见且未归档的 artifact 快照”。
        # 把 artifact 读取和 archived 过滤下推到 store 的一条 SQL，避免远程 DB 下多一次往返。
        row = get_active_report_artifact_row(
            connection,
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
        )
    if row is None:
        raise ReportingError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="report artifact not found",
        )
    return ReportArtifactDetailResponseContract(artifact=_row_to_report_artifact(row))


def get_report_export_metadata(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> ReportArtifactExportMetadataResponseContract:
    """返回 artifact 的导出元数据。"""

    with get_engine().begin() as connection:
        # 导出 metadata 与详情接口保持同一条“未归档 artifact”读取规则，
        # 避免同一页面补充请求重复打 artifact + version 两条查询。
        row = get_active_report_artifact_row(
            connection,
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
        )
        formal_export_rows = (
            list_export_file_rows_for_artifact(
                connection,
                company_id=auth_context.company_id,
                artifact_id=artifact_id,
            )
            if row is not None
            else []
        )
    if row is None:
        raise ReportingError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="report artifact not found",
        )
    # 本任务不能改 worker export runtime，因此这里在应用层暴露导出 metadata
    # 前做同步 verifier exposure gate；失败时不返回可下载元数据，避免把未通过
    # verifier 的报表导出入口展示成业务成功。
    gate = evaluate_report_verifier_gate(
        operation="export_report",
        prompt_id="reporting.export_report",
        reason_codes=("report_export_verifier_gate",),
        runtime_context={"company_id": auth_context.company_id, "artifact_id": artifact_id},
    )
    raise_if_report_gate_blocked(reason_code="report_export_verifier_blocked", gate=gate)
    artifact = _row_to_report_artifact(row)
    formal_exports = [export_file_row_to_contract(export_row) for export_row in formal_export_rows]
    return ReportArtifactExportMetadataResponseContract(
        artifact_id=artifact.id,
        # metadata endpoint 仍保持既有 response model，但不能再把
        # report_artifacts 里的 legacy placeholder URL 暴露成“可下载正式文件”。
        # 只有 export_files 中已落表且 checker 通过的记录才携带 download_url/checksum/size。
        exports=formal_exports if formal_exports else _sanitize_legacy_exports(artifact.exports),
    )


def archive_report_artifact(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> dict[str, object]:
    """将报表从 Reports 普通列表归档隐藏。

    这里的 Delete 是产品层“从列表删除”，不是物理删除财务快照。
    类比 Java 服务层：controller 只转 HTTP，真正状态推进和审计写入都在
    application/store 的事务里完成。
    """

    with get_engine().begin() as connection:
        archived_row = archive_report_artifact_row(
            connection,
            actor_id=auth_context.actor_id,
            actor_role=auth_context.role.value,
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
            request_source=auth_context.request_source.value,
        )
    if archived_row is None:
        raise ReportingError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="report artifact not found",
        )
    return {
        "artifact_id": artifact_id,
        "status": "archived",
    }


def get_report_artifact_trace_view(
    *,
    auth_context: AuthContext,
    artifact_id: str,
) -> dict[str, object]:
    """返回 artifact 的“版本-快照-文件”追溯视图。

    设计说明：
    1. 该接口是运维/审计排查入口，目标是一次请求看全追溯链路；
    2. 对历史数据保持兼容：即使缺少 `report_versions/report_snapshots/report_files`，
       也返回 artifact + 缺口说明，而不是直接 500；
    3. `trace_complete` 表示当前链路是否达到“可核验闭环”。
    """

    with get_engine().begin() as connection:
        artifact_row = get_report_artifact_row(
            connection,
            company_id=auth_context.company_id,
            artifact_id=artifact_id,
        )
        if artifact_row is None:
            raise ReportingError(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="report artifact not found",
            )
        version_row = get_report_version_row_by_artifact_id(
            connection,
            artifact_id=artifact_id,
        )
        snapshot_row = (
            get_report_snapshot_row_by_snapshot_id(
                connection,
                snapshot_id=str(version_row["snapshot_id"]),
            )
            if version_row is not None
            else None
        )
        file_rows = (
            list_report_file_rows_by_version_id(
                connection,
                version_id=str(version_row["id"]),
            )
            if version_row is not None
            else []
        )
    artifact = _row_to_report_artifact(artifact_row)
    missing_parts = _build_trace_missing_parts(
        artifact=artifact,
        version_row=version_row,
        snapshot_row=snapshot_row,
        file_rows=file_rows,
    )
    return {
        "artifact": artifact.model_dump(mode="json"),
        "trace_complete": len(missing_parts) == 0,
        "missing_parts": missing_parts,
        "version": _build_trace_version_payload(version_row=version_row),
        "snapshot": _build_trace_snapshot_payload(snapshot_row=snapshot_row),
        "files": _build_trace_file_payloads(file_rows=file_rows),
    }


def _build_trace_missing_parts(
    *,
    artifact: Any,
    version_row: Any,
    snapshot_row: Any,
    file_rows: list[Any],
) -> list[str]:
    """计算追溯链路缺口列表。"""

    missing_parts: list[str] = []
    if version_row is None:
        missing_parts.append("report_version")
        return missing_parts
    if snapshot_row is None:
        missing_parts.append("report_snapshot")
    file_type_map = {str(row["file_type"]): row for row in file_rows}
    required_export_file_types = _resolve_required_trace_export_file_types(artifact=artifact)
    for required_file_type in ("json", *required_export_file_types):
        if required_file_type not in file_type_map:
            missing_parts.append(f"report_file:{required_file_type}")
    for physical_file_type in required_export_file_types:
        row = file_type_map.get(physical_file_type)
        if row is None:
            continue
        if row["file_hash"] is None or row["file_size"] is None:
            missing_parts.append(f"file_materialization:{physical_file_type}")
    return missing_parts


def _resolve_required_trace_export_file_types(*, artifact: Any) -> tuple[str, ...]:
    """按 artifact 元数据推导追溯链路需要校验的导出文件类型。"""

    required_file_types: list[str] = []
    for export in getattr(artifact, "exports", []):
        file_type = {
            "pdf": "pdf",
            "xlsx": "excel",
        }.get(str(getattr(export, "export_format", "")).lower())
        if file_type is None or file_type in required_file_types:
            continue
        required_file_types.append(file_type)
    # 兼容历史数据：如果 artifact 元数据里没有可识别导出格式，
    # 维持旧口径，仍按 pdf+excel 两种文件检查追溯缺口。
    if not required_file_types:
        return ("pdf", "excel")
    return tuple(required_file_types)


def _build_trace_version_payload(*, version_row: Any) -> dict[str, object] | None:
    if version_row is None:
        return None
    return {
        "id": str(version_row["id"]),
        "artifact_id": str(version_row["artifact_id"]),
        "version_no": int(version_row["version_no"]),
        "snapshot_id": str(version_row["snapshot_id"]),
        "rule_version": str(version_row["rule_version"]),
        "engine_version": str(version_row["engine_version"]),
        "status": str(version_row["status"]),
        "created_at": _datetime_to_iso(version_row.get("created_at")),
        "created_by": str(version_row["created_by"]),
    }


def _build_trace_snapshot_payload(*, snapshot_row: Any) -> dict[str, object] | None:
    if snapshot_row is None:
        return None
    return {
        "snapshot_id": str(snapshot_row["snapshot_id"]),
        "company_id": str(snapshot_row["company_id"]),
        "period_start": str(snapshot_row["period_start"]),
        "period_end": str(snapshot_row["period_end"]),
        "report_family": str(snapshot_row["report_family"]),
        "input_digest": str(snapshot_row["input_digest"]),
        "tx_count": int(snapshot_row["tx_count"]),
        "created_at": _datetime_to_iso(snapshot_row.get("created_at")),
    }


def _build_trace_file_payloads(*, file_rows: list[Any]) -> list[dict[str, object]]:
    payloads: list[dict[str, object]] = []
    for row in file_rows:
        payloads.append(
            {
                "file_type": str(row["file_type"]),
                "file_path": str(row["file_path"]),
                "file_hash": str(row["file_hash"]) if row["file_hash"] is not None else None,
                "file_size": int(row["file_size"]) if row["file_size"] is not None else None,
                "materialized": (
                    row["file_hash"] is not None and row["file_size"] is not None
                ),
            }
        )
    return payloads
