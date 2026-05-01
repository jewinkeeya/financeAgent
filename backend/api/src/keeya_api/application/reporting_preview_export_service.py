from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Final

from fastapi import status

from keeya_api.application.reporting_engine import ReportingError
from keeya_api.infra.export_store import (
    PDF_EXPORT_MIME,
    XLSX_EXPORT_MIME,
    ExportFileChecksumMismatchError,
    ExportFileStorageMissingError,
    assert_export_file_integrity,
    render_export_content,
    write_export_bytes,
)
from keeya_contracts.auth import AuthContext
from keeya_contracts.shared import ReportArtifactContract, ReportExportFileContract

_PREVIEW_EXPORT_TTL: Final[timedelta] = timedelta(hours=12)
_PREVIEW_EXPORT_REGISTRY: dict[tuple[str, str, str], _PreviewExportRecord] = {}
_REGISTRY_LOCK = RLock()


@dataclass(frozen=True, slots=True)
class _PreviewExportRecord:
    company_id: str
    artifact_id: str
    export_id: str
    export_format: str
    file_name: str
    mime_type: str
    storage_key: str
    checksum: str
    size_bytes: int
    generated_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class PreviewReportExportDownloadResult:
    content: bytes
    file_name: str
    mime_type: str


def materialize_preview_exports(
    *,
    artifact: ReportArtifactContract,
    export_format: str,
    generated_at: datetime | None = None,
) -> list[ReportExportFileContract]:
    """把预览 artifact 渲染成可下载文件，并登记到进程内预览导出索引。"""

    issued_at = generated_at or datetime.now(UTC)
    _purge_expired_records(now=issued_at)
    artifact_row = _build_preview_artifact_row(artifact)
    exports: list[ReportExportFileContract] = []
    normalized_export_format = export_format.strip().lower()
    if normalized_export_format not in {"pdf", "xlsx"}:
        raise ReportingError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="unsupported_export_format",
        )
    mime_type = PDF_EXPORT_MIME if normalized_export_format == "pdf" else XLSX_EXPORT_MIME
    export_id = _build_preview_export_id(
        company_id=artifact.company_id,
        artifact_id=artifact.id,
        export_format=normalized_export_format,
    )
    file_name = _build_preview_file_name(
        artifact=artifact,
        export_format=normalized_export_format,
    )
    storage_key = file_name
    content = render_export_content(
        artifact_row=artifact_row,
        export_format=normalized_export_format,
    )
    checksum, size_bytes = write_export_bytes(storage_key=storage_key, content=content)
    contract = ReportExportFileContract(
        export_id=export_id,
        export_format=normalized_export_format,
        file_name=file_name,
        mime_type=mime_type,
        storage_key=storage_key,
        download_url=f"/api/reports/preview/{artifact.id}/export/files/{export_id}",
        checksum=checksum,
        size_bytes=size_bytes,
        generated_at=_datetime_to_iso(issued_at),
    )
    exports.append(contract)
    _register_preview_export(
        contract=contract,
        artifact=artifact,
        generated_at=issued_at,
    )
    return exports


def download_preview_export(
    *,
    auth_context: AuthContext,
    artifact_id: str,
    export_id: str,
) -> PreviewReportExportDownloadResult:
    """按 company/artifact/export 三元组下载预览导出文件。"""

    now = datetime.now(UTC)
    _purge_expired_records(now=now)
    with _REGISTRY_LOCK:
        record = _PREVIEW_EXPORT_REGISTRY.get(
            (auth_context.company_id, artifact_id, export_id)
        )
    if record is None:
        raise ReportingError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="preview_export_file_not_found",
        )
    try:
        content = assert_export_file_integrity(
            {
                "storage_key": record.storage_key,
                "checksum": record.checksum,
                "size_bytes": record.size_bytes,
            }
        )
    except ExportFileStorageMissingError as exc:
        raise ReportingError(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="preview_export_file_storage_missing",
        ) from exc
    except ExportFileChecksumMismatchError as exc:
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="preview_export_file_checksum_mismatch",
        ) from exc
    return PreviewReportExportDownloadResult(
        content=content,
        file_name=record.file_name,
        mime_type=record.mime_type,
    )


def _register_preview_export(
    *,
    contract: ReportExportFileContract,
    artifact: ReportArtifactContract,
    generated_at: datetime,
) -> None:
    """把预览导出元数据写入进程内索引，供下载接口在短期内读取。"""

    storage_key = contract.storage_key
    checksum = contract.checksum
    size_bytes = contract.size_bytes
    if storage_key is None or checksum is None or size_bytes is None:
        raise ReportingError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="preview_export_file_incomplete",
        )
    with _REGISTRY_LOCK:
        _PREVIEW_EXPORT_REGISTRY[
            (artifact.company_id, artifact.id, contract.export_id)
        ] = _PreviewExportRecord(
            company_id=artifact.company_id,
            artifact_id=artifact.id,
            export_id=contract.export_id,
            export_format=contract.export_format,
            file_name=contract.file_name,
            mime_type=contract.mime_type,
            storage_key=storage_key,
            checksum=checksum,
            size_bytes=int(size_bytes),
            generated_at=generated_at,
            expires_at=generated_at + _PREVIEW_EXPORT_TTL,
        )


def _purge_expired_records(*, now: datetime) -> None:
    with _REGISTRY_LOCK:
        expired_keys = [
            key for key, row in _PREVIEW_EXPORT_REGISTRY.items() if row.expires_at <= now
        ]
        for key in expired_keys:
            _PREVIEW_EXPORT_REGISTRY.pop(key, None)


def _build_preview_export_id(
    *,
    company_id: str,
    artifact_id: str,
    export_format: str,
) -> str:
    digest = hashlib.sha256(
        f"preview:{company_id}:{artifact_id}:{export_format}".encode()
    ).hexdigest()[:24]
    return f"preview_export_{digest}"


def _build_preview_file_name(
    *,
    artifact: ReportArtifactContract,
    export_format: str,
) -> str:
    period_from = _compact_date_token(artifact.period_from)
    period_to = _compact_date_token(artifact.period_to)
    artifact_suffix = artifact.id[-8:]
    return (
        f"preview_{artifact.report_type}_{period_from}-{period_to}_{artifact_suffix}."
        f"{export_format}"
    )


def _compact_date_token(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) >= 8:
        return digits[:8]
    return "unknown"


def _build_preview_artifact_row(artifact: ReportArtifactContract) -> dict[str, object]:
    return {
        "id": artifact.id,
        "report_type": artifact.report_type,
        "period_key": artifact.period_key,
        "template_used": artifact.template_used,
        "source_mode": artifact.source_mode,
        "source_version": artifact.source_version,
        "snapshot_json": artifact.snapshot_json,
        "warnings_json": [warning.model_dump(mode="json") for warning in artifact.warnings],
        "errors_json": [issue.model_dump(mode="json") for issue in artifact.errors],
        "disclaimer_text": artifact.disclaimer,
    }


def _datetime_to_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
