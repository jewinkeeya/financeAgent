from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "skills" / "fixtures"
BANK_FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures"


def _build_context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


def _read_fixture(name: str) -> str:
    primary = FIXTURE_ROOT / name
    if primary.exists():
        return primary.read_text(encoding="utf-8")
    return (BANK_FIXTURE_ROOT / name).read_text(encoding="utf-8")


def _mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value)


def _sequence(value: object) -> Sequence[object]:
    return cast(Sequence[object], value)


def _date_completeness(normalized_rows: Sequence[object]) -> float:
    if not normalized_rows:
        return 0.0
    present_count = sum(
        1
        for row in normalized_rows
        if _mapping(_mapping(row)["normalized_value"]).get("transaction_date") is not None
    )
    return present_count / len(normalized_rows)


@pytest.mark.parametrize(
    (
        "sample_id",
        "fixture_name",
        "file_name",
        "mime_type",
        "expected_status",
        "expected_reason_codes",
        "expected_transaction_count",
    ),
    [
        (
            "bank_statement_csv_pass",
            "bank_statement_pass.csv",
            "statement.csv",
            "text/csv",
            "PASS",
            [],
            3,
        ),
        (
            "bank_statement_ofx_pass",
            "bank_statement/sample_qonto.ofx",
            "statement.ofx",
            "application/x-ofx",
            "PASS",
            [],
            2,
        ),
        (
            "bank_statement_digital_pdf_pass",
            "bank_statement/sample_electronic.pdf.txt",
            "statement.pdf",
            "application/pdf",
            "PASS",
            [],
            2,
        ),
        (
            "bank_statement_scanned_pdf_fail_closed",
            "bank_statement_scanned_pdf.txt",
            "statement.pdf",
            "application/pdf",
            "FAIL",
            ["SCANNED_PDF_UNRECOGNIZED"],
            0,
        ),
    ],
)
def test_bank_statement_goldens_cover_supported_inputs_and_scanned_pdf_fail_closed(
    sample_id: str,
    fixture_name: str,
    file_name: str,
    mime_type: str,
    expected_status: str,
    expected_reason_codes: list[str],
    expected_transaction_count: int,
) -> None:
    """
    测试说明：
    测试场景标识：
    test_bank_statement_goldens_cover_supported_inputs_and_scanned_pdf_fail_closed
    覆盖 CSV、OFX、数字 PDF text-layer 和扫描 PDF fail-closed 的离线 golden。
    """

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": sample_id,
            "file_text": _read_fixture(fixture_name),
            "file_name": file_name,
            "mime_type": mime_type,
        },
    )

    payload = _mapping(result.payload)
    checker = _mapping(payload["checker"])
    source_file = _mapping(payload["source_file"])
    transactions = _sequence(payload["transactions"])

    assert checker["verification_status"] == expected_status
    assert checker["reason_codes"] == expected_reason_codes
    assert len(transactions) == expected_transaction_count
    assert source_file["source_file_id"] == sample_id
    if expected_status == "FAIL":
        assert result.status == "succeeded"
        assert checker["required_action_type"] == "mark_invalid"
        assert checker["failure_type"] == "file_quality"
        assert _sequence(payload["raw_rows"]) == []
        assert _sequence(payload["normalized_rows"]) == []
    else:
        assert result.status == "succeeded"
        assert checker["required_action_type"] is None
        assert source_file["detected_format"] in {"csv", "ofx", "pdf"}


@pytest.mark.parametrize(
    (
        "sample_id",
        "file_text",
        "expected_status",
        "expected_reason_codes",
        "expected_transaction_count",
        "expected_duplicate_signal",
    ),
    [
        (
            "bank_statement_empty_transactions",
            "Date,Description,Amount,Currency\n",
            "FAIL",
            ["NO_TRANSACTIONS_FOUND"],
            0,
            False,
        ),
        (
            "bank_statement_amount_missing",
            "Date,Description,Amount,Currency\n2024-03-15,CARD SHOP,,EUR\n",
            "FAIL",
            ["AMOUNT_COMPLETENESS_FAIL"],
            1,
            False,
        ),
        (
            "bank_statement_date_missing",
            "Date,Description,Amount,Currency\n,CARD SHOP,-12.34,EUR\n",
            "FAIL",
            ["DATE_COMPLETENESS_FAIL_EMPTY_COLUMN"],
            1,
            False,
        ),
        (
            "bank_statement_duplicate_import_candidate",
            (
                "Date,Description,Amount,Currency\n"
                "2024-03-15,CARD SHOP,-12.34,EUR\n"
                "2024-03-15,CARD SHOP,-12.34,EUR\n"
            ),
            "PASS",
            [],
            2,
            True,
        ),
    ],
)
def test_bank_statement_goldens_cover_edge_cases(
    sample_id: str,
    file_text: str,
    expected_status: str,
    expected_reason_codes: list[str],
    expected_transaction_count: int,
    expected_duplicate_signal: bool,
) -> None:
    """覆盖空交易、金额缺失、日期缺失和重复导入候选这些 benchmark 边界。"""

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": sample_id,
            "file_text": file_text,
            "file_name": f"{sample_id}.csv",
            "mime_type": "text/csv",
        },
    )

    payload = _mapping(result.payload)
    checker = _mapping(payload["checker"])
    transactions = _sequence(payload["transactions"])
    duplicate_candidates = _sequence(payload["duplicate_candidates"])

    assert checker["verification_status"] == expected_status
    assert checker["reason_codes"] == expected_reason_codes
    assert len(transactions) == expected_transaction_count
    assert bool(duplicate_candidates) is expected_duplicate_signal


