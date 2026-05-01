from __future__ import annotations

from pathlib import Path

import pytest

from keeya_api.tool_runtime.dispatcher import dispatch_tool_call
from keeya_skills.context import SkillContext
from keeya_skills.ingestion.bank_statement_checker import build_checker_result
from keeya_skills.ingestion.bank_statement_parser import parse_bank_statement_text

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "bank_statement"


def _read_fixture(name: str) -> str:
    return (FIXTURE_ROOT / name).read_text(encoding="utf-8")


def _context() -> SkillContext:
    return SkillContext(
        company_id="company-demo",
        role="finance",
        channel="desktop",
        locale="fr-FR",
    )


@pytest.mark.parametrize(
    (
        "bank_format",
        "fixture_name",
        "detected_format",
        "expected_rows",
        "expected_first_date",
        "expected_amounts",
        "expected_currency",
    ),
    [
        (
            "revolut",
            "revolut_style_2024-01.csv",
            "csv",
            2,
            "2024-01-02",
            [-12.34, 250.0],
            "EUR",
        ),
        (
            "chinese_big_four",
            "chinese_big_four_style_2024-01.csv",
            "csv",
            2,
            "2024-01-03",
            [-88.5, 1200.0],
            "CNY",
        ),
        (
            "french_bnp_ca",
            "french_bnp_ca_style_2024-01.csv",
            "csv",
            2,
            "2024-01-05",
            [-45.67, 300.0],
            "EUR",
        ),
        (
            "generic_english",
            "generic_english_2024-01.csv",
            "csv",
            2,
            "2024-01-08",
            [-19.99, 500.0],
            "USD",
        ),
        (
            "ofx_baseline",
            "generic_ofx_2022-08.ofx",
            "ofx",
            2,
            "2022-08-02",
            [-42.1, 1000.0],
            "EUR",
        ),
    ],
)
def test_bank_statement_mapping_covers_requested_bank_formats(
    bank_format: str,
    fixture_name: str,
    detected_format: str,
    expected_rows: int,
    expected_first_date: str,
    expected_amounts: list[float],
    expected_currency: str,
) -> None:
    output = parse_bank_statement_text(
        detected_format=detected_format,
        file_text=_read_fixture(fixture_name),
        source_file_id=f"file_{bank_format}",
    )
    checker = build_checker_result(
        normalized_rows=output.normalized_rows,
        precheck_reason_codes=[],
    )

    assert len(output.normalized_rows) == expected_rows
    assert checker.verification_status == "PASS"
    assert checker.reason_codes == ()
    assert output.normalized_rows[0].normalized_value["transaction_date"] == expected_first_date
    assert [row.normalized_value["amount"] for row in output.normalized_rows] == expected_amounts
    assert {row.normalized_value["currency"] for row in output.normalized_rows} == {
        expected_currency
    }
    assert all(row.row_status == "valid" for row in output.normalized_rows)


@pytest.mark.parametrize(
    ("sample_id", "file_text", "expected_reason_code", "message_fragment"),
    [
        (
            "started_date_only",
            "Started Date,Description,Amount,Currency\n,Card purchase,-12.00,EUR\n",
            "DATE_COMPLETENESS_FAIL_STARTED_DATE_ONLY",
            "Started Date",
        ),
        (
            "unknown_date_column",
            "Booking Day,Description,Amount,Currency\n2024-01-01,Card purchase,-12.00,EUR\n",
            "DATE_COMPLETENESS_FAIL_UNKNOWN_COLUMN",
            "unknown",
        ),
        (
            "empty_completed_date",
            "Completed Date,Description,Amount,Currency\n,Card purchase,-12.00,EUR\n",
            "DATE_COMPLETENESS_FAIL_EMPTY_COLUMN",
            "empty",
        ),
    ],
)
def test_date_completeness_failures_are_specific_and_human_readable(
    sample_id: str,
    file_text: str,
    expected_reason_code: str,
    message_fragment: str,
) -> None:
    result = dispatch_tool_call(
        "parse_bank_statement",
        _context(),
        {
            "source_file_id": sample_id,
            "file_text": file_text,
            "file_name": f"{sample_id}.csv",
            "mime_type": "text/csv",
        },
    )

    checker = result.payload["checker"]

    assert checker["verification_status"] == "FAIL"
    assert checker["reason_codes"][0] == expected_reason_code
    assert checker["failure_type"] == "validation_error"
    assert message_fragment.lower() in str(checker["reason_message"]).lower()
    assert "1" in str(checker["reason_message"])


