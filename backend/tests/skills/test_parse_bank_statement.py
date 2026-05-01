from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext

from .excel_fixture_helpers import build_xlsx_workbook

FIXTURES_DIR = Path(__file__).with_name("fixtures")
REAL_2020_STATEMENT_XLS = Path(
    "/Users/jewin/Desktop/FinanceAgent/testfiles/AiTestingFile/statment2020/"
    "Statement 01.01.2020-31.12.2020.xls"
)


def _build_context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _read_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _payload_mapping(payload: Mapping[str, object]) -> dict[str, object]:
    return dict(payload)


def _object_mapping(value: object) -> dict[str, object]:
    return dict(cast(Mapping[str, object], value))


def _object_sequence(value: object) -> Sequence[object]:
    return tuple(cast(Sequence[object], value))


def test_parse_bank_statement_returns_pass_for_valid_csv() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_returns_pass_for_valid_csv
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_pass",
            "file_text": _read_fixture("bank_statement_pass.csv"),
            "file_name": "bank_statement.csv",
            "mime_type": "text/csv",
        },
    )

    assert result.skill == "ingestion"
    assert result.action == "parse_bank_statement"
    assert result.status == "succeeded"
    payload = _payload_mapping(result.payload)
    assert set(payload) == {
        "message",
        "source_file",
        "raw_rows",
        "normalized_rows",
        "transactions",
        "checker",
        "duplicate_candidates",
        "context",
    }
    assert _object_mapping(payload["source_file"]) == {
        "source_file_id": "file_stmt_pass",
        "resolver": "arguments.file_text",
        "detected_format": "csv",
        "file_name": "bank_statement.csv",
        "mime_type": "text/csv",
    }
    assert len(_object_sequence(payload["raw_rows"])) == 3
    assert len(_object_sequence(payload["normalized_rows"])) == 3
    assert len(_object_sequence(payload["transactions"])) == 3
    checker = _object_mapping(payload["checker"])
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert checker["required_action_type"] is None
    assert checker["failure_type"] is None
    assert checker["checker_message"] == payload["message"]


def test_parse_bank_statement_xlsx_reuses_csv_column_mapping() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_xlsx_reuses_csv_column_mapping
    Excel 银行流水只负责读取 workbook/sheet/cell 原值；日期、借贷列、币种和
    checker 必须复用 CSV parser 的列映射规则，避免 Excel 与 CSV 形成两套口径。
    """
    workbook = build_xlsx_workbook(
        [
            (
                "Statement",
                [
                    [
                        "Дата",
                        "Вид",
                        "Детали сделки",
                        "Номер платежа",
                        "Банк. номер транз.",
                        "Дебет",
                        "Кредит",
                    ],
                    [
                        "2020-01-01",
                        "ПЛАТА ЗА КАРТОЧКУ",
                        "490848******4551",
                        "",
                        "ET200010264448",
                        3.6,
                        "",
                    ],
                    [
                        "2020-01-23",
                        "ВХОДЯЩИЙ БЫСТРЫЙ ПЛАТЕЖ",
                        "22012020 invoice",
                        "",
                        "FT200238VC36",
                        "",
                        70.0,
                    ],
                ],
            )
        ]
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_xlsx",
            "file_text": "EXCEL_WORKBOOK_BYTES_ATTACHED_FOR_BANK_STATEMENT_PARSER_NO_BUSINESS_TEXT",
            "file_bytes_base64": base64.b64encode(workbook).decode("ascii"),
            "file_name": "statement.xlsx",
            "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
    )

    payload = _payload_mapping(result.payload)
    checker = _object_mapping(payload["checker"])
    transactions = [
        _object_mapping(transaction) for transaction in _object_sequence(payload["transactions"])
    ]
    assert result.status == "succeeded"
    assert _object_mapping(payload["source_file"])["detected_format"] == "xlsx"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert len(transactions) == 2
    assert transactions[0]["transaction_date"] == "2020-01-01"
    assert transactions[0]["amount"] == -3.6
    assert transactions[0]["reference"] == "ET200010264448"
    assert transactions[1]["transaction_date"] == "2020-01-23"
    assert transactions[1]["amount"] == 70.0


def test_parse_bank_statement_real_legacy_xls_2020_sample_passes() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_real_legacy_xls_2020_sample_passes
    用户提供的 BIFF8 `.xls` 年度流水必须走与 CSV 相同的列映射/checker，
    证明真实旧版 Excel 文件不是只在 dispatch 层被接收、却在 parser 层失败。
    """
    if not REAL_2020_STATEMENT_XLS.exists():
        pytest.skip("local 2020 legacy xls bank statement sample is not available")

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_2020_xls",
            "file_text": "EXCEL_WORKBOOK_BYTES_ATTACHED_FOR_BANK_STATEMENT_PARSER_NO_BUSINESS_TEXT",
            "file_bytes_base64": base64.b64encode(
                REAL_2020_STATEMENT_XLS.read_bytes()
            ).decode("ascii"),
            "file_name": REAL_2020_STATEMENT_XLS.name,
            "mime_type": "application/vnd.ms-excel",
        },
    )

    payload = _payload_mapping(result.payload)
    checker = _object_mapping(payload["checker"])
    transactions = _object_sequence(payload["transactions"])
    assert result.status == "succeeded"
    assert _object_mapping(payload["source_file"])["detected_format"] == "xlsx"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert len(transactions) >= 300


