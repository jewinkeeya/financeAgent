from __future__ import annotations

import pytest

from keeya_skills.ingestion.invoice_excel_mime import (
    XLS_MIME_TYPE,
    XLSX_MIME_TYPE,
    normalize_invoice_excel_mime_type,
)


@pytest.mark.parametrize(
    ("mime_type", "source_file_path", "expected"),
    [
        (None, "/tmp/runtime/receipt.xls", XLS_MIME_TYPE),
        ("application/octet-stream", "/tmp/runtime/invoice.xlsx", XLSX_MIME_TYPE),
        ("application/vnd.ms-excel", "/tmp/runtime/upload.bin", XLS_MIME_TYPE),
        ("application/pdf", "/tmp/runtime/invoice.xls", "application/pdf"),
        ("application/octet-stream", "/tmp/runtime/upload.bin", "application/octet-stream"),
        (None, "/tmp/runtime/upload", None),
    ],
)
def test_normalize_invoice_excel_mime_type_only_trusts_controlled_excel_suffix(
    mime_type: str | None,
    source_file_path: str,
    expected: str | None,
) -> None:
    """
    测试说明：
    XLS/XLSX 补正只解决浏览器或同步链路传入空 MIME/通用二进制 MIME 的情况。
    已明确的非 Excel MIME 不被文件名覆盖，非 Excel 后缀也不能被推断成凭证 Excel。
    """

    assert (
        normalize_invoice_excel_mime_type(mime_type, source_file_path=source_file_path)
        == expected
    )
