from __future__ import annotations

import pytest

from keeya_api.application.source_file import SourceFileResponse
from keeya_api.teams import bot_runtime


def _source_file_response(*, storage_key: str, mime_type: str) -> SourceFileResponse:
    return SourceFileResponse(
        source_file_id="source-file-teams-1",
        company_id="company-demo",
        source_channel="team_bot",
        mime_type=mime_type,
        file_size=128,
        checksum="0" * 64,
        storage_key=storage_key,
        original_filename=storage_key.rsplit("/", maxsplit=1)[-1],
        download_url="/source-files/source-file-teams-1/download",
        idempotent_reused=False,
        created_at="2026-04-25T00:00:00Z",
    )


@pytest.mark.parametrize(
    ("storage_key", "mime_type"),
    [
        ("source_files/company-demo/statement.xls", "application/octet-stream"),
        ("source_files/company-demo/statement.xlsx", "application/octet-stream"),
        ("source_files/company-demo/statement.bin", "application/vnd.ms-excel"),
        (
            "source_files/company-demo/statement.bin",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    ],
)
def test_team_attachment_hint_accepts_excel_statement_suffixes_and_mime(
    storage_key: str,
    mime_type: str,
) -> None:
    """Teams 附件 hint 只扩展银行流水 Excel 白名单，不读取聊天文本。"""

    assert (
        bot_runtime._team_attachment_task_kind_hint(
            _source_file_response(storage_key=storage_key, mime_type=mime_type)
        )
        == "bank_statement"
    )


def test_team_attachment_hint_rejects_ods() -> None:
    """ODS 不在 PRD08 银行流水 Excel 白名单内。"""

    assert (
        bot_runtime._team_attachment_task_kind_hint(
            _source_file_response(
                storage_key="source_files/company-demo/statement.ods",
                mime_type="application/vnd.oasis.opendocument.spreadsheet",
            )
        )
        is None
    )