def test_parse_bank_statement_rejects_txt_csv_wrapper() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_rejects_txt_csv_wrapper
    确认真实 parse_bank_statement skill 入口拒绝 `.txt` / `text/plain` 包装的 CSV 内容。
    若失败通常说明 service 入口绕过 PRD08 格式白名单，把任意文本包装接入主链。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_txt_csv",
            "file_text": _read_fixture("bank_statement_pass.csv"),
            "file_name": "statement.txt",
            "mime_type": "text/plain; charset=utf-8",
        },
    )

    payload = _payload_mapping(result.payload)
    checker = _object_mapping(payload["checker"])
    assert result.status == "succeeded"
    assert _object_mapping(payload["source_file"])["detected_format"] == "unknown"
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["UNSUPPORTED_FORMAT"]


def test_parse_bank_statement_rejects_txt_ofx_wrapper() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_rejects_txt_ofx_wrapper
    确认 OFX 内容被 `.txt` / `text/plain` 包装时也不会进入银行流水成功入口。
    若失败通常说明 service 入口仍把过宽 mime 当作 OFX 可信输入。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_txt_ofx",
            "file_text": _read_fixture("bank_statement/sample_qonto.ofx"),
            "file_name": "statement.txt",
            "mime_type": "text/plain",
        },
    )

    payload = _payload_mapping(result.payload)
    checker = _object_mapping(payload["checker"])
    assert result.status == "succeeded"
    assert _object_mapping(payload["source_file"])["detected_format"] == "unknown"
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["UNSUPPORTED_FORMAT"]


def test_parse_bank_statement_rejects_txt_unknown_content() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_rejects_txt_unknown_content
    确认 `.txt` / `text/plain` 内容结构无法稳定识别时，真实 skill 入口返回
    UNSUPPORTED_FORMAT，而不是把任意文本包装误当 CSV。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_txt_unknown",
            "file_text": "this is not a bank statement, even with, punctuation",
            "file_name": "statement.txt",
            "mime_type": "text/plain",
        },
    )

    payload = _payload_mapping(result.payload)
    checker = _object_mapping(payload["checker"])
    assert _object_mapping(payload["source_file"])["detected_format"] == "unknown"
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["UNSUPPORTED_FORMAT"]


