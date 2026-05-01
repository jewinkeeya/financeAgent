from __future__ import annotations

import csv
import zipfile
from io import BytesIO
from typing import Literal, TypeAlias

SniffedBankStatementFormat: TypeAlias = Literal[
    "csv", "ofx", "xls", "xlsx", "unknown", "EXCEL_PARSE_FAIL"
]

_OLE2_HEADER = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OOXML_WORKBOOK_CONTENT_TYPES = (
    b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    b"application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml",
)
_XLS_WORKBOOK_MARKERS = (
    b"Workbook",
    b"Book",
    "Workbook".encode("utf-16le"),
    "Book".encode("utf-16le"),
)


def sniff(content_bytes: bytes, max_probe_bytes: int = 4096) -> SniffedBankStatementFormat:
    """Sniff a text-wrapped bank statement without parsing business rows."""

    # 本函数只做银行流水入口的轻量确定性分流，不能替代 CSV/OFX parser。
    # 只读取调用方授权的前缀，并且只接受可验证结构特征，避免把任意聊天文本或
    # 附件预览模糊猜成银行流水。
    raw_content = bytes(content_bytes)
    probe = raw_content[: max(0, max_probe_bytes)]
    if not probe:
        return "unknown"

    if probe.startswith(_OLE2_HEADER):
        # 中文注释：OLE2 只是复合文档容器，Word/PPT 也可能使用相同魔数；
        # 只有探针内出现 Workbook/Book 流名标记时才按 Excel BIFF8 接收。
        return (
            "xls"
            if any(marker in probe for marker in _XLS_WORKBOOK_MARKERS)
            else "EXCEL_PARSE_FAIL"
        )

    if probe.startswith(b"PK\x03\x04"):
        return _sniff_ooxml_workbook(raw_content)

    text = probe.decode("utf-8-sig", errors="ignore")
    upper_text = text.upper()
    if "<OFX>" in upper_text or "OFXHEADER:" in upper_text:
        return "ofx"

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return "unknown"

    # CSV 判定只看首行是否能稳定拆出至少三列，并要求正文也出现同一分隔符。
    # 这能覆盖常见银行导出表头，同时避免 “备注, 金额” 这类单行自然语言误入 CSV。
    first_line = lines[0]
    for delimiter in (",", ";", "\t"):
        if delimiter not in first_line:
            continue
        header_fields = _split_csv_line(first_line, delimiter=delimiter)
        if len(header_fields) >= 3 and any(delimiter in line for line in lines[1:]):
            return "csv"
    return "unknown"


def _sniff_ooxml_workbook(probe: bytes) -> SniffedBankStatementFormat:
    try:
        with zipfile.ZipFile(BytesIO(probe)) as archive:
            lower_names = {name.casefold() for name in archive.namelist()}
            if "xl/workbook.xml" in lower_names:
                return "xlsx"
            if "[content_types].xml" not in lower_names:
                return "EXCEL_PARSE_FAIL"
            content_types = archive.read("[Content_Types].xml")
    except (OSError, KeyError, zipfile.BadZipFile):
        # 中文注释：损坏 zip 仅作为 sniffer 内部诊断 hint，不向 domain/API
        # 暴露新的错误码；router 会把非 xlsx 命中继续收口为 UNSUPPORTED_FORMAT。
        return "EXCEL_PARSE_FAIL"

    # 中文注释：不能只因存在通用 `[Content_Types].xml` 就接收为 Excel；
    # 必须看到 spreadsheet workbook 主文档 content type，避免 docx/pptx 误入流水解析。
    return (
        "xlsx"
        if any(content_type in content_types for content_type in _OOXML_WORKBOOK_CONTENT_TYPES)
        else "EXCEL_PARSE_FAIL"
    )


def _split_csv_line(line: str, *, delimiter: str) -> list[str]:
    try:
        return next(csv.reader([line], delimiter=delimiter))
    except csv.Error:
        return []
