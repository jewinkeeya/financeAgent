from __future__ import annotations

from collections.abc import Sequence
from html import escape
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

CellValue = object
SheetRows = Sequence[Sequence[CellValue]]


def build_xlsx_workbook(sheets: Sequence[tuple[str, SheetRows]]) -> bytes:
    """生成最小 OOXML workbook，供 Excel 解析单测复用。"""

    # 中文注释：测试夹具不依赖 openpyxl/xlsxwriter，避免为构造样例反向引入
    # 生产链路不需要的 writer 依赖。这里手写最小 OOXML zip，calamine 可按
    # 真实 .xlsx 结构读取 workbook 与多 sheet。
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types(len(sheets)))
        archive.writestr("_rels/.rels", _root_rels())
        archive.writestr("xl/workbook.xml", _workbook_xml(sheets))
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_rels(len(sheets)))
        for index, (_name, rows) in enumerate(sheets, start=1):
            archive.writestr(
                f"xl/worksheets/sheet{index}.xml",
                _worksheet_xml(rows),
            )
    return buffer.getvalue()


def read_biff8_xls_receipt_workbook() -> bytes:
    """读取一个真实 OLE/BIFF8 `.xls` receipt fixture。"""

    # 中文注释：BIFF8 writer 不是生产依赖，fixture 已经作为二进制测试样例落盘。
    # 这里只读取固定样例，确保 `.xls` 成功路径覆盖 legacy Excel 结构，同时不把
    # xlwt 等仅用于生成样例的库加入项目依赖。
    return (Path(__file__).resolve().parents[1] / "fixtures/invoice/xlsx/receipt.xls").read_bytes()


def _content_types(sheet_count: int) -> str:
    sheet_overrides = "\n".join(
        (
            f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        for index in range(1, sheet_count + 1)
    )
    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            (
                '<Default Extension="rels" '
                'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            ),
            '<Default Extension="xml" ContentType="application/xml"/>',
            (
                '<Override PartName="/xl/workbook.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            ),
            sheet_overrides,
            "</Types>",
        ]
    )


def _root_rels() -> str:
    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
            (
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                'officeDocument" '
                'Target="xl/workbook.xml"/>'
            ),
            "</Relationships>",
        ]
    )


def _workbook_xml(sheets: Sequence[tuple[str, SheetRows]]) -> str:
    sheet_nodes = "\n".join(
        (
            f'<sheet name="{escape(sheet_name)}" sheetId="{index}" '
            f'r:id="rId{index}"/>'
        )
        for index, (sheet_name, _rows) in enumerate(sheets, start=1)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets>{sheet_nodes}</sheets>
</workbook>
"""


def _workbook_rels(sheet_count: int) -> str:
    rel_nodes = "\n".join(
        (
            f'<Relationship Id="rId{index}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{index}.xml"/>'
        )
        for index in range(1, sheet_count + 1)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
{rel_nodes}
</Relationships>
"""


def _worksheet_xml(rows: SheetRows) -> str:
    row_nodes = "\n".join(
        f'<row r="{row_index}">{_cell_nodes(row_index, row)}</row>'
        for row_index, row in enumerate(rows, start=1)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<sheetData>{row_nodes}</sheetData>
</worksheet>
"""


def _cell_nodes(row_index: int, row: Sequence[CellValue]) -> str:
    return "".join(
        _cell_node(row_index=row_index, column_index=column_index, value=value)
        for column_index, value in enumerate(row, start=1)
        if value is not None
    )


def _cell_node(*, row_index: int, column_index: int, value: CellValue) -> str:
    coordinate = f"{_column_name(column_index)}{row_index}"
    if isinstance(value, int | float) and not isinstance(value, bool):
        return f'<c r="{coordinate}"><v>{value}</v></c>'
    return (
        f'<c r="{coordinate}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'
    )


def _column_name(column_index: int) -> str:
    name = ""
    while column_index:
        column_index, remainder = divmod(column_index - 1, 26)
        name = f"{chr(65 + remainder)}{name}"
    return name
