from __future__ import annotations

from pathlib import Path

import pytest

from keeya_skills.ingestion import bank_statement_parser

FIXTURES_DIR = Path(__file__).with_name("fixtures") / "fr_banks"


def _read_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("brand_id", "fixture_name"),
    [
        ("bnp_paribas", "bnp_paribas.csv"),
        ("societe_generale", "societe_generale.csv"),
        ("credit_agricole", "credit_agricole.csv"),
        ("lcl", "lcl.csv"),
        ("banque_populaire", "banque_populaire.csv"),
    ],
)
def test_parser_uses_brand_fallback_for_supported_french_bank_exports(
    brand_id: str,
    fixture_name: str,
) -> None:
    output = bank_statement_parser.parse_bank_statement_text(
        detected_format="csv",
        file_text=_read_fixture(fixture_name),
        source_file_id=f"file_{brand_id}",
    )

    assert len(output.normalized_rows) == 5
    for row in output.normalized_rows:
        normalized = row.normalized_value
        assert row.row_status == "valid"
        assert normalized["transaction_date"].startswith("2026-03-")
        assert normalized["description"].startswith("ANONYME")
        assert normalized["amount"] == 0.0
        assert normalized["balance"] == 0.0
        assert normalized["source_file_id"] == f"file_{brand_id}"


def test_parser_does_not_call_brand_fallback_when_generic_headers_are_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_called(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("brand fallback should not run for complete generic headers")

    monkeypatch.setattr(bank_statement_parser, "detect_brand", fail_if_called)
    generic_csv = "\n".join(
        [
            "Date,Description,Amount,Balance,Reference,Counterparty",
            "2026-03-01,ANONYME GENERIC,0.00,0.00,GEN-001,ANONYME",
        ]
    )

    output = bank_statement_parser.parse_bank_statement_text(
        detected_format="csv",
        file_text=generic_csv,
        source_file_id="file_generic",
    )

    assert output.normalized_rows[0].row_status == "valid"
    assert output.normalized_rows[0].normalized_value["description"] == "ANONYME GENERIC"


def test_parser_accepts_generic_headers_without_description() -> None:
    """已确认交易记录的 description 可空，CSV 只要日期和金额存在即可进入有效行。"""

    generic_csv = "\n".join(
        [
            "Date,Amount,Balance,Reference",
            "2026-03-01,-12.50,100.00,REF-001",
        ]
    )

    output = bank_statement_parser.parse_bank_statement_text(
        detected_format="csv",
        file_text=generic_csv,
        source_file_id="file_generic_no_description",
    )

    assert output.normalized_rows[0].row_status == "valid"
    assert output.normalized_rows[0].issues == ()
    assert "description" not in output.normalized_rows[0].normalized_value


def test_parser_keeps_existing_invalid_result_when_brand_is_not_recognized() -> None:
    unknown_csv = "\n".join(
        [
            "Jour;Details;Valeur;Solde final",
            "01/03/2026;ANONYME UNKNOWN;0,00;0,00",
        ]
    )

    output = bank_statement_parser.parse_bank_statement_text(
        detected_format="csv",
        file_text=unknown_csv,
        source_file_id="file_unknown",
    )

    assert len(output.normalized_rows) == 1
    assert output.normalized_rows[0].row_status == "invalid"
    assert output.normalized_rows[0].issues == (
        "missing_transaction_date",
        "missing_amount",
    )
