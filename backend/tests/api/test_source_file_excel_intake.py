from __future__ import annotations

from http import HTTPStatus

import pytest

from keeya_api.application.source_file import (
    SOURCE_FILE_MIME_UNSUPPORTED,
    SourceFileApplicationError,
    _detect_format,
)
from tests.skills.excel_fixture_helpers import build_xlsx_workbook


def test_source_file_detects_readable_xlsx_upload_as_canonical_mime(tmp_path) -> None:
    workbook_path = tmp_path / "invoice.xlsx"
    workbook_path.write_bytes(
        build_xlsx_workbook(
            [
                (
                    "Invoice",
                    [
                        ["Invoice date", "2026-04-25"],
                        ["Total TTC", "120.00"],
                    ],
                )
            ]
        )
    )

    detected = _detect_format(
        filename="invoice.xlsx",
        content_type="application/octet-stream",
        head_sample=workbook_path.read_bytes()[:4096],
        file_path=workbook_path,
    )

    assert detected.kind == "xlsx"
    assert detected.mime_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_source_file_rejects_damaged_xlsx_even_when_suffix_matches(tmp_path) -> None:
    workbook_path = tmp_path / "invoice.xlsx"
    workbook_path.write_bytes(b"not an excel workbook")

    with pytest.raises(SourceFileApplicationError) as exc_info:
        _detect_format(
            filename="invoice.xlsx",
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            head_sample=workbook_path.read_bytes()[:4096],
            file_path=workbook_path,
        )

    assert exc_info.value.reason_code == SOURCE_FILE_MIME_UNSUPPORTED
    assert exc_info.value.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