def test_revolut_pending_rows_without_completed_date_do_not_fail_completed_rows() -> None:
    """Revolut 导出中的 PENDING 行尚未入账，不应拖垮已完成交易导入。"""

    result = dispatch_tool_call(
        "parse_bank_statement",
        _context(),
        {
            "source_file_id": "revolut_mixed_state",
            "file_text": (
                "Type,Product,Started Date,Completed Date,Description,Amount,Fee,"
                "Currency,State,Balance\n"
                "CARD_PAYMENT,Current,2022-07-11 10:27:02,2022-07-12 14:28:52,"
                "Ob Stykkisholmi,-55.34,0.00,EUR,COMPLETED,2006.06\n"
                "CARD_PAYMENT,Current,2022-07-13 04:45:49,,"
                "Atlantsolia Skulagata,-57.74,0.00,EUR,PENDING,\n"
            ),
            "file_name": "account-statement_2022-06-01_2022-07-14.csv",
            "mime_type": "text/csv",
        },
    )

    checker = result.payload["checker"]
    transactions = result.payload["transactions"]

    assert checker["verification_status"] == "PASS"
    assert checker["reason_codes"] == []
    assert len(transactions) == 1
    assert transactions[0]["transaction_date"] == "2022-07-12"
    assert transactions[0]["amount"] == -55.34


@pytest.mark.parametrize(
    ("sample_id", "file_text", "expected_amounts", "expected_balances", "expected_currency"),
    [
        (
            "german_austrian_soll_haben",
            (
                "Buchungstag;Verwendungszweck;Soll;Haben;Saldo;Wahrung\n"
                "01.04.2024;Kartenzahlung SUPERMARKT;12,50;;987,50;EUR\n"
                "02.04.2024;Gutschrift Kunde;;250,00;1237,50;EUR\n"
            ),
            [-12.5, 250.0],
            [987.5, 1237.5],
            "EUR",
        ),
        (
            "italian_dare_avere",
            (
                "Data contabile;Descrizione;Dare;Avere;Saldo;Divisa\n"
                "05.05.2024;Bonifico cliente;;750,00;2750,00;EUR\n"
                "06.05.2024;Prelievo ATM;100,00;;2650,00;EUR\n"
            ),
            [750.0, -100.0],
            [2750.0, 2650.0],
            "EUR",
        ),
        (
            "turkish_borc_alacak",
            (
                "İşlem Tarihi;Açıklama;Borç;Alacak;Bakiye;Para Birimi\n"
                "10.06.2024;Havale Gelen;;1000,00;5000,00;TRY\n"
                "11.06.2024;EFT Giden;250,00;;4750,00;TRY\n"
            ),
            [1000.0, -250.0],
            [5000.0, 4750.0],
            "TRY",
        ),
        (
            "spanish_debe_haber",
            (
                "Fecha operación;Concepto;Debe;Haber;Saldo;Moneda\n"
                "01.07.2024;Pago tarjeta SUPERMERCADO;35,20;;1964,80;EUR\n"
                "02.07.2024;Abono nómina;;1500,00;3464,80;EUR\n"
            ),
            [-35.2, 1500.0],
            [1964.8, 3464.8],
            "EUR",
        ),
        (
            "portuguese_debito_credito",
            (
                "Data operação;Descrição;Débito;Crédito;Saldo;Moeda\n"
                "04.07.2024;Pagamento Cartão;45,00;;955,00;EUR\n"
                "05.07.2024;Crédito transferência cliente;;300,00;1255,00;EUR\n"
            ),
            [-45.0, 300.0],
            [955.0, 1255.0],
            "EUR",
        ),
        (
            "dutch_af_bij",
            (
                "Datum;Omschrijving;Af;Bij;Saldo;Munt\n"
                "07.07.2024;Incasso Energiebedrijf;60,00;;1940,00;EUR\n"
                "08.07.2024;Bijschrijving Klant;;450,00;2390,00;EUR\n"
            ),
            [-60.0, 450.0],
            [1940.0, 2390.0],
            "EUR",
        ),
    ],
)
def test_csv_mapping_covers_european_multilingual_debit_credit_headers(
    sample_id: str,
    file_text: str,
    expected_amounts: list[float],
    expected_balances: list[float],
    expected_currency: str,
) -> None:
    """
    测试说明：
    这些样例守护欧洲银行 CSV 的本地化表头映射。目标是让 parser 在
    德语/奥地利语、意大利语、土耳其语、西班牙语、葡萄牙语和荷语区
    常见借贷列下仍输出统一金额符号，
    而不是把未知列交给 checker 形成缺日期或缺金额失败。
    """
    output = parse_bank_statement_text(
        detected_format="csv",
        file_text=file_text,
        source_file_id=sample_id,
    )
    checker = build_checker_result(
        normalized_rows=output.normalized_rows,
        precheck_reason_codes=[],
    )

    assert checker.verification_status == "PASS"
    assert [row.normalized_value["amount"] for row in output.normalized_rows] == expected_amounts
    assert [row.normalized_value["balance"] for row in output.normalized_rows] == expected_balances
    assert {row.normalized_value["currency"] for row in output.normalized_rows} == {
        expected_currency
    }
