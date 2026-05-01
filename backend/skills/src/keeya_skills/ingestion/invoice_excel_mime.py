from __future__ import annotations

from pathlib import Path
from zipfile import BadZipFile, ZipFile

XLS_MIME_TYPE = "application/vnd.ms-excel"
XLSX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_XLS_COMPOUND_FILE_HEADER = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

_NON_INFORMATIONAL_MIME_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/x-octet-stream",
        "binary/octet-stream",
        "application/unknown",
        "unknown",
    }
)


def normalize_invoice_excel_mime_type(
    mime_type: str | None,
    *,
    source_file_path: str | None,
) -> str | None:
    # 中文注释：凭证 Excel 的 MIME 补正只信任服务端运行时传入的真实文件路径后缀，
    # 不读取 original_filename、聊天 metadata 或展示层文件名，避免把用户可控文本提升为
    # OCR 分流事实。显式有效 MIME 仍优先，只有缺失/通用二进制 MIME 才允许按后缀补齐。
    normalized_mime_type = _normalized_mime_type(mime_type)
    if normalized_mime_type in {XLS_MIME_TYPE, XLSX_MIME_TYPE}:
        return normalized_mime_type
    if (
        normalized_mime_type is not None
        and normalized_mime_type not in _NON_INFORMATIONAL_MIME_TYPES
    ):
        return normalized_mime_type

    inferred_mime_type = invoice_excel_mime_type_from_source_path(source_file_path)
    if inferred_mime_type is not None:
        return inferred_mime_type
    return normalized_mime_type


def invoice_excel_mime_type_from_source_path(source_file_path: str | None) -> str | None:
    if source_file_path is None:
        return None
    path = Path(source_file_path)
    suffix = path.suffix.casefold()
    if suffix == ".xls":
        return XLS_MIME_TYPE
    if suffix == ".xlsx":
        return XLSX_MIME_TYPE
    # 中文注释：历史上传幂等记录或对象存储迁移可能丢失 `.xls/.xlsx` 后缀。
    # 这里只读取服务端受控真实文件路径的文件头/ZIP 目录，不使用 original_filename
    # 或聊天展示名；不可读、普通 zip 或非 Excel 二进制都保持 unknown，避免扩大入口。
    if _path_starts_with_xls_header(path):
        return XLS_MIME_TYPE
    if _path_has_xlsx_package_markers(path):
        return XLSX_MIME_TYPE
    return None


def _normalized_mime_type(mime_type: str | None) -> str | None:
    if mime_type is None:
        return None
    normalized = mime_type.split(";", 1)[0].strip().casefold()
    return normalized or None


def _path_starts_with_xls_header(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            head = handle.read(len(_XLS_COMPOUND_FILE_HEADER))
    except OSError:
        return False
    return head == _XLS_COMPOUND_FILE_HEADER


def _path_has_xlsx_package_markers(path: Path) -> bool:
    try:
        with ZipFile(path) as workbook_zip:
            names = set(workbook_zip.namelist())
    except (BadZipFile, OSError):
        return False
    return "[Content_Types].xml" in names and "xl/workbook.xml" in names
