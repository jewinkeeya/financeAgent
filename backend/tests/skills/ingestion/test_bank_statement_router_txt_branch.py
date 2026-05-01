from __future__ import annotations

from keeya_skills.ingestion.bank_statement_router import (
    UNSUPPORTED_FORMAT,
    detect_bank_statement_format,
)

CSV_TEXT = "Date,Description,Amount\n2026-01-01,Cafe,-12.50\n"
OFX_TEXT = "OFXHEADER:100\nDATA:OFXSGML\n<OFX></OFX>\n"


def test_detect_bank_statement_format_rejects_txt_csv_wrapper() -> None:
    # 中文注释：PRD08 当前只允许银行流水主链接受 PDF/CSV/OFX。
    # 即使 `.txt` 内容看起来像 CSV，也不能绕过格式白名单进入正式解析链路。
    assert (
        detect_bank_statement_format(
            file_name="statement.txt",
            file_bytes_head=CSV_TEXT.encode(),
            file_text=CSV_TEXT,
        )
        == UNSUPPORTED_FORMAT
    )


def test_detect_bank_statement_format_rejects_txt_ofx_wrapper() -> None:
    # 中文注释：OFX 必须以 .ofx 或 OFX 头部直接识别，`.txt` 包装不作为主链成功入口。
    assert (
        detect_bank_statement_format(
            file_name="statement.txt",
            file_bytes_head=OFX_TEXT.encode(),
            file_text=OFX_TEXT,
        )
        == UNSUPPORTED_FORMAT
    )


def test_detect_bank_statement_format_rejects_text_plain_by_content() -> None:
    # 中文注释：`text/plain` 太宽泛，不能作为银行流水白名单 mime。
    # 该断言防止任意文本上传通过内容嗅探进入银行流水 parser/checker。
    assert (
        detect_bank_statement_format(
            file_name="statement.dat",
            mime_type="text/plain",
            file_bytes_head=CSV_TEXT.encode(),
            file_text=CSV_TEXT,
        )
        == UNSUPPORTED_FORMAT
    )
    assert (
        detect_bank_statement_format(
            file_name="statement.dat",
            mime_type="text/plain",
            file_bytes_head=OFX_TEXT.encode(),
            file_text=OFX_TEXT,
        )
        == UNSUPPORTED_FORMAT
    )


def test_detect_bank_statement_format_rejects_parameterized_text_plain() -> None:
    assert (
        detect_bank_statement_format(
            file_name="statement.dat",
            mime_type="text/plain; charset=utf-8",
            file_bytes_head=CSV_TEXT.encode(),
            file_text=CSV_TEXT,
        )
        == UNSUPPORTED_FORMAT
    )


def test_detect_bank_statement_format_keeps_txt_unknown_unsupported() -> None:
    assert (
        detect_bank_statement_format(
            file_name="statement.txt",
            file_bytes_head=b"\x00\x01not a supported statement",
            file_text="not a supported statement",
        )
        == UNSUPPORTED_FORMAT
    )


def test_detect_bank_statement_format_keeps_existing_extension_priority() -> None:
    assert (
        detect_bank_statement_format(
            file_name="statement.csv",
            mime_type="text/plain",
            file_bytes_head=b"not,csv,enough",
            file_text="not,csv,enough",
        )
        == "csv"
    )
    assert (
        detect_bank_statement_format(
            file_name="statement.ofx",
            mime_type="text/plain",
            file_bytes_head=b"not ofx",
            file_text="not ofx",
        )
        == "ofx"
    )
