from __future__ import annotations

import zipfile
from io import BytesIO

from keeya_skills.ingestion.bank_statement_format_sniffer import sniff


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_sniff_detects_biff8_workbook_marker() -> None:
    """XLS/BIFF8 必须同时具备 OLE2 魔数和 Workbook/Book 流标记。"""

    content = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + (b"\x00" * 64) + b"Workbook"

    assert sniff(content) == "xls"


def test_sniff_detects_ooxml_workbook_structure() -> None:
    """OOXML 只能在 zip 内出现 workbook 结构时识别为 Excel。"""

    content = _zip_bytes(
        {
            "[Content_Types].xml": (
                b'<Types><Override PartName="/xl/workbook.xml" '
                b'ContentType="application/vnd.openxmlformats-officedocument.'
                b'spreadsheetml.sheet.main+xml"/></Types>'
            ),
            "xl/workbook.xml": b"<workbook />",
        }
    )

    assert sniff(content) == "xlsx"


def test_sniff_rejects_damaged_zip_and_non_workbook_zip() -> None:
    """损坏 zip 或非 workbook zip 只返回内部失败 hint，不误判为 Excel。"""

    assert sniff(b"PK\x03\x04not-a-readable-zip") == "EXCEL_PARSE_FAIL"
    assert (
        sniff(
            _zip_bytes(
                {
                    "[Content_Types].xml": b"<Types />",
                    "docProps/core.xml": b"<core />",
                }
            )
        )
        == "EXCEL_PARSE_FAIL"
    )


def test_sniff_keeps_non_excel_unknown() -> None:
    """普通文本或任意二进制不能被 Excel 分流兜底接收。"""

    assert sniff(b"hello,world\njust,two-columns\n") == "unknown"
    assert sniff(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 128) == "EXCEL_PARSE_FAIL"
