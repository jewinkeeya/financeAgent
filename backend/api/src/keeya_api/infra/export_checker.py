from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from keeya_api.infra.export_store import resolve_storage_path

EXPORT_CHECKER_NAME = "export_checker"
EXPORT_CHECKER_RULE_VERSION = "export_checker_v1"
_PDF_EOF_MARKER = b"%%EOF"
_XLSX_REQUIRED_ENTRIES = frozenset({"[Content_Types].xml", "xl/workbook.xml"})


@dataclass(frozen=True, slots=True)
class ExportCheckerResult:
    status: str
    reason_code: str | None
    reason_codes: tuple[str, ...]
    summary: str
    details: dict[str, object]


def evaluate_export_checker(export_row: Mapping[Any, Any]) -> ExportCheckerResult:
    """Run deterministic deliverability checks for one prepared export file."""

    storage_key = _required_str(export_row, "storage_key")
    export_format = _required_str(export_row, "export_format").lower()
    expected_checksum = _required_str(export_row, "checksum")
    expected_size = _required_int(export_row, "size_bytes")
    details = _base_details(export_row) | {
        "storage_key": storage_key,
        "export_format": export_format,
        "expected_checksum": expected_checksum,
        "expected_size_bytes": expected_size,
    }

    path = resolve_storage_path(storage_key)
    if not path.exists() or not path.is_file():
        return _fail("export_file_missing", details | {"path": str(path)})

    try:
        content = path.read_bytes()
    except OSError as exc:
        return _fail(
            "export_file_unreadable",
            details | {"path": str(path), "error": str(exc)},
        )

    actual_size = len(content)
    actual_checksum = hashlib.sha256(content).hexdigest()
    details = details | {
        "path": str(path),
        "actual_size_bytes": actual_size,
        "actual_checksum": actual_checksum,
    }

    # checker 不能只相信 `export_files.size_bytes`。正式文件是否可交付
    # 必须以当前物理文件为准；空文件即使 DB row 写了 0，也不能进入 PASS。
    if actual_size <= 0 or expected_size <= 0:
        return _fail("export_file_empty", details)
    if actual_size != expected_size:
        return _fail("export_file_size_mismatch", details)
    if actual_checksum != expected_checksum:
        return _fail("export_file_checksum_mismatch", details)
    if not _format_is_valid(export_format=export_format, content=content):
        return _fail("export_file_format_invalid", details)

    return ExportCheckerResult(
        status="PASS",
        reason_code=None,
        reason_codes=(),
        summary="export_checker PASS",
        details=details,
    )


def _format_is_valid(*, export_format: str, content: bytes) -> bool:
    if export_format == "pdf":
        return content.startswith(b"%PDF-") and _PDF_EOF_MARKER in content[-2048:]
    if export_format == "xlsx":
        return _xlsx_is_valid(content)
    return False


def _xlsx_is_valid(content: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as workbook:
            names = set(workbook.namelist())
            return _XLSX_REQUIRED_ENTRIES.issubset(names) and workbook.testzip() is None
    except zipfile.BadZipFile:
        return False


def _fail(reason_code: str, details: dict[str, object]) -> ExportCheckerResult:
    return ExportCheckerResult(
        status="FAIL",
        reason_code=reason_code,
        reason_codes=(reason_code,),
        summary=f"export_checker FAIL: {reason_code}",
        details=details,
    )


def _base_details(row: Mapping[Any, Any]) -> dict[str, object]:
    return {
        "export_id": str(row["id"]) if "id" in row else None,
        "artifact_id": str(row["artifact_id"]) if "artifact_id" in row else None,
    }


def _required_str(row: Mapping[Any, Any], key: str) -> str:
    value = row[key]
    if value is None:
        raise ValueError(f"{key} is required")
    return str(value)


def _required_int(row: Mapping[Any, Any], key: str) -> int:
    value = row[key]
    if isinstance(value, bool):
        raise ValueError(f"{key} must be an integer")
    return int(value)