@pytest.mark.parametrize(
    (
        "bank_format",
        "fixture_name",
        "file_name",
        "mime_type",
        "expected_transaction_count",
        "expected_amount_total",
        "expected_currency",
    ),
    [
        (
            "revolut",
            "bank_statement/account-statement_2024-01-01_2024-01-10_undefined-undefined_abc123.csv",
            "account-statement_2024-01-01_2024-01-10_undefined-undefined_abc123.csv",
            "text/csv",
            2,
            237.66,
            "EUR",
        ),
        (
            "chinese_big_four",
            "bank_statement/chinese_big_four_style_2024-01.csv",
            "chinese_big_four_style_2024-01.csv",
            "text/csv",
            2,
            1111.5,
            "CNY",
        ),
        (
            "french_bnp_ca",
            "bank_statement/french_bnp_ca_style_2024-01.csv",
            "french_bnp_ca_style_2024-01.csv",
            "text/csv",
            2,
            254.33,
            "EUR",
        ),
        (
            "generic_english",
            "bank_statement/generic_english_2024-01.csv",
            "generic_english_2024-01.csv",
            "text/csv",
            2,
            480.01,
            "USD",
        ),
        (
            "ofx_baseline",
            "bank_statement/BPACA_OP_20220802.ofx",
            "BPACA_OP_20220802.ofx",
            "application/x-ofx",
            2,
            957.9,
            "EUR",
        ),
    ],
)
def test_bank_statement_goldens_cover_requested_bank_formats(
    bank_format: str,
    fixture_name: str,
    file_name: str,
    mime_type: str,
    expected_transaction_count: int,
    expected_amount_total: float,
    expected_currency: str,
) -> None:
    """覆盖 PRD09 银行流水 CSV/OFX 基线，fixture 为空时必须失败。"""

    fixture_text = _read_fixture(fixture_name)
    assert fixture_text.strip()

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": f"golden_{bank_format}",
            "file_text": fixture_text,
            "file_name": file_name,
            "mime_type": mime_type,
        },
    )

    payload = _mapping(result.payload)
    checker = _mapping(payload["checker"])
    transactions = _sequence(payload["transactions"])
    normalized_rows = _sequence(payload["normalized_rows"])
    amount_total = round(
        sum(float(_mapping(transaction)["amount"]) for transaction in transactions),
        2,
    )

    assert result.status == "succeeded"
    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert len(transactions) == expected_transaction_count
    assert _date_completeness(normalized_rows) >= 0.8
    assert amount_total == expected_amount_total
    assert {_mapping(transaction)["currency"] for transaction in transactions} == {
        expected_currency
    }


def test_bank_statement_benchmark_fails_unknown_date_mapping_with_diagnostics() -> None:
    """失败 golden 必须带可定位的 date columns、bank format 与 completeness 指标。"""

    result = dispatch_tool_call(
        "parse_bank_statement",
        _build_context(),
        {
            "source_file_id": "golden_unknown_date_mapping",
            "file_text": (
                "Booking Day,Description,Amount,Currency\n"
                "2024-01-01,Card purchase,-12.00,EUR\n"
            ),
            "file_name": "unknown-date-mapping.csv",
            "mime_type": "text/csv",
        },
    )

    payload = _mapping(result.payload)
    checker = _mapping(payload["checker"])
    normalized_rows = _sequence(payload["normalized_rows"])
    first_row = _mapping(normalized_rows[0])
    diagnostics = _mapping(first_row["parser_diagnostics"])

    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"] == ["DATE_COMPLETENESS_FAIL_UNKNOWN_COLUMN"]
    assert checker["failure_type"] == "validation_error"
    assert diagnostics["bank_format"] == "generic_csv"
    assert diagnostics["date_columns_detected"] == ["Booking Day"]
    assert _date_completeness(normalized_rows) < 0.8
