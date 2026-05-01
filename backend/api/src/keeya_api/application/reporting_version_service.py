"""Reporting artifact versioning, trace and row-conversion helpers.

本模块只承接报表产物的稳定标识、trace、DB row payload 与默认导出元数据，
不改变 `reporting_engine` 中的财务计算。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import status
from sqlalchemy.engine import Connection

from keeya_api.application.reporting_engine import (
    DEFAULT_RULE_VERSION,
    ReportingError,
    _datetime_to_iso,
    _first_existing_string,
    _normalize_json_object,
    _nullable_str,
    _warning,
)
from keeya_api.infra.reporting_store import (
    ensure_report_snapshot,
    get_period_transaction_classification_counts,
    insert_report_files,
    insert_report_version,
    to_utc_datetime,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import (
    ReportArtifactContract,
    ReportExportFileContract,
    ReportIssueContract,
    TraceReferenceContract,
)
from keeya_domain import VerificationStatus

HTTP_422_STATUS = status.HTTP_422_UNPROCESSABLE_CONTENT
PDF_EXPORT_MIME = "application/pdf"
XLSX_EXPORT_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DEFAULT_REPORT_EXPORT_FORMAT = "pdf"
SUPPORTED_REPORT_EXPORT_FORMATS = frozenset({"pdf", "xlsx"})
OPERATING_DISCLAIMER = (
    "当前结果包含经营口径 fallback 与现金基础提示，仅用于经营分析，不代表法定可信报表。"
)
DEFAULT_REPORT_LANGUAGE = "fr"
REPORT_ENGINE_VERSION = "report_engine_v2"
ALL_REPORT_TYPES: tuple[str, ...] = ("pnl", "bilan", "cash_flow")
REPORT_GENERATION_TOOL_NAME = "generate_report"
REPORTING_TELEMETRY_MESSAGE_TEMPLATE = "reporting_telemetry %s"


def _normalize_report_export_format(*, raw_export_format: str | None) -> str:
    """规范化生成阶段导出格式；空值回退到默认 `pdf`。"""

    normalized = (raw_export_format or "").strip().lower()
    if not normalized:
        return DEFAULT_REPORT_EXPORT_FORMAT
    if normalized not in SUPPORTED_REPORT_EXPORT_FORMATS:
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="unsupported_export_format",
        )
    return normalized


def _resolve_export_mime_type(*, export_format: str) -> str:
    """根据导出格式返回 MIME；未知格式按 422 拦截。"""

    if export_format == "pdf":
        return PDF_EXPORT_MIME
    if export_format == "xlsx":
        return XLSX_EXPORT_MIME
    raise ReportingError(
        status_code=HTTP_422_STATUS,
        detail="unsupported_export_format",
    )

def _persist_report_trace_records(
    *,
    connection: Connection,
    artifact: ReportArtifactContract,
    snapshot_json: dict[str, object],
    source_row_count: int,
    created_by: str,
) -> None:
    """把定稿 artifact 对应的 12.9 三表追溯记录写入数据库。"""

    snapshot_id = str(snapshot_json.get("snapshot_id", "")).strip()
    if not snapshot_id:
        # 快照 id 是版本追溯主键。若为空，后续 `report_versions/report_files` 都会失去锚点，
        # 因此这里显式阻断，避免把“定稿成功”写成不可追溯状态。
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="snapshot_id_missing",
        )
    ensure_report_snapshot(
        connection,
        payload={
            "snapshot_id": snapshot_id,
            "company_id": artifact.company_id,
            "period_start": artifact.period_from,
            "period_end": artifact.period_to,
            "report_family": artifact.report_family,
            "input_digest": artifact.source_version,
            "tx_count": source_row_count,
        },
    )
    version_id = f"rv_{uuid4().hex[:24]}"
    rule_version = str(snapshot_json.get("rule_version", DEFAULT_RULE_VERSION))
    engine_version = str(snapshot_json.get("engine_version", REPORT_ENGINE_VERSION))
    insert_report_version(
        connection,
        payload={
            "id": version_id,
            "artifact_id": artifact.id,
            "version_no": artifact.version_no,
            "snapshot_id": snapshot_id,
            "rule_version": rule_version,
            "engine_version": engine_version,
            "status": "finalized",
            "created_by": created_by,
        },
    )
    insert_report_files(
        connection,
        payloads=_build_report_file_payloads(
            version_id=version_id,
            artifact=artifact,
            snapshot_json=snapshot_json,
        ),
    )


def _build_report_file_payloads(
    *,
    version_id: str,
    artifact: ReportArtifactContract,
    snapshot_json: dict[str, object],
) -> list[dict[str, object]]:
    """生成 report_files 行。

    说明：
    - `json` 文件对应结构化快照本体，hash/size 可立即计算；
    - `pdf/excel` 在定稿时先登记路径，真实文件校验值会由 export_prepare 落到 export_files。
    """

    snapshot_bytes = json.dumps(
        snapshot_json,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    payloads: list[dict[str, object]] = [
        {
            "version_id": version_id,
            "file_type": "json",
            "file_path": _resolve_json_snapshot_path(artifact=artifact),
            "file_hash": hashlib.sha256(snapshot_bytes).hexdigest(),
            "file_size": len(snapshot_bytes),
        }
    ]
    for export in artifact.exports:
        file_type = {
            "pdf": "pdf",
            "xlsx": "excel",
        }.get(export.export_format)
        if file_type is None:
            continue
        payloads.append(
            {
                "version_id": version_id,
                "file_type": file_type,
                "file_path": export.storage_key
                or f"artifacts/reports/{artifact.id}/{export.file_name}",
                "file_hash": export.checksum,
                "file_size": export.size_bytes,
            }
        )
    return payloads


def _resolve_json_snapshot_path(*, artifact: ReportArtifactContract) -> str:
    """推导定稿快照 JSON 的标准存储路径。"""

    for export in artifact.exports:
        if export.storage_key:
            stem = export.storage_key.rsplit(".", 1)[0]
            if stem:
                return f"{stem}.json"
    return (
        "artifacts/reports/"
        f"{artifact.id}/{artifact.report_type}_{artifact.period_key}_v{artifact.version_no}.json"
    )


def _resolve_report_created_by(*, auth_context: AuthContext) -> str:
    """归一化 `report_versions.created_by`。

    数据库字段长度是 64。这里做显式截断+摘要后缀，避免长 session/actor id
    在不同数据库方言下出现隐式截断差异。
    """

    raw = (
        auth_context.user_id
        or auth_context.actor_id
        or "system"
    )
    normalized = str(raw).strip() or "system"
    if len(normalized) <= 64:
        return normalized
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    return f"{normalized[:51]}_{digest}"


def _build_source_version(
    *,
    source_mode: str,
    period_key: str,
    rows: tuple[dict[str, Any], ...],
) -> str:
    """构造报表输入版本指纹。

        - 旧实现把 source_version 写成 `source_mode:period_key`，无法区分同期间内数据是否发生变化；
    - 新实现把本次输入行的稳定摘要编码到 source_version，用于 export 幂等键、历史追溯和问题复盘；
    - 这里保持长度可控（<=64），避免写入 `report_artifacts.source_version` 时触发 schema 超限。
    """

    payload = [
        _build_source_row_digest_fragment(row=row)
        for row in rows
    ]
    digest = hashlib.sha256(
        json.dumps(
            sorted(payload),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:24]
    source_mode_token = {
        "ledger_account_balances": "ldr",
        "posted_journal_entries": "jrn",
        "classifications_transactions": "cls",
    }.get(source_mode, "unk")
    normalized_period_key = (
        period_key.replace("-", "").replace("_", "").replace("/", "")[:16] or "period"
    )
    return f"srcv1:{source_mode_token}:{normalized_period_key}:{digest}"


def _build_source_row_digest_fragment(*, row: dict[str, Any]) -> str:
    """把单行输入稳定化为可哈希的文本片段。"""

    fragments: list[str] = []
    for key in sorted(row.keys()):
        if key == "source_kind":
            # source_kind 在同一 source_mode 下恒定，保留会增加噪音但不提升区分度。
            continue
        fragments.append(f"{key}={_normalize_digest_value(row.get(key))}")
    return "|".join(fragments)


def _normalize_digest_value(value: Any) -> str:
    """把任意行值规范化成稳定字符串，避免摘要受 Python 对象表示影响。"""

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, datetime):
        normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return normalized.astimezone(UTC).isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _build_default_exports(
    *,
    artifact_id: str,
    report_type: str,
    period_key: str,
    version_no: int,
    export_format: str,
) -> list[ReportExportFileContract]:
    """构造定稿版本的最小可追溯导出元数据。"""

    normalized_export_format = _normalize_report_export_format(raw_export_format=export_format)
    base_name = f"{report_type}_{period_key}_v{version_no}"
    return [
        ReportExportFileContract(
            export_id=f"{artifact_id}:{normalized_export_format}",
            export_format=normalized_export_format,
            file_name=f"{base_name}.{normalized_export_format}",
            mime_type=_resolve_export_mime_type(export_format=normalized_export_format),
            storage_key=f"artifacts/reports/{artifact_id}/{base_name}.{normalized_export_format}",
            # 新定稿 artifact 只声明“可导出格式”和预期存储路径，不暴露下载地址。
            # 真实 URL 必须等 export_prepare 产出 export_files 后再写入，否则浏览器会把
            # `/export` metadata 响应误保存成 PDF/XLSX 文件。
            download_url=None,
        ),
    ]


def _build_preview_artifact_id(*, report_type: str, period_key: str) -> str:
    """构造预览态 artifact id。"""

    return f"preview_{report_type}_{period_key.replace('-', '')}_{uuid4().hex[:8]}"


def _build_preview_exports(
    *,
    artifact_id: str,
    report_type: str,
    period_key: str,
    export_format: str,
) -> list[ReportExportFileContract]:
    """构造预览态导出元数据。

    预览结果允许前端展示“可导出格式”，但在未定稿前不写正式 storage_key /
    download_url，避免调用方把预览文件误当成长期可追溯正式文件。
    """

    normalized_export_format = _normalize_report_export_format(raw_export_format=export_format)
    base_name = f"{report_type}_{period_key}_preview"
    return [
        ReportExportFileContract(
            export_id=f"{artifact_id}:{normalized_export_format}",
            export_format=normalized_export_format,
            file_name=f"{base_name}.{normalized_export_format}",
            mime_type=_resolve_export_mime_type(export_format=normalized_export_format),
            storage_key=None,
            download_url=None,
        ),
    ]


def _build_trace_refs(
    *,
    source_mode: str,
    rows: tuple[dict[str, Any], ...],
) -> list[TraceReferenceContract]:
    """把本次生成引用到的业务锚点压成最小 trace refs。"""

    ref_type = {
        "ledger_account_balances": "ledger_account_balance",
        "posted_journal_entries": "journal_entry",
        "classifications_transactions": "transaction",
    }[source_mode]
    refs: list[TraceReferenceContract] = []
    seen: set[str] = set()
    for row in rows:
        ref_id = _first_existing_string(row, ("id", "entry_id", "transaction_id", "pcg_code"))
        if ref_id in seen:
            continue
        seen.add(ref_id)
        refs.append(TraceReferenceContract(ref_type=ref_type, ref_id=ref_id))
    return refs


def _artifact_to_row_payload(artifact: ReportArtifactContract) -> dict[str, object]:
    """把 contract（报表产物契约对象）转成 DB row payload。"""

    return {
        "id": artifact.id,
        "company_id": artifact.company_id,
        "report_type": artifact.report_type,
        "period_key": artifact.period_key,
        "period_from": artifact.period_from,
        "period_to": artifact.period_to,
        "requested_template": artifact.requested_template,
        "template_used": artifact.template_used,
        "report_family": artifact.report_family,
        "strict_mode": artifact.strict_mode,
        "source_mode": artifact.source_mode,
        "source_version": artifact.source_version,
        "trace_version": artifact.trace_version,
        "version_no": artifact.version_no,
        "verification_status": artifact.verification_status.value,
        "snapshot_json": artifact.snapshot_json,
        "warnings_json": [warning.model_dump(mode="json") for warning in artifact.warnings],
        "errors_json": [issue.model_dump(mode="json") for issue in artifact.errors],
        "disclaimer_text": artifact.disclaimer,
        "trace_refs_json": [trace.model_dump(mode="json") for trace in artifact.trace_refs],
        "export_metadata_json": [export.model_dump(mode="json") for export in artifact.exports],
    }


def _row_to_report_artifact(row: dict[str, Any] | Any) -> ReportArtifactContract:
    """把 DB row 映射回 shared contract（共享报表契约）。"""

    row_mapping = dict(row)
    return ReportArtifactContract(
        id=str(row_mapping["id"]),
        company_id=str(row_mapping["company_id"]),
        report_type=str(row_mapping["report_type"]),
        period_key=str(row_mapping["period_key"]),
        period_from=str(row_mapping["period_from"]),
        period_to=str(row_mapping["period_to"]),
        requested_template=_nullable_str(row_mapping.get("requested_template")),
        template_used=str(row_mapping["template_used"]),
        report_family=str(row_mapping["report_family"]),
        strict_mode=bool(row_mapping["strict_mode"]),
        source_mode=str(row_mapping["source_mode"]),
        source_version=str(row_mapping["source_version"]),
        trace_version=int(row_mapping["trace_version"]),
        version_no=int(row_mapping["version_no"]),
        verification_status=VerificationStatus(str(row_mapping["verification_status"])),
        snapshot_json=_normalize_json_object(row_mapping.get("snapshot_json")),
        warnings=_build_issues(row_mapping.get("warnings_json")),
        errors=_build_issues(row_mapping.get("errors_json")),
        disclaimer=_nullable_str(row_mapping.get("disclaimer_text")),
        trace_refs=_build_trace_refs_from_json(row_mapping.get("trace_refs_json")),
        exports=_build_exports_from_json(row_mapping.get("export_metadata_json")),
        # 能从 DB 读到的 artifact 一定是定稿版本；预览结果不落表。
        is_finalized=True,
        generated_at=_datetime_to_iso(row_mapping.get("generated_at")),
    )


def _build_issues(raw_value: Any) -> list[ReportIssueContract]:
    raw_items = raw_value if isinstance(raw_value, list) else []
    return [ReportIssueContract.model_validate(item) for item in raw_items]


def _build_trace_refs_from_json(raw_value: Any) -> list[TraceReferenceContract]:
    raw_items = raw_value if isinstance(raw_value, list) else []
    return [TraceReferenceContract.model_validate(item) for item in raw_items]


def _build_exports_from_json(raw_value: Any) -> list[ReportExportFileContract]:
    raw_items = raw_value if isinstance(raw_value, list) else []
    return [
        _sanitize_export_download_url(ReportExportFileContract.model_validate(item))
        for item in raw_items
    ]


def _sanitize_export_download_url(
    export: ReportExportFileContract,
) -> ReportExportFileContract:
    """移除 artifact 快照中误指向 metadata 的旧下载 URL。"""

    download_url = export.download_url
    if download_url is None or _is_report_export_file_download_url(download_url):
        return export
    # artifact.export_metadata_json 只代表导出占位；如果 URL 不是实体文件端点，
    # 前端必须走 prepare-now 补齐 export_files，不能直接下载 metadata JSON。
    return export.model_copy(update={"download_url": None})


def _is_report_export_file_download_url(download_url: str) -> bool:
    """判断 URL 是否指向正式或预览导出文件实体。"""

    parsed_path = urlparse(download_url).path if "://" in download_url else download_url
    path = parsed_path.split("?", 1)[0].split("#", 1)[0]
    return "/api/reports/" in path and "/export/files/" in path


def _sanitize_legacy_exports(
    exports: list[ReportExportFileContract],
) -> list[ReportExportFileContract]:
    """清空 legacy metadata 中会被误解为正式文件的字段。"""

    return [
        ReportExportFileContract(
            export_id=export.export_id,
            export_format=export.export_format,
            file_name=export.file_name,
            mime_type=export.mime_type,
            storage_key=None,
            download_url=None,
            checksum=None,
            size_bytes=None,
            generated_at=None,
        )
        for export in exports
    ]


def _resolve_period_range(
    *,
    period_from: str | None,
    period_to: str | None,
) -> tuple[date, date]:
    """解析报表期间；当调用方未传期间时回退到“最近一个完整月”。

    PRD 12 要求后端在缺省期间时给出稳定默认值，避免完全依赖
    上游 LLM 把自然语言转日期。这里统一按 UTC 当前时间计算最近完整月，
    保证同一时点同参数可复现。
    """

    if period_from is not None and period_to is not None:
        return date.fromisoformat(period_from), date.fromisoformat(period_to)
    if period_from is None and period_to is None:
        today = datetime.now(UTC).date()
        first_day_of_this_month = today.replace(day=1)
        last_day_of_previous_month = first_day_of_this_month - timedelta(days=1)
        first_day_of_previous_month = last_day_of_previous_month.replace(day=1)
        return first_day_of_previous_month, last_day_of_previous_month
    raise ReportingError(
        status_code=HTTP_422_STATUS,
        detail="period_range_required",
    )


def _resolve_period_data_status(
    *,
    connection: Connection,
    company_id: str,
    period_from: date,
    period_to: date,
    report_family: str,
    strict_mode: bool,
) -> tuple[ReportIssueContract, ...]:
    """执行报表前置完整性校验（有无数据、分类覆盖率）。"""

    counts = get_period_transaction_classification_counts(
        connection,
        company_id=company_id,
        period_from=to_utc_datetime(period_from, end_of_day=False),
        period_to=to_utc_datetime(period_to, end_of_day=True),
    )
    total_tx_count = int(counts["total_tx_count"] or 0)
    classified_tx_count = int(counts["classified_tx_count"] or 0)
    unclassified_tx_count = int(counts["unclassified_tx_count"] or 0)
    if total_tx_count <= 0:
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="no_data",
        )
    if classified_tx_count <= 0:
        raise ReportingError(
            status_code=HTTP_422_STATUS,
            detail="no_classifications",
        )
    warnings: list[ReportIssueContract] = []
    if total_tx_count == 1:
        warnings.append(
            _warning(
                "single_transaction_period",
                "当前期间仅有 1 笔交易，报表可能只体现局部波动。",
            )
        )
    if unclassified_tx_count > 0:
        if strict_mode or report_family != "operating":
            raise ReportingError(
                status_code=HTTP_422_STATUS,
                detail="incomplete_classifications",
            )
        warnings.append(
            _warning(
                "incomplete_classifications",
                (
                    f"{unclassified_tx_count} of {total_tx_count} transactions in this period are "
                    "unclassified and excluded from the report."
                ),
            )
        )
    return tuple(warnings)