def test_parse_bank_statement_rejects_qif_tsv_and_text_plain_wrappers() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_rejects_qif_tsv_and_text_plain_wrappers
    确认 PRD08 未支持的 QIF/TSV/TXT/text/plain 都不会进入银行流水成功入口。
    若失败通常说明格式收口仍把非白名单文本当 CSV/OFX 解析并产生候选交易。
    """
    cases = [
        (
            "file_stmt_qif",
            "statement.qif",
            "application/qif",
            "!Type:Bank\nD2026-01-01\nT-12.50\n",
        ),
        (
            "file_stmt_tsv",
            "statement.tsv",
            "text/tab-separated-values",
            "Date\tDescription\tAmount\n2026-01-01\tCafe\t-12.50\n",
        ),
        (
            "file_stmt_plain",
            "statement.dat",
            "text/plain",
            _read_fixture("bank_statement_pass.csv"),
        ),
        (
            "file_stmt_txt_csv_mime",
            "statement.txt",
            "text/csv",
            _read_fixture("bank_statement_pass.csv"),
        ),
    ]

    for source_file_id, file_name, mime_type, file_text in cases:
        result = dispatch_tool_call(
            "parse_bank_statement",
            _build_context(),
            {
                "source_file_id": source_file_id,
                "file_text": file_text,
                "file_name": file_name,
                "mime_type": mime_type,
            },
        )

        payload = _payload_mapping(result.payload)
        checker = _object_mapping(payload["checker"])
        assert result.status == "succeeded"
        assert _object_mapping(payload["source_file"])["detected_format"] == "unknown"
        assert checker["verification_status"] == "FAIL"
        assert checker["reason_codes"] == ["UNSUPPORTED_FORMAT"]


def test_parse_bank_statement_returns_warn_for_partial_missing_fields() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_returns_warn_for_partial_missing_fields
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_warn",
            "file_text": _read_fixture("bank_statement_warn.csv"),
            "file_name": "bank_statement_warn.csv",
        },
    )

    assert result.status == "succeeded"
    payload = _payload_mapping(result.payload)
    assert len(_object_sequence(payload["normalized_rows"])) == 10
    checker = _object_mapping(payload["checker"])
    assert checker["verification_status"] == "WARN"
    assert checker["reason_codes"] == [
        "DATE_COMPLETENESS_WARN",
        "AMOUNT_COMPLETENESS_WARN",
    ]
    # 普通 WARN 现在必须自动收口到“可持久化但建议复核”，
    # 不能再让 skill 层偷偷回退成旧的 `confirm_fields` 人工动作。
    assert checker["required_action_type"] is None
    assert checker["failure_type"] == "review_required"


def test_parse_bank_statement_returns_pass_for_electronic_pdf_text() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_returns_pass_for_electronic_pdf_text
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_pdf_pass",
            "file_text": _read_fixture("bank_statement/sample_electronic.pdf.txt"),
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    assert result.status == "succeeded"
    payload = _payload_mapping(result.payload)
    transactions = _object_sequence(payload["transactions"])
    assert len(transactions) == 2
    checker = _object_mapping(payload["checker"])
    context = _object_mapping(payload["context"])
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert checker["required_action_type"] is None
    assert context["source_format"] == "pdf"
    assert context["statement_period_start"] == "2024-03-15"
    assert context["statement_period_end"] == "2024-03-16"
    assert context["transaction_count"] == 2
    assert context["closing_balance"] == 1438.06


def test_parse_bank_statement_returns_fail_for_scanned_pdf_like_input() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_returns_fail_for_scanned_pdf_like_input
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_fail",
            "file_text": _read_fixture("bank_statement_scanned_pdf.txt"),
            "file_name": "statement.pdf",
            "mime_type": "application/pdf",
        },
    )

    assert result.status == "succeeded"
    payload = _payload_mapping(result.payload)
    assert list(_object_sequence(payload["raw_rows"])) == []
    assert list(_object_sequence(payload["normalized_rows"])) == []
    checker = _object_mapping(payload["checker"])
    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["SCANNED_PDF_VISUAL_FALLBACK"]
    # 扫描件 PDF 必须先走银行流水视觉 OCR 兜底；默认环境没有 PDF bytes 或可用
    # provider 时，skill 以受控 fallback reason fail closed，再交由 store/worker 收敛终态。
    assert checker["required_action_type"] == "mark_invalid"
    assert checker["failure_type"] == "input_error"
    ocr_fallback = _object_mapping(payload["ocr_fallback"])
    assert ocr_fallback["reason_code"] == "SCANNED_PDF_VISUAL_FALLBACK"
    assert payload["message"] != ""


def test_parse_bank_statement_surfaces_duplicate_candidates_without_legacy_action() -> None:
    """
    测试说明：
    测试场景标识：
    test_parse_bank_statement_surfaces_duplicate_candidates_without_legacy_action
    确认关键行为、返回契约与边界断言保持稳定。
    若失败通常说明对应链路出现回归或既有预期被破坏。
    """
    duplicate_csv = "\n".join(
        [
            "Date,Description,Amount,Currency,Reference,Counterparty",
            "2026-03-10,Orange invoice FAC-2026-001,-120.50,EUR,FAC-2026-001,Orange Business",
            "2026-03-10,Orange invoice FAC-2026-001,-120.50,EUR,FAC-2026-001,Orange Business",
        ]
    )

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "file_stmt_duplicate_signal",
            "file_text": duplicate_csv,
            "file_name": "bank_statement_duplicate.csv",
            "mime_type": "text/csv",
        },
    )

    assert result.status == "succeeded"
    payload = _payload_mapping(result.payload)
    duplicate_candidates = _object_sequence(payload["duplicate_candidates"])
    checker = _object_mapping(payload["checker"])
    assert len(duplicate_candidates) == 1
    assert _object_mapping(duplicate_candidates[0])["evidence_type"] == "intra_file_exact_duplicate"
    # duplicate signal 只是提供给 store 的结构化线索，不能在 skill 层直接把动作写死，
    # 否则 worker 旧默认值和 store 新真相源会出现双重判定。
    assert checker["required_action_type"] is None
